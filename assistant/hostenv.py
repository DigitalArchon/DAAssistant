"""Hand spawned host binaries back the environment they were started with.

Inside the AppImage, a few variables are set for the app alone: SSL_CERT_FILE by
AppRun, GI_TYPELIB_PATH by bundle.py where the host lacks a typelib. Everything this app
spawns - grim, spectacle, gnome-screenshot, xclip, gdbus - is a host program, and should
see the environment it would have had anyway. AppRun stashes the caller's original
values as APPIMAGE_HOST_<NAME>, set_for_self() does the same, and host_env() undoes the
substitution for children.

Outside an AppImage there is nothing to undo, so it returns None, which subprocess
reads as "inherit my environment".

The AppImage runtime sets a few variables of its own, naming the image and its mount:
APPIMAGE, APPDIR, OWD, ARGV0. They describe this app, not the host program being run,
and an AppImage-packaged browser that inherited them would take them for its own, so
children never see them.

open_uri() is the same promise for links: the browser a link opens in is a host program
too, started with the environment it would have had anyway.

And the app's own telemetry rule (no_telemetry.py) is the app's alone. Its environment is
sealed as it starts: every switch that could turn telemetry on taken out, the off switches
set. The programs that do the app's work - grim, spectacle, xclip, gdbus, gsettings - get
that sealed environment (host_env()). What the app merely opens for the user - a link in
their browser, a mail program, a folder - gets the user's own environment as it was before
the seal (user_env()): an OTEL_ setting or a switch they made for their own software stays
theirs.
"""

import os

PREFIX = "APPIMAGE_HOST_"
KEYS = "APPIMAGE_HOST_ENV_KEYS"
RUNTIME = ("APPIMAGE", "APPDIR", "OWD", "ARGV0")

# Variables a setting of the app's own sets for its process - the proxy (proxy.py) -
# wherever it runs, each with the value it had before (None: unset), which children
# get back. Kept apart from the AppImage's stash above, whose very presence is how
# bundle.py and vendored.py tell that they are in the AppImage.
_own = {}


def set_for_self(name, value):
    """Set `name` for this process only: host_env() hands children the value it had
    before. Inside the AppImage only; outside, nothing is set for the app alone."""
    keys = os.environ.get(KEYS, "").split()
    if name not in keys:
        if name in os.environ:
            os.environ[PREFIX + name] = os.environ[name]
        os.environ[KEYS] = " ".join(keys + [name])
    os.environ[name] = value


def set_own(name, value):
    """Set `name` for this process alone, in the AppImage or not: host_env() hands
    children the value it had before."""
    if name not in _own:
        _own[name] = os.environ.get(name)
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


def restore_own(name):
    """`name` as it was before set_own, for this process too."""
    if name in _own:
        before = _own.pop(name)
        if before is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = before


def original(name):
    """What `name` was before the app set it for itself, or is now if it did not."""
    return _own[name] if name in _own else os.environ.get(name)


def host_env(base=None):
    """Environment for a host binary, or None to inherit ours unchanged. `base`: the
    environment to start from (user_env's), rather than this process's own."""
    environ = os.environ if base is None else base
    keys = environ.get(KEYS)
    if base is None and not keys and not _own:
        return None

    env = dict(environ)
    for name, before in _own.items():
        if before is None:
            env.pop(name, None)
        else:
            env[name] = before
    if not keys:
        return env
    for key in (keys or "").split():
        env.pop(key, None)
        # Only the variables AppRun actually overrode were stashed, so a missing
        # stash means the caller had it unset and it should stay unset.
        saved = env.pop(PREFIX + key, None)
        if saved is not None:
            env[key] = saved
    env.pop(KEYS, None)
    for key in RUNTIME:
        env.pop(key, None)
    return env


def user_env():
    """Environment for a program the app opens on the user's behalf (a link's browser, a
    mail program, a folder): the user's own, as it was before no_telemetry.seal(), with
    what the AppImage and the app set for themselves taken off as host_env() takes it."""
    from . import no_telemetry
    return host_env(no_telemetry.user_environment())


def open_uri(uri):
    """Open `uri` with the desktop's handler for it - a link in the browser, mailto: in
    the mail program - started with the user's own environment (user_env). Raises
    GLib.Error when nothing can open it (no mail program for mailto:, say)."""
    from gi.repository import Gio
    env = user_env()
    context = None
    if env != dict(os.environ):
        context = Gio.AppLaunchContext()
        for key in set(os.environ) - set(env):
            context.unsetenv(key)
        for key, value in env.items():
            if os.environ.get(key) != value:
                context.setenv(key, value)
    Gio.AppInfo.launch_default_for_uri(uri, context)
