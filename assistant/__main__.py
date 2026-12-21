"""Command-line entry point.

  run-assistant                      start the tray app
  run-assistant --action=ocr_only    tell the running app to do something
                                     (this is what the hotkey bindings invoke)
  run-assistant --probe              print what this machine supports and exit
  run-assistant --import-encyclopedia DIR
                                     import the encyclopedia DVD's data folder
"""

import argparse
import sys

from . import APP_NAME, __version__, gtkcompat  # noqa: F401  (pins GI versions)
from .coredumps import no_core_dumps
from .hotkeys import action_names


def build_parser():
    parser = argparse.ArgumentParser(
        prog="run-assistant", description=f"{APP_NAME} {__version__}")
    parser.add_argument("--action", choices=action_names() + ["settings", "diagnostics"],
                        help="perform an action in the running instance, then exit")
    parser.add_argument("--probe", action="store_true",
                        help="report display server, capture and hotkey support")
    parser.add_argument("--import-encyclopedia", metavar="DIR",
                        help="import the encyclopedia DVD's data "
                             "folder (the one holding ARTICLE_DATA.zip), then exit")
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def tray_host(shown, wayland, xembed=None):
    """What --probe says shows the tray icon, `shown` being whether a
    StatusNotifierWatcher is on the session bus, and `xembed` whether an XEmbed system
    tray is on the X display (None: not known). Without a watcher, an icon cannot show
    on Wayland; on X11 it goes to the older XEmbed tray instead, as Tray.unseen knows,
    and "will not show" was said there of icons that showed. But only where there is
    such a tray: GNOME on Xorg without the AppIndicator extension has neither, nor
    has a bare window manager, and an icon that showed nowhere was said to go to it."""
    if shown:
        return "yes"
    if wayland or xembed is False:
        return ("none - the icon will not show"
                + ("" if wayland else ": there is no XEmbed system tray either")
                + "; on GNOME, turn on the AppIndicator extension")
    return ("no StatusNotifierWatcher - on X11 the icon goes to the XEmbed system tray "
            + ("instead" if xembed else "instead, if there is one"))


def probe():
    from . import session
    from .capture import CaptureManager

    session.patient = True          # no windows to keep answering: every probe whole

    print(session.summary())
    manager = CaptureManager()
    chain = manager.describe_chain()
    print(f"Capture chain  : {' -> '.join(chain) if chain else 'NONE - see README'}")
    from gi.repository import Gdk
    display = Gdk.Display.get_default()
    if display is None:
        # Over ssh, or from a text console: what needs the desktop is not there to ask.
        print("Display        : none - run --probe in your desktop session to check the "
              "tray, the chat view and the theme")
    else:
        from . import icon
        resolved = icon.name()
        print(f"Tray backend   : {gtkcompat.load_indicator()[1]}")
        print(f"Tray icon      : {resolved}"
              f"{'' if resolved == icon.NAME else ' (bundled icons not found)'}")
        from .ui import tray
        shown = tray.watcher_present()
        if shown is not None:
            wayland = session.session_type() == "wayland"
            # Asked only where it decides what is said: X11 with no watcher.
            xembed = None if shown or wayland else tray.xembed_tray_present()
            print(f"Tray host      : {tray_host(shown, wayland, xembed)}")
        # WebKit is tried for real, and without a display GTK aborts the process.
        print(f"WebKit view    : {gtkcompat.webkit_status()}")
    from . import bundle
    if bundle.status():
        print(f"Fallbacks      : {bundle.status()}")
    advice = gtkcompat.webkit_advice() if display is not None else None
    if advice:
        print(advice)
    from . import notices
    print(f"Notifications  : {notices.BUS_NAME if notices.available() else 'stdout only'}")
    if display is not None:
        from . import theming
        for line in theming.summary():
            print(line)

    from .config import Config
    from .hotkeys import bindings, choose
    config = Config()
    print(f"Config file    : {config.config_file}")
    from . import netguard, providers
    for provider in providers.in_use(config):
        # Without a user and password in the address: this output is asked for in bug
        # reports.
        print(f"{provider.name:<15}: {provider.problem() or 'ready'}"
              + (f" ({netguard.shown(provider.chat_url)})"
                 if provider.id != providers.NANOGPT else ""))
    print(f"Keyring        : {config.keychain_error or config.keychain.describe()}")
    from .privacy import summary_lines
    for line in summary_lines(config):
        print(line.replace(" : ", "  : ", 1))
    mechanism, why = choose(config)
    print(f"Shortcuts      : {mechanism} ({why}); setting {config.hotkey_mode}")
    print(f"  chosen       : {len(bindings(config))} - set them in Settings > Shortcuts")
    from . import errors, ipc
    print(f"Error log      : {errors.log_path()}")
    print(f"Telemetry      : {session.telemetry()}")
    print(f"Running already: {'yes' if ipc.is_running() else 'no'}")


