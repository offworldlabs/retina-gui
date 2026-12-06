import requests as http_requests
from flask import Blueprint, Response, jsonify, request, stream_with_context
from pydantic import ValidationError

from apply_service import ConfigChangeRefused
from config_manager import ConfigManager
from config_schema import TX_NAME_MAX_LENGTH, LocationFormConfig, band_capture_settings
from node_name import receiver_name

bp = Blueprint('towers', __name__, url_prefix='/towers')

# The finder ranks best-first; only the best few back /config's preset picker.
# See docs/features/towers.md#tower-search
MAX_CACHED_TOWERS = 5
# Detect area, km2, a tower needs to be kept by default: at or above the
# first it is rated Good, at or above the second Worth testing. Must match
# GOOD_AREA_KM2 and TESTING_AREA_KM2 in static/setup.js.
# See docs/features/towers.md#which-towers-are-kept-by-default
DEFAULT_KEEP_GOOD_AREA_KM2 = 2000
DEFAULT_KEEP_TESTING_AREA_KM2 = 500
# The most an owner may tick by hand on the wizard's tower step.
# See docs/features/towers.md#choosing-what-to-cache
MAX_CACHED_TOWERS_BY_HAND = 10

# Covers the upstream's two geocoders at 10s each plus its Nominatim throttle.
# See docs/features/towers.md#timeouts-and-limits
GEOCODE_TIMEOUT_S = 30
# Mirrors the upstream's AddressQuery bound, so we refuse before it 422s.
GEOCODE_QUERY_MAX_LENGTH = 200
ELEVATION_TIMEOUT_S = 15


def _cacheable_towers(towers):
    """Screen finder results before they back /config's preset picker.

    Drops towers without a usable position and trims over-long names, the
    search-path twin of cache_add's checks. The picker assigns values past
    the form's own validation. See docs/features/towers.md#screening-cached-towers.
    """
    from app import app

    kept = []
    for tower in towers:
        if not isinstance(tower, dict):
            continue
        try:
            latitude = float(tower.get("latitude"))
            longitude = float(tower.get("longitude"))
        except (TypeError, ValueError):
            continue
        if not (-90 <= latitude <= 90) or not (-180 <= longitude <= 180):
            continue
        # Trim, don't drop: TX_NAME_MAX_LENGTH is retina-telemetry's
        # tx_callsign limit. Both keys, as the picker falls back callsign -> name.
        trimmed = dict(tower)
        for key in ("callsign", "name"):
            value = trimmed.get(key)
            if isinstance(value, str) and len(value) > TX_NAME_MAX_LENGTH:
                trimmed[key] = value[:TX_NAME_MAX_LENGTH]
        kept.append(trimmed)

    if len(kept) != len(towers):
        app.logger.warning(
            f"Dropped {len(towers) - len(kept)} tower search result(s) with "
            "unusable coordinates before caching"
        )
    return kept


def _default_cached(towers):
    """The towers a search caches by itself: the best few worth trying.

    Rated Good first, then Worth testing, never one rated below that, in the
    finder's own order. A finder that sends no detect area keeps its first
    few, as before. Auto-Calibrate tries what is cached, so a weak tower here
    costs it time. See docs/features/towers.md#which-towers-are-kept-by-default.
    """

    def area(tower):
        value = tower.get("expected_area_km2")
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    if all(area(t) is None for t in towers):
        return towers[:MAX_CACHED_TOWERS]
    good = [t for t in towers if (area(t) or 0) >= DEFAULT_KEEP_GOOD_AREA_KM2]
    testing = [t for t in towers if DEFAULT_KEEP_TESTING_AREA_KM2 <= (area(t) or 0) < DEFAULT_KEEP_GOOD_AREA_KM2]
    return (good + testing)[:MAX_CACHED_TOWERS]


