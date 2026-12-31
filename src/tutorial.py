"""The guided tutorial: what it points at, in what order, and what it says.

Pure data and URL building, no Flask. See docs/features/tutorial.md.
"""

from node_platform import is_desktop

# Configuration is two pages: Node Settings, then Radar Settings.
# See docs/features/config-editor.md#two-pages
SUMMARY, HOME, NODE_SETTINGS, CONFIG = "/summary", "/", "/config/node", "/config"

# Where the Controller step sends an owner who wants every view explained.
NODE_DATA_WIKI_URL = "https://github.com/offworldlabs/owl-os/wiki/3-Understanding-Node-Data"
# Where the closing step sends an owner who wants to read more.
WIKI_URL = "https://github.com/offworldlabs/owl-os/wiki"


def _target(name, arrow=True, host_only=False):
    """One highlighted region: every element whose data-tutorial lists `name`.
    A `host_only` region is not on the page of a desktop node."""
    return {"name": name, "arrow": arrow, "host_only": host_only}


def _image(name, width, height, alt, marks=()):
    """An example image. The size is the file's own, so the card can be laid
    out before the image arrives; tests/test_tutorial.py checks it matches.

    `marks` are (x, y) points in the image's own pixels that the step points
    at. See docs/features/tutorial.md#example-images.
    """
    return {"url": f"/static/tutorial/{name}", "width": width, "height": height, "alt": alt,
            "marks": [{"x": x, "y": y} for x, y in marks]}


def _radar(marks):
    """The Passive Radar capture, pointing at `marks`. Shared by its three steps."""
    return _image("passive-radar.jpg", 1328, 631,
                  "The Passive Radar display: white and orange dots on a delay-Doppler map",
                  marks)


def _step(page, title, body, targets, image=None, link=None, click=False, closing=False,
          welcome=False, host_only=False, desktop_body=None):
    """One step. `click` makes it a hand-over: the owner clicks the lit thing
    itself to go on. See docs/features/tutorial.md#click-through-steps.
    `closing` marks the step every run ends on, whatever it toured.
    See docs/features/tutorial.md#which-steps-run.
    `welcome` marks the greeting every run opens with: it points at nothing,
    stands in the middle of the page, and its title carries the owner's name.
    See docs/features/tutorial.md#the-welcome.
    Every step carries `centred`: a card that stands in the middle of the page and
    is not the welcome. Only a desktop node's closing step has it.
    `host_only` leaves the step out on a desktop node, and `desktop_body` is what
    it says there instead. See docs/features/desktop-mode.md#hidden-features."""
    return {
        "page": page,
        "title": title,
        "body": body,
        "targets": [t if isinstance(t, dict) else _target(t) for t in targets],
        "image": image,
        "link": link,
        "click": click,
        "closing": closing,
        "welcome": welcome,
        "centred": False,
        "host_only": host_only,
        "desktop_body": desktop_body,
    }


# What the welcome says. The title is finished by `welcome_title` once the
# owner's name is known; the body is the same for everyone.
WELCOME_BODY = ("This short tour shows you around your node: what each page is for, "
                "what the radar views mean, and where the settings live. "
                "It takes a few minutes, and you can skip it at any time.")


def welcome_title(name):
    """"Welcome, <name>!" from the first name on the contact record, or a plain
    "Welcome!" when none was given."""
    name = str(name or "").strip()
    return f"Welcome, {name}!" if name else "Welcome!"


