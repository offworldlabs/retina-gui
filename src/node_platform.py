"""Which kind of node this GUI runs on: a Pi (the default) or a desktop computer.

On a desktop node the GUI is a container inside the retina-node compose project
it drives. See docs/features/desktop-mode.md.
"""

import functools
import os

from flask import jsonify

__all__ = ["host_only", "is_desktop"]


def is_desktop():
    """True when RETINA_PLATFORM is `desktop`. Read on every call, not at import."""
    return os.environ.get("RETINA_PLATFORM", "pi").strip().lower() == "desktop"


def host_only(feature):
    """Decorate a Flask view that needs the Pi host: a 404 on a desktop node."""
    def decorator(view):
        @functools.wraps(view)
        def wrapper(*args, **kwargs):
            if is_desktop():
                return jsonify(error=f"{feature} is not available on a desktop node"), 404
            return view(*args, **kwargs)
        return wrapper
    return decorator