@bp.route("/search", methods=["POST"])
def search():
    """Proxy RF-profile tower search to retina-server API."""
    from app import TOWER_FINDER_URL, app, device_state

    body = request.get_json()
    if not body:
        return jsonify({"error": "Missing JSON body"}), 400

    if body.get("lat") is None or body.get("lon") is None:
        return jsonify({"error": "lat and lon are required"}), 400

    measurements = body.get("measurements") or []

    try:
        if measurements:
            # Measurement-enriched POST: gives the tower-finder actual RF data
            # so it can rank towers by signal match rather than geography alone.
            post_body = {
                "lat": body["lat"],
                "lon": body["lon"],
                "measurements": measurements,
            }
            if body.get("radius_km") is not None:
                post_body["radius_km"] = body["radius_km"]
            if body.get("limit") is not None:
                post_body["limit"] = body["limit"]
            if body.get("source") is not None:
                post_body["source"] = body["source"]
            resp = http_requests.post(
                f"{TOWER_FINDER_URL}/api/towers",
                json=post_body,
                timeout=90,
            )
        else:
            params = {"lat": body["lat"], "lon": body["lon"]}
            if body.get("altitude") is not None:
                params["altitude"] = body["altitude"]
            if body.get("radius_km") is not None:
                params["radius_km"] = body["radius_km"]
            if body.get("limit") is not None:
                params["limit"] = body["limit"]
            if body.get("source") is not None:
                params["source"] = body["source"]
            if body.get("frequencies") is not None:
                params["frequencies"] = body["frequencies"]
            resp = http_requests.get(
                f"{TOWER_FINDER_URL}/api/towers",
                params=params,
                timeout=90,
            )
        resp.raise_for_status()
        result = resp.json()
        towers = _cacheable_towers(result.get("towers") or [])
        # The wizard's tower step owns the list it keeps (cache: false) and
        # saves it through /towers/cache/set; caching here would replace the
        # owner's picks on every search. Defaults on for any older page.
        # See docs/features/towers.md#choosing-what-to-cache
        # A list with nothing worth keeping still saves, empty: the cache's
        # lat/lon is where /set-up resumes the search after a reload.
        if towers and body.get("cache", True) is not False:
            keep = _default_cached(towers)
            try:
                device_state.save_towers_cache(body["lat"], body["lon"], keep)
            except Exception as e:
                app.logger.warning(f"Failed to cache tower search results: {e}")
        return jsonify(result)
    except http_requests.Timeout:
        return jsonify({"error": "Tower search timed out, try again"}), 504
    except http_requests.RequestException as e:
        app.logger.warning(f"Tower search failed: {e}")
        return jsonify({"error": "Unable to reach tower finder service"}), 502
    except Exception as e:
        app.logger.error(f"Tower search unexpected error: {e}")
        return jsonify({"error": "Tower search failed, check server logs"}), 500


@bp.route("/geocode", methods=["POST"])
def geocode():
    """Resolve a typed address to coordinates, via the tower-finder service.

    Passes the upstream's 404 (unknown address) and 503 (geocoder
    unreachable) through, since the owner acts differently on each. Never log
    the query text. See docs/features/towers.md#address-lookup.
    """
    from app import TOWER_FINDER_URL, app

    body = request.get_json(silent=True) or {}
    query = (body.get("query") or "").strip()
    if not query:
        return jsonify({"error": "Enter an address to look up"}), 400
    if len(query) > GEOCODE_QUERY_MAX_LENGTH:
        return jsonify({"error": "That address is too long to look up"}), 400

    try:
        resp = http_requests.post(
            f"{TOWER_FINDER_URL}/api/geocode",
            json={"query": query},
            timeout=GEOCODE_TIMEOUT_S,
        )
        if resp.status_code == 404:
            return jsonify({"error": _upstream_detail(
                resp, "No match for that address")}), 404
        if resp.status_code == 503:
            return jsonify({"error": _upstream_detail(
                resp, "Address lookup is unavailable right now")}), 503
        resp.raise_for_status()
        return jsonify(resp.json())
    except http_requests.Timeout:
        return jsonify({"error": "Address lookup timed out, try again"}), 504
    except http_requests.RequestException as e:
        app.logger.warning(f"Address lookup failed: {e}")
        return jsonify({"error": "Unable to reach the address lookup service"}), 502
    except Exception as e:
        app.logger.error(f"Address lookup unexpected error: {e}")
        return jsonify({"error": "Address lookup failed, check server logs"}), 500


@bp.route("/elevation")
def elevation():
    """Ground elevation at a point, for prefilling the altitude box.

    Advisory: the wizard swallows failures. GET, matching the upstream, which
    also keeps it clear of CSRF. See docs/features/towers.md#elevation-prefill.
    """
    from app import TOWER_FINDER_URL, app

    try:
        lat = float(request.args.get("lat", ""))
        lon = float(request.args.get("lon", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "lat and lon are required"}), 400
    if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return jsonify({"error": "lat and lon are out of range"}), 400

    try:
        resp = http_requests.get(
            f"{TOWER_FINDER_URL}/api/elevation",
            params={"lat": lat, "lon": lon},
            timeout=ELEVATION_TIMEOUT_S,
        )
        resp.raise_for_status()
        return jsonify(resp.json())
    except http_requests.RequestException as e:
        # Info, not warning: a missing prefill needs no action.
        app.logger.info(f"Elevation lookup failed: {e}")
        return jsonify({"error": "Unable to reach the elevation service"}), 502