# Order is the tour. Each body is a sentence or two, and each target name must exist
# as a data-tutorial token on its page: tests/test_tutorial.py checks both.
# See docs/features/tutorial.md#steps.
STEPS = (
    # ── The welcome: every run opens with it, on whichever page the run
    # starts. Its page here is Summary so STEPS stays in page order;
    # steps_for moves it to Home for a single node. ──
    _step(SUMMARY, "Welcome!", WELCOME_BODY, [], welcome=True),

    # ── Summary: only toured when there is more than one node ──
    _step(SUMMARY, "List of nodes",
          "Every node on your network is listed here and in the tabs at the top, "
          "and clicking either one opens that node.",
          ["summary-nodes", "fleet-tabs"]),
    _step(SUMMARY, "Resources",
          "These links open the Offworld Labs site, the Retina Wiki, the Network "
          "Map and Dashboard, Passive Radar News and the blah2 community Discord.",
          ["summary-resources"]),
    _step(SUMMARY, "If you need help",
          "When something is not working, ask on the Retina Discord or email us "
          "from here.",
          ["summary-help"]),
    _step(SUMMARY, "Doppler Mapping Tool",
          "Draw a flight path across the sky and press Play to get a feel for the "
          "range and Doppler your node records as an aircraft passes.",
          ["summary-sim"]),
    _step(SUMMARY, "Open your node",
          "Click this node's card or its tab in the bar at the top to continue to "
          "its Views page.",
          ["summary-this-node", "fleet-this-tab"], click=True),

    # ── Home ──
    # Says "highlighted", never "first": tabs keep one fixed order on every
    # node. See docs/features/fleet-and-naming.md#fleet-order.
    _step(HOME, "Your node's Views page",
          "This is your node's Views page, headed with the name of its site, "
          "and the highlighted tab at the top always shows which node you are "
          "looking at.",
          ["home-head", _target("fleet-this-tab", host_only=True)],
          desktop_body="This is your node's Views page, headed with the name of its site."),
    _step(HOME, "System information",
          "Listening on names the broadcast tower this node is tuned to, and "
          "Telemetry shows whether it is streaming and the identifier you use to "
          "find its data.",
          ["home-system"],
          desktop_body="Listening on names the broadcast tower this node is tuned to, "
          "and the card below it shows whether this computer is linked to your "
          "retina.fm account."),
    # Passive Radar takes three steps on one picture, each pointing at dots in it.
    _step(HOME, "Passive Radar: detections",
          "Opens the live radar display, where each white dot is an object your "
          "node has detected.",
          ["svc-radar"],
          image=_radar([(983, 513), (1189, 363)])),
    _step(HOME, "Passive Radar: expected flights",
          "Each orange dot is where a flight is expected to appear, worked out "
          "from its ADS-B position.",
          ["svc-radar"],
          image=_radar([(591, 173), (481, 459)])),
    _step(HOME, "Passive Radar: do they line up?",
          "The goal is for the white and orange dots to line up, but a miss does "
          "not always mean a problem, because the antenna's cone may not face "
          "that aircraft.",
          ["svc-radar"],
          image=_radar([(660, 280), (1002, 232)])),
    _step(HOME, "Passive Radar: Max-Hold",
          "The display's Max-Hold view holds the previous 10 seconds of detection "
          "data, so a moving object leaves a trail.",
          ["svc-radar"],
          image=_image("max-hold.jpg", 1257, 570,
                       "The Max-Hold display: the same map with echoes drawn out into trails")),
    _step(HOME, "ADS-B Map",
          "Opens a live map of nearby aircraft, best read with the radar's Max-Hold view open "
          "beside it while you think about which way your antenna is facing.",
          ["svc-adsb"],
          image=_image("adsb-map.jpg", 1045, 666,
                       "The ADS-B Map: aircraft drawn on a map around the node")),
    _step(HOME, "Tracker",
          "Opens the Tracker, which keeps up to 4 hours of data and lets you sort "
          "by detections not associated with a track, ADS-B verified tracks, and "
          "more.",
          ["svc-tracker"],
          image=_image("tracker.jpg", 1328, 547,
                       "The Tracker: tracks drawn across a delay-Doppler plot, with its filters")),
    _step(HOME, "Controller",
          "Opens the full list of radar views for a few more specialised "
          "displays, and the wiki explains what each one shows.",
          ["svc-controller"],
          link={"label": "Understanding Node Data", "url": NODE_DATA_WIKI_URL}),
    _step(HOME, "Open Node Settings",
          "Click Node in the bar under the node tabs to continue to the first "
          "of the two settings pages.",
          ["subnav-node"], click=True,
          desktop_body="Click Node in the bar at the top to continue to the first "
                       "of the two settings pages."),

    # ── Node Settings ──
    _step(NODE_SETTINGS, "Welcome to your settings",
          "Settings are split across two tabs: Node manages the node itself "
          "and Radar tunes the radar, each with its sections listed in the "
          "menu on the left. The tour skips the sections you "
          "already completed during setup, but they can all be found here.",
          ["subnav-node", "subnav-config", _target("cfg-head", arrow=False), "cfg-side"]),
    _step(NODE_SETTINGS, "Wi-Fi network",
          "Shows the Ethernet and Wi-Fi connection and is where you choose the "
          "Wi-Fi network this node joins.",
          ["cfg-network-nav", _target("cfg-network", arrow=False)], host_only=True),
    _step(NODE_SETTINGS, "Open Radar Settings",
          "Click Radar in the bar under the node tabs to continue to "
          "the page where you tune the radar.",
          ["subnav-config"], click=True,
          desktop_body="Click Radar in the bar at the top to continue to "
                       "the page where you tune the radar."),

    # ── Radar Settings ──
    # After the Apply step these follow the page from top to bottom.
    # Mode is staged with the form, so everything on this page but SSH Access
    # waits for Apply. See docs/features/tutorial.md#steps.
    _step(CONFIG, "Apply your changes",
          "When you change a setting on this page, press Apply changes before "
          "you leave, and allow 30 seconds to a minute for the change to take "
          "effect.",
          ["cfg-apply"]),
    _step(CONFIG, "Mode",
          "Switch the node between Radar, a live Spectrum analyser and SDRconnect "
          "for a desktop SDR app; the radar pauses in the other two.",
          ["cfg-mode-nav", _target("cfg-mode", arrow=False)],
          desktop_body="Switch the node between Radar and a live Spectrum analyser; "
                       "the radar pauses while the analyser runs."),
    _step(CONFIG, "Cached Towers",
          "Lists the broadcast towers found near you during setup, where picking "
          "one fills in the Tower section below and you can add or remove towers "
          "by hand.",
          ["cfg-cached-nav", _target("cfg-cached", arrow=False)]),
    _step(CONFIG, "Tower",
          "Holds the tower the radar listens to, with its position and center "
          "frequency, alongside where your receiver stands.",
          ["cfg-tower-nav", _target("cfg-tower", arrow=False)]),
    # Capture takes four steps and Tracking a fifth: together they are how an
    # owner tunes the node. See docs/features/tutorial.md#tuning-steps.
    _step(CONFIG, "Capture: signal peak",
          "Signal peak shows how strongly each tuner is receiving the tower, in "
          "dBFS, and you want it as high as you can get it without overloading "
          "it.",
          ["cfg-peak", _target("cfg-capture-nav", arrow=False)],
          image=_image("signal-peak.png", 786, 169,
                       "The Signal peak meter with both tuners in the green and amber, near -9 dBFS")),
    _step(CONFIG, "Capture: overload",
          "Push the signal too high and the radio overloads: the reading turns "
          "to a red overload, and a box under the meter offers Quick Calibrate "
          "or the safest settings.",
          ["cfg-peak", _target("cfg-capture-nav", arrow=False)],
          image=_image("signal-overload.png", 774, 167,
                       "The Signal peak meter with one tuner reading overload in red")),
    # Two steps, not one: the buttons and the gain rows are too far apart to
    # both be on screen in a short window.
    _step(CONFIG, "Capture: automatic calibration",
          "The easiest way to get there is an automatic calibration: Quick "
          "Calibrate finds the best gain for your current tower, and "
          "Auto-Calibrate also tries other towers, then waits for a flight "
          "overhead and tunes against it.",
          ["cfg-calibrate", _target("cfg-capture-nav", arrow=False)]),
    _step(CONFIG, "Capture: manual settings",
          "Or experiment by hand with the Reference and Surveillance Gain "
          "Reduction settings, the Low Noise Amplifier State and the DAB and RF "
          "notch filters, applying each change and watching Signal peak.",
          ["cfg-manual", _target("cfg-capture-nav", arrow=False)]),
    _step(CONFIG, "ADS-B settings",
          "ADS-B Truth and tar1090 choose where aircraft positions come from, so "
          "radar detections can be matched against known flights.",
          ["cfg-adsb-nav", _target("cfg-adsb", arrow=False)]),
    _step(CONFIG, "SSH Access",
          "Lists the public keys allowed to log in to this node from a terminal, "
          "and is where you add your own.",
          ["cfg-ssh-nav", _target("cfg-ssh", arrow=False)], host_only=True),

    # ── Back on Summary to close ──
    # Every run ends here, a single node's too: it is where the links are.
    _step(SUMMARY, "That's everything",
          "That's everything! To learn more, visit our GitHub wiki, and don't "
          "forget to reach out to us if you have issues or more questions.",
          ["summary-resources", "summary-help"],
          link={"label": "Retina Wiki", "url": WIKI_URL}, closing=True),
)


