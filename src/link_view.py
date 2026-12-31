"""Which view of the account link a page shows, from the telemetry status document.

The one mapping for the link page, the setup's account step and the home page.
static/link.js repeats it for a page that is already open: change both together.
See docs/features/desktop-mode.md#linking-to-an-account.
"""

# The states of the document that are views of their own.
_STATES = ("unlinked", "starting", "waiting", "approved", "linked", "denied",
           "expired", "link_again", "other_computer")


def view_name(telemetry):
    """The view for what TelemetryStatus.read() returned, None included."""
    if not telemetry or telemetry.get("stale"):
        return "not_running"
    link = telemetry.get("link") or {}
    state, reason = link.get("state"), link.get("reason")
    if state == "unavailable":
        return "no_machine_id" if reason == "no_machine_id" else "server_off"
    if state == "refused":
        return "desktop_limit" if reason == "desktop_limit" else "config"
    return state if state in _STATES else "checking"