def _upstream_detail(resp, fallback):
    """The upstream's own sentence, or ours when it did not send one.

    FastAPI's `detail` is a list of field errors on a validation failure;
    only a plain string is shown to an owner.
    """
    try:
        detail = (resp.json() or {}).get("detail")
    except ValueError:
        return fallback
    return detail if isinstance(detail, str) and detail.strip() else fallback


def _refused_while_the_wizard_runs():
    """409 while the setup wizard is in progress, otherwise None.

    The wizard's tower step owns the list then and replaces it whole, so an
    add or remove from a Configuration page tab left open would be undone by
    its next save, and a remove by position could hit the wrong tower after
    it re-sorts. See docs/features/towers.md#the-tower-cache.
    """
    from app import device_state

    if device_state.is_setup_wizard_in_progress():
        return jsonify({
            "success": False,
            "error": "The setup wizard is choosing this node's towers. "
                     "Finish or leave it, then change them here.",
        }), 409
    return None


@bp.route("/cache/add", methods=["POST"])
def cache_add():
    """Manually add a tower to the cached tower-preset list."""
    from app import device_state

    refused = _refused_while_the_wizard_runs()
    if refused:
        return refused

    body = request.get_json()
    if not body:
        return jsonify({"success": False, "error": "Missing JSON body"}), 400

    callsign = (body.get("callsign") or "").strip()
    try:
        frequency_mhz = float(body.get("frequency_mhz"))
        latitude = float(body.get("latitude"))
        longitude = float(body.get("longitude"))
        altitude_m = float(body.get("altitude_m") or 0)
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Frequency, latitude, longitude, and altitude must be numbers"}), 400

    if not callsign:
        return jsonify({"success": False, "error": "Name/callsign is required"}), 400
    # Also checked in LocationFormConfig; here so the error lands on this field.
    if len(callsign) > TX_NAME_MAX_LENGTH:
        return jsonify({
            "success": False,
            "error": f"Name/callsign must be {TX_NAME_MAX_LENGTH} characters or fewer",
        }), 400
    if not (-90 <= latitude <= 90):
        return jsonify({"success": False, "error": "Latitude must be between -90 and 90"}), 400
    if not (-180 <= longitude <= 180):
        return jsonify({"success": False, "error": "Longitude must be between -180 and 180"}), 400

    device_state.add_tower_to_cache({
        "callsign": callsign,
        "name": callsign,
        "frequency_mhz": frequency_mhz,
        "latitude": latitude,
        "longitude": longitude,
        "altitude_m": altitude_m,
        "source": "manual",
    })
    cache = device_state.get_towers_cache()
    return jsonify({"success": True, "towers": cache["towers"], "cached_at": cache["cached_at"]})


@bp.route("/cache/set", methods=["POST"])
def cache_set():
    """Replace the cached tower-preset list with the towers the owner kept.

    The wizard's tower step, which owns the list it keeps (its searches pass
    cache: false). The list also carries towers added by hand on the
    Configuration page (source "manual"), which the wizard keeps as they are.
    Every tower is screened as the search screens them; only the finder's
    towers count toward MAX_CACHED_TOWERS_BY_HAND, since the Configuration
    page's add has no cap of its own.
    See docs/features/towers.md#choosing-what-to-cache.
    """
    from app import device_state

    body = request.get_json(silent=True)
    if not body:
        return jsonify({"success": False, "error": "Missing JSON body"}), 400

    try:
        lat = float(body.get("lat"))
        lon = float(body.get("lon"))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "lat and lon are required"}), 400
    towers = body.get("towers")
    if not isinstance(towers, list):
        return jsonify({"success": False, "error": "towers must be a list"}), 400
    picked = [t for t in towers if not (isinstance(t, dict) and t.get("source") == "manual")]
    if len(picked) > MAX_CACHED_TOWERS_BY_HAND:
        return jsonify({
            "success": False,
            "error": f"Keep at most {MAX_CACHED_TOWERS_BY_HAND} towers",
        }), 400

    kept = _cacheable_towers(towers)
    device_state.save_towers_cache(lat, lon, kept)
    cache = device_state.get_towers_cache() or {}
    return jsonify({"success": True, "towers": cache.get("towers", []),
                    "cached_at": cache.get("cached_at")})