def _summary_run(include_summary):
    """A desktop node serves no Summary page, so no run tours it."""
    return include_summary and not is_desktop()


def _shown(step, desktop):
    """The step as one run sees it, without the desktop markers. On a desktop
    node the closing step stays on Home, where a centred card stands in for
    Summary's links."""
    shown = {k: v for k, v in step.items() if k not in ("host_only", "desktop_body")}
    shown["targets"] = [{k: v for k, v in t.items() if k != "host_only"}
                        for t in step["targets"] if not (desktop and t["host_only"])]
    if desktop:
        shown["body"] = step["desktop_body"] or step["body"]
        if step["closing"]:
            shown.update(page=HOME, targets=[], centred=True)
    return shown


def steps_for(include_summary):
    """The steps of one run: everything, or everything but Summary's opening
    steps. The welcome opens every run, on the page the run starts on, and
    the closing step, also on Summary, ends every run. A desktop node leaves
    out its host-only steps and closes on Home.
    See docs/features/desktop-mode.md#hidden-features."""
    desktop = is_desktop()
    include_summary = _summary_run(include_summary)
    steps = []
    for s in STEPS:
        if desktop and s["host_only"]:
            continue
        if s["welcome"]:
            steps.append(dict(_shown(s, desktop), page=SUMMARY if include_summary else HOME))
        elif include_summary or s["page"] != SUMMARY or s["closing"]:
            steps.append(_shown(s, desktop))
    return steps