def import_encyclopedia(folder):
    """Import from the command line, and remember the folder for the app."""
    import os
    from .config import Config
    from .reference.axion import AxionError
    from .reference.encyclopedia import Encyclopedia, EncyclopediaError

    config = Config()
    encyclopedia = Encyclopedia(config)
    last = [None]

    def progress(fraction, message):
        # A line per percent: the import reports every few hundred articles.
        percent = f"{fraction:5.0%}"
        if percent != last[0]:
            print(f"{percent}  {message}", flush=True)
            last[0] = percent

    folder = os.path.abspath(os.path.expanduser(folder))
    try:
        meta = encyclopedia.import_from(folder, progress)
    except (AxionError, EncyclopediaError, OSError) as e:
        print(f"Import failed: {e}", file=sys.stderr)
        return 1
    config.encyclopedia_dir = folder
    config.save()
    print(f"Imported {meta['EB']} + {meta['EBI']} + {meta['EBK']} articles into "
          f"{encyclopedia.path}")
    return 0


def main(argv=None):
    # First of all: every way in - the tray app, --action, --probe, the import - is the
    # app, and the tray app may start from --action. See coredumps.py.
    no_core_dumps()
    args = build_parser().parse_args(argv)

    if args.probe:
        probe()
        return 0

    if args.import_encyclopedia:
        return import_encyclopedia(args.import_encyclopedia)

    from . import ipc

    if args.action:
        ok, message = ipc.send_action(args.action)
        if ok:
            return 0
        if not ipc.is_running():
            # Nothing to hand it to. A key bound in the desktop's own settings runs this,
            # and used to do nothing at all - silently, to a terminal nobody had open -
            # when the app was not running. It starts here instead, and does it.
            return run_app(args.action)
        print(f"Could not reach a running {APP_NAME}: {message}", file=sys.stderr)
        return 1

    if ipc.is_running():
        print(f"{APP_NAME} is already running (check the system tray).", file=sys.stderr)
        return 1
    return run_app()


# How long a second instance tries to hand its action to the first, in all.
HAND_OVER_SECONDS = 5.0


def run_app(action=None, attempts=20, wait=0.25, seconds=HAND_OVER_SECONDS):
    """Start the tray app in this process, and then do `action`, if any. Started twice
    at once - a key pressed twice before either was up - the second hands its action
    to the first, which by then answers: tried `attempts` times, `seconds` in all at
    most. Each try waited 5 seconds for an answer, and 20 of them made a key pressed
    twice a process left for a minute and a half."""
    import time
    from . import ipc
    from .app import Assistant
    app = Assistant(initial_action=action)
    if not app.is_primary:
        if action:
            deadline = time.monotonic() + seconds
            for _ in range(attempts):
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                ok, _message = ipc.send_action(action,
                                               timeout_ms=max(100, int(min(left, 1) * 1000)))
                if ok:
                    return 0
                time.sleep(min(wait, max(0.0, deadline - time.monotonic())))
        print(f"{APP_NAME} is already running.", file=sys.stderr)
        return 1
    try:
        app.run()
    except KeyboardInterrupt:
        app.quit()
    # Ends the process when workers that are not daemons are left (Assistant.leave).
    leave = getattr(app, "leave", None)
    return leave(0) if callable(leave) else 0


if __name__ == "__main__":
    sys.exit(main())