@bp.route("/cache/remove", methods=["POST"])
def cache_remove():
    """Remove a tower from the cached tower-preset list by its position."""
    from app import device_state

    refused = _refused_while_the_wizard_runs()
    if refused:
        return refused

    body = request.get_json()
    if not body or body.get("index") is None:
        return jsonify({"success": False, "error": "Missing index"}), 400

    try:
        index = int(body["index"])
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "index must be an integer"}), 400

    if not device_state.remove_tower_from_cache(index):
        return jsonify({"success": False, "error": "Tower not found"}), 404

    cache = device_state.get_towers_cache() or {}
    return jsonify({"success": True, "towers": cache.get("towers", []), "cached_at": cache.get("cached_at")})


@bp.route("/spectrum/events")
def spectrum_events():
    """Proxy SSE stream from retina-spectrum."""
    from app import RETINA_SPECTRUM_URL

    def generate():
        try:
            with http_requests.get(
                f"{RETINA_SPECTRUM_URL}/api/events",
                stream=True,
                timeout=(5, None),
            ) as r:
                for chunk in r.iter_content(chunk_size=None):
                    if chunk:
                        yield chunk
        except Exception:
            yield b'data: {"type":"error"}\n\n'

    return Response(
        stream_with_context(generate()),
        content_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )



@bp.route("/select", methods=["POST"])
def select():
    """Save RX + TX location to user.yml, then queue a config apply.

    Returns 202 once queued; poll /config/apply/status for progress.
    See docs/features/towers.md#saving-a-tower-selection.
    """
    from app import apply_service, config_mgr, device_state, get_node_id, node_name

    data = request.get_json()
    if not data:
        return jsonify({"success": False, "error": "Missing JSON body"}), 400

    node_id = get_node_id()
    location_flat = {
        "rx_latitude": data.get("rx_latitude"),
        "rx_longitude": data.get("rx_longitude"),
        "rx_altitude": data.get("rx_altitude"),
        # Same rule as /config/save, so the wizard cannot write a different
        # receiver name. See docs/features/config-editor.md#receiver-name
        "rx_name": receiver_name(node_name.get(), node_id),
        "tx_latitude": data.get("tx_latitude"),
        "tx_longitude": data.get("tx_longitude"),
        "tx_altitude": data.get("tx_altitude"),
        "tx_name": data.get("tx_callsign", ""),
    }

    try:
        validated = LocationFormConfig(**location_flat)
    except ValidationError as e:
        errors = ConfigManager.format_validation_errors(e, "location")
        return jsonify({"success": False, "errors": errors}), 400

    # The model allows an empty location; this endpoint must not unsite a node.
    if not validated.is_located:
        return jsonify({
            "success": False,
            "errors": {"location": "a tower selection must carry a full receiver "
                                   "and transmitter position"},
        }), 400

    location_nested = ConfigManager.unflatten_location_from_form(location_flat)
    existing_user = config_mgr.load_user_config()

    new_user_config = dict(existing_user)
    new_user_config["location"] = location_nested

    # Set center frequency from tower broadcast frequency (MHz -> Hz), with the
    # sample rate and notches that suit its band. The wizard's calibrate step
    # shows the notches, so they are returned as `filters`.
    # See docs/features/towers.md#capture-settings-follow-the-band
    filters = None
    frequency_mhz = data.get("frequency_mhz")
    if frequency_mhz is not None:
        try:
            fc_hz = int(float(frequency_mhz) * 1_000_000)
            band = band_capture_settings(fc_hz)
            capture = dict(new_user_config.get("capture", {}) or {})
            capture["fc"] = fc_hz
            capture["fs"] = band["fs"]
            device = dict(capture.get("device", {}) or {})
            device["dabNotch"] = band["dabNotch"]
            device["rfNotch"] = band["rfNotch"]
            capture["device"] = device
            new_user_config["capture"] = capture
            filters = {"dab_notch": band["dabNotch"], "rf_notch": band["rfNotch"]}
        except (ValueError, TypeError):
            pass

    config_mgr.save_user_config(new_user_config)

    if not config_mgr.is_retina_node_installed():
        return jsonify({"success": True, "applied": False, "filters": filters})

    in_progress, reason = device_state.is_any_update_in_progress()
    if in_progress:
        return jsonify({"success": False,
                        "error": f"{reason}. Choose a tower once it finishes."}), 409

    # The user.yml write above stays synchronous; only merge + restart is
    # queued. A calibration in flight is refused inside request(), not here.
    # See docs/features/towers.md#saving-a-tower-selection
    try:
        return jsonify({"success": True, "status": apply_service.request(),
                        "filters": filters}), 202
    except ConfigChangeRefused as refused:
        return jsonify({"success": False, "error": refused.reason}), 409