def step_url(page, number, include_summary=False, demo=False):
    """Where step `number` (1-based) lives.

    The run's shape travels in the URL beside the step number, because the
    number is a position in this run's step list and the two are only meaningful
    together. See docs/features/tutorial.md#which-steps-run.
    """
    url = f"{page}?tutorial={number}"
    if include_summary:
        url += "&summary=1"
    if demo:
        url += "&demo=1"
    return url


def first_url(include_summary, demo=False):
    """Where a run starts."""
    return step_url(steps_for(include_summary)[0]["page"], 1,
                    _summary_run(include_summary), demo)


def payload(path, step_arg, include_summary, demo=False, owner_name=None):
    """What the page needs to run the tour from this request, or None.

    None unless `step_arg` names a step that lives on `path`, so a stale or
    hand-edited link renders the plain page instead of a tour pointing at
    things that are not there. `owner_name` finishes the welcome's title.
    """
    include_summary = _summary_run(include_summary)
    steps = steps_for(include_summary)
    try:
        number = int(step_arg)
    except (TypeError, ValueError):
        return None
    if not 1 <= number <= len(steps) or steps[number - 1]["page"] != path:
        return None

    def finished(s):
        return dict(s, title=welcome_title(owner_name)) if s["welcome"] else s

    return {
        "current": number - 1,
        "steps": [dict(finished(s), url=step_url(s["page"], i, include_summary, demo))
                  for i, s in enumerate(steps, start=1)],
        # Finishing stays on the page the closing step is on: Summary, whose links
        # it has just pointed at, or Home on a desktop node.
        "exit_url": steps[-1]["page"] + ("?demo=1" if demo else ""),
    }
