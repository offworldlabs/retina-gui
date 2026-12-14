"""The one place retina-gui builds a `docker compose` command line.

On a Pi, run() is a plain subprocess.run. On a desktop node the GUI is itself a
container in the project, so every call gets the node's environment from the
RETINA_DESKTOP_ENV file and is rewritten or refused so that it can never stop,
recreate or remove PROTECTED_SERVICES. See docs/features/desktop-mode.md#compose-calls.
"""

import logging
import os
import subprocess

from node_platform import is_desktop

log = logging.getLogger(__name__)

PROJECT = "retina-node"
# The GUI's own container and the Mender identity pair. Each one's
# container_name equals its service name, which stack_reconcile relies on.
PROTECTED_SERVICES = ("retina-gui", "mender-auth", "node-identity")
SDRPLAY_SERVICE = "sdrplay-api"

# Subcommands that create, start, stop or remove containers. On a desktop node
# each must name its services; only `up` is expanded when it does not.
_LIFECYCLE = frozenset({"up", "stop", "restart", "rm", "start", "kill", "create", "pause", "unpause"})

# Options that take their value as the next token. Any other option is taken as boolean.
_GLOBAL_VALUE_OPTIONS = frozenset({
    "-p", "--project-name", "--profile", "-f", "--file", "--env-file",
    "--project-directory", "--ansi", "--progress", "--parallel"})
_VALUE_OPTIONS = {
    "up": frozenset({"-t", "--timeout", "--wait-timeout", "--scale", "--pull",
                     "--exit-code-from", "--attach", "--no-attach"}),
    "create": frozenset({"--scale", "--pull"}),
    "start": frozenset({"--wait-timeout"}),
    "stop": frozenset({"-t", "--timeout"}),
    "restart": frozenset({"-t", "--timeout"}),
    "kill": frozenset({"-s", "--signal"}),
    "run": frozenset({"-e", "--env", "--name", "-v", "--volume", "-w", "--workdir", "-u", "--user",
                      "--entrypoint", "-l", "--label", "-p", "--publish", "--pull"}),
}


def run(args, *, cwd, project=PROJECT, **kwargs) -> subprocess.CompletedProcess:
    """Run `docker compose -p <project> <args>` in `cwd`.

    Pi: exactly subprocess.run(argv, cwd=cwd, **kwargs). Desktop: runs with the
    RETINA_DESKTOP_ENV overlay, adds --no-deps to `up` and `run`, drops
    --remove-orphans and names the services of a bare `up`. Returns a failed
    CompletedProcess, without running anything, when the overlay or the service
    list is unavailable. Raises ValueError for any call that would touch a
    protected service. Subprocess exceptions propagate.
    """
    argv = ["docker", "compose", "-p", project, *args]
    if not is_desktop():
        return subprocess.run(argv, cwd=cwd, **kwargs)

    # Never fall back to the GUI's own environment: its DATA_DIR is not the node's.
    env, problem = _desktop_env()
    if env is None:
        return _not_run(argv, problem, kwargs)

    args = list(args)
    sub_at, services, scaled, end = _parse(args)
    sub = args[sub_at] if sub_at is not None else None
    touched = sorted({name.split("=", 1)[0] for name in services + scaled} & set(PROTECTED_SERVICES))
    if sub == "down" or touched:
        raise ValueError(f"refusing `{' '.join(argv)}` on a desktop node: it would touch "
                         f"{', '.join(touched) or 'the whole project'}")
    if sub_at is not None:
        options = [a for a in args[sub_at + 1:end] if a != "--remove-orphans"]
        # Without it compose starts dependencies, and node-identity is one.
        if sub in ("up", "run") and "--no-deps" not in options:
            options.insert(0, "--no-deps")
        args = [*args[:sub_at + 1], *options, *args[end:]]

    if sub in _LIFECYCLE and not services:
        if sub != "up":
            raise ValueError(f"refusing `{' '.join(argv)}` on a desktop node: name the services")
        names = desktop_services(cwd, project=project, options=args[:sub_at])
        # The SDR API is recreated only by restart_sdrplay_service, before its settle window.
        if names and "--force-recreate" in args:
            names = [name for name in names if name != SDRPLAY_SERVICE]
        if not names:
            return _not_run(argv, "could not list the services to bring up", kwargs)
        args += names

    return subprocess.run(["docker", "compose", "-p", project, *args], cwd=cwd, env=env, **kwargs)


def desktop_services(cwd, project=PROJECT, timeout=30, *, options=()) -> list[str] | None:
    """The project's services in compose's order, minus PROTECTED_SERVICES.

    Lists through run(), so a desktop node uses its overlay environment. Services
    behind an inactive profile are left out (retina-spectrum, unless `options`
    carries `--profile spectrum`). None on any failure, which is logged.
    """
    try:
        result = run([*options, "config", "--services"], cwd=cwd, project=project,
                     capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        log.error("Could not list the %s services: %s", project, e)
        return None
    if result.returncode != 0:
        log.error("Could not list the %s services: %s", project, (result.stderr or result.stdout).strip())
        return None
    return [name for name in result.stdout.split() if name not in PROTECTED_SERVICES]


def _desktop_env():
    """(os.environ overlaid with the RETINA_DESKTOP_ENV file, None), or (None, why not).

    The file must set DATA_DIR: os.environ holds the GUI's own, which is not the node's.
    See docs/features/desktop-mode.md#compose-calls.
    """
    path = os.environ.get("RETINA_DESKTOP_ENV", "").strip()
    if not path:
        return None, "RETINA_DESKTOP_ENV is not set"
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        return None, f"cannot read RETINA_DESKTOP_ENV file {path}: {e}"
    overlay = {}
    for line in lines:
        key, sep, value = line.strip().partition("=")
        key = key.strip()
        # The file's Docker endpoint is the app's on the host; the GUI uses the socket mounted into it.
        if sep and key and not key.startswith("#") and key not in ("DOCKER_HOST", "DOCKER_CONTEXT"):
            overlay[key] = value
    if not overlay.get("DATA_DIR", "").strip():
        return None, f"{path} has no DATA_DIR line"
    return {**os.environ, **overlay}, None


def _parse(args):
    """Locate the subcommand and the services in compose args.

    Returns (subcommand index or None, service names, --scale targets, end),
    where args[end:] is the container command of a `run` and empty otherwise.
    """
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in _GLOBAL_VALUE_OPTIONS else 1
    if i >= len(args):
        return None, [], [], len(args)
    sub = args[i]
    value_options = _VALUE_OPTIONS.get(sub, frozenset())
    services, scaled = [], []
    j = i + 1
    while j < len(args):
        flag, sep, value = args[j].partition("=")
        j += 1
        if flag.startswith("-"):
            if flag in value_options and not sep:
                value = args[j] if j < len(args) else ""
                j += 1
            if flag == "--scale":
                scaled.append(value.split("=", 1)[0])
            continue
        services.append(args[j - 1])
        if sub == "run":
            break  # the rest is the container's command
    return i, services, scaled, j


def _not_run(argv, reason, kwargs):
    """Log why a call was not run and return it as a failed CompletedProcess."""
    log.error("Did not run %s: %s", " ".join(argv), reason)
    message = f"{reason}\n"
    if any(kwargs.get(key) for key in ("text", "universal_newlines", "encoding", "errors")):
        return subprocess.CompletedProcess(argv, 1, "", message)
    return subprocess.CompletedProcess(argv, 1, b"", message.encode())
