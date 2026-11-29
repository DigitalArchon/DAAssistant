"""Compositor-native screenshot tools, used when the portal is absent or refuses.

Each helper reports its own availability so `--probe` can explain what is missing rather
than failing at the moment the user presses a hotkey.

Details that matter:
  - slurp geometry is parsed with a signed regex. `(\\d+),(\\d+)` failed on any monitor
    positioned left of or above the origin, which is a normal multi-head layout.
  - spectacle flags are probed from --help instead of hardcoding Plasma 5's `-bno`;
    Plasma 6 (the CachyOS target) changed them. It runs as a new instance, rather
    than handing the capture to one already running.
  - Cinnamon's D-Bus has no region picker: ScreenshotArea takes a fixed rectangle.
    Cinnamon gives the whole screen, cropped in the app's own window.
  - a tool that exits non-zero is a user's cancel only when it said nothing but
    the chatter every run prints - or said that it was cancelled. Anything else is
    a failure, so that the next rung of the chain is tried, rather than a cancel,
    which ends the chain.
  - temp files are cleaned up on every path, including the error paths.
  - they live in a directory of our own rather than loose in /tmp. See _tempfile.
  - what the tool notes of the file is taken out with it: its entry in the recent
    files, which Spectacle adds, and Spectacle's record of where it last saved
    (traces.py).
"""

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

from gi.repository import GLib
from PIL import Image

from .. import hostenv, procs, session
from . import traces
from .base import CaptureError, ScreenshotBackend

SLURP_GEOMETRY = re.compile(r"(-?\d+),(-?\d+)\s+(\d+)x(\d+)")

# Seconds for Cinnamon to write a screenshot after answering: a frame and a PNG.
CINNAMON_WRITE_TIMEOUT = 10.0


def _load(path):
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        raise CaptureError("Screenshot tool produced no image")
    with Image.open(path) as img:
        img.load()
        return img.copy()


def _await_image(path, timeout, interval=0.05):
    """The image at `path`, once a tool that answered before writing it has finished.

    Cinnamon's Screenshot returns as soon as it has started: the grab is taken on the
    next frame and saved from a thread after that, so the file appears, and grows,
    after gdbus has come back. Finished is a size that is not zero and has not changed
    since the last look - and a file that decodes, since cairo writes it piece by piece
    and a pause between two pieces looks just as still.
    """
    deadline = time.monotonic() + timeout
    last = None
    while True:
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        if size and size == last:
            try:
                return _load(path)
            except (OSError, SyntaxError, ValueError, CaptureError):
                pass                        # half written yet: keep waiting
        last = size
        if time.monotonic() >= deadline:
            raise CaptureError(f"no screenshot was written within {timeout:g} s")
        time.sleep(interval)


# What tools print whether or not anything is wrong, and which says nothing of how a
# capture went: GLib's messages below a warning ("Gtk-Message: Failed to load module
# "canberra-gtk-module""), Qt's and KDE Frameworks' logging ("qt.qpa.wayland: ...",
# "kf.kirigami.platform: ..."), and the graphics libraries' ("libEGL warning: ...").
_CHATTER = re.compile(r"(\(\S+:\d+\): )?[\w-]+-(Message|INFO|DEBUG): "
                      r"|(qt|kf|kf5|kf6)\.[\w.-]+: "
                      r"|(libEGL|libGL|MESA|MESA-LOADER)( warning| error)?: ")


def _complaint(result, cancelled=()):
    """What a tool that exited non-zero said was wrong; "" when that was a cancel.

    It is a cancel only when the tool said nothing but chatter (_CHATTER), or said one
    of the things in `cancelled`: slurp says "selection cancelled" when Esc is pressed.
    Chatter taken for a complaint made Esc a failure, and a failure goes on down the
    chain - to a window for cropping the whole screen, after the user had cancelled."""
    lines = [line.strip() for line in (result.stderr or "").splitlines() if line.strip()]
    if any(line.lower() in cancelled for line in lines):
        return ""
    return "\n".join(line for line in lines if not _CHATTER.match(line))


def _tempfile():
    """A path for the tool to write to, in a directory only this user can enter.

    The file is not created. Spectacle and Cinnamon insist on creating it themselves,
    which used to mean reserving a name in /tmp, deleting it, and trusting nobody else
    to take it in between - and the file they then wrote got their umask, so a capture
    of the screen sat world-readable in a shared directory. Inside a 0700 directory
    neither matters. XDG_RUNTIME_DIR when there is one: per-user, and never on disk.
    """
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not (base and os.path.isdir(base) and os.access(base, os.W_OK)):
        base = None
    directory = tempfile.mkdtemp(prefix="da-assistant-", dir=base)
    return os.path.join(directory, "capture.png")


def _discard(path):
    """Remove what _tempfile handed out, whether or not anything was written to it - and
    its entry in the recent files, where the tool put one (traces.forget_recent)."""
    for remove, target in ((os.unlink, path), (os.rmdir, os.path.dirname(path))):
        try:
            remove(target)
        except OSError:
            pass
    traces.forget_recent(path)


# The tools running now, for a capture let go of to end (CliBackend.let_go).
_running = set()
_running_lock = threading.Lock()


def _run(cmd, timeout=120):
    """Run a tool, ended at `timeout` and not waited for after (procs.run); one running
    is ended at once by a capture let go of (CliBackend.let_go)."""
    proc = []

    def started(running):
        proc.append(running)
        with _running_lock:
            _running.add(running)

    try:
        return procs.run(cmd, capture_output=True, text=True, timeout=timeout,
                         stdin=subprocess.DEVNULL, env=hostenv.host_env(),
                         started=started)
    except FileNotFoundError:
        raise CaptureError(f"{cmd[0]} is not installed")
    except subprocess.TimeoutExpired:
        raise CaptureError(f"{cmd[0]} timed out")
    finally:
        with _running_lock:
            _running.difference_update(proc)


def _has_flag(help_text, flag):
    """Is `flag` offered as a whole option, rather than as part of a longer one?

    A plain substring test says every Spectacle understands `-n`, because `--nonotify`
    and `--new-instance` both contain it.
    """
    return re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", help_text) is not None


# What `spectacle --help` said, by the program it was: (path, size, mtime) -> its text.
_spectacle_help_cache = {}


def _spectacle_help():
    """`spectacle --help`'s text, asked once a run: it was asked at every capture, a
    process started - and a Qt application at that - before the picker could open.
    Kept by which file the program is, so that one updated while the app runs is asked
    again; not kept when that cannot be told, or the program did not answer."""
    program = shutil.which("spectacle",
                           path=(hostenv.host_env() or os.environ).get("PATH"))
    try:
        st = os.stat(program) if program else None
    except OSError:
        st = None
    key = (os.path.realpath(program), st.st_size, st.st_mtime_ns) if st else None
    if key in _spectacle_help_cache:
        return _spectacle_help_cache[key]
    try:
        result = procs.run(["spectacle", "--help"], capture_output=True, text=True,
                           timeout=10, stdin=subprocess.DEVNULL, env=hostenv.host_env())
    except (OSError, subprocess.SubprocessError):
        return ""
    help_text = (result.stdout or "") + (result.stderr or "")
    if key is not None and help_text.strip():
        _spectacle_help_cache[key] = help_text
    return help_text


def _spectacle_args(path, region):
    """Build Spectacle arguments that work on both Plasma 5 and Plasma 6.

    Plasma 6 renamed/removed several short flags, so ask the binary what it supports
    rather than assuming. Long options are stable across both.
    """
    help_text = _spectacle_help()

    args = ["spectacle"]
    # --background is what keeps this to the picker alone: no Spectacle window opens,
    # the rectangle is dragged, and the file is written.
    args.append("--background" if _has_flag(help_text, "--background") else "-b")
    # Spectacle runs once per session: started while it is running - its window open,
    # say - it hands what it was asked to the one running and exits at once. That read
    # as the user's cancel, and the directory it was to write into was gone by the
    # time the picture came. A new instance of its own does the work itself.
    if _has_flag(help_text, "--new-instance"):
        args.append("--new-instance")
    if _has_flag(help_text, "--nonotify"):
        args.append("--nonotify")
    elif _has_flag(help_text, "-n"):
        args.append("-n")
    if region:
        args.append("--region" if _has_flag(help_text, "--region") else "-r")
    else:
        args.append("--fullscreen" if _has_flag(help_text, "--fullscreen") else "-f")
    args += (["--output", path] if _has_flag(help_text, "--output") else ["-o", path])
    return args


class CliBackend(ScreenshotBackend):
    """Dispatches to whichever native tool this desktop provides."""

    name = "cli"

    def __init__(self):
        self.desktop = session.desktop()
        self.tool = self._pick_tool()

    def _pick_tool(self):
        have = shutil.which
        # Prefer the tool native to the running desktop; it is the one whose region
        # picker matches what the user expects and that the compositor trusts.
        if self.desktop in ("hyprland", "sway") and have("grim"):
            return "grim"
        if self.desktop == "kde" and have("spectacle"):
            return "spectacle"
        if self.desktop == "gnome" and have("gnome-screenshot"):
            return "gnome-screenshot"
        if self.desktop == "cinnamon" and session.has_cinnamon_screenshot():
            return "cinnamon"
        for name in ("grim", "spectacle", "gnome-screenshot"):
            if have(name):
                return name
        if session.has_cinnamon_screenshot():
            return "cinnamon"
        return None

    def is_available(self):
        return self.tool is not None

    @staticmethod
    def let_go():
        """End the tool running for a capture let go of (CaptureManager.let_go): its
        worker then finds it ended, and what it says is not used."""
        with _running_lock:
            running = list(_running)
        for proc in running:
            try:
                proc.kill()
            except OSError:
                pass

    def supports_region_selection(self):
        """Not Cinnamon: its ScreenshotArea takes a rectangle given to it, and picks none
        (the chain crops Cinnamon's whole screen instead)."""
        if self.tool == "grim":
            return shutil.which("slurp") is not None
        return self.tool in ("spectacle", "gnome-screenshot")

    # ---- region selection -------------------------------------------------

    def select_region(self, on_done, on_error):
        if not self.tool:
            on_error("No screenshot tool installed")
            return
        if not self.supports_region_selection():
            on_error(f"{self.tool} cannot select a region here")
            return

        def worker():
            try:
                image = self._select_blocking()
            except CaptureError as e:
                GLib.idle_add(on_error, str(e))
            except Exception as e:
                GLib.idle_add(on_error, f"{type(e).__name__}: {e}")
            else:
                if image is None:
                    GLib.idle_add(on_error, "Cancelled")
                else:
                    GLib.idle_add(on_done, image)

        threading.Thread(target=worker, daemon=True).start()

    def _select_blocking(self):
        if self.tool == "grim":
            slurp = _run(["slurp"], timeout=300)
            if slurp.returncode != 0:
                complaint = _complaint(slurp, cancelled=("selection cancelled",))
                if complaint:
                    raise CaptureError(f"slurp failed: {complaint}")
                return None                      # user pressed Esc
            match = SLURP_GEOMETRY.search(slurp.stdout.strip())
            if not match:
                raise CaptureError(f"Could not parse slurp output: {slurp.stdout!r}")
            x, y, w, h = (int(g) for g in match.groups())
            path = _tempfile()
            try:
                result = _run(["grim", "-g", f"{x},{y} {w}x{h}", path], timeout=60)
                if result.returncode != 0:
                    raise CaptureError(f"grim failed: {result.stderr.strip()}")
                return _load(path)
            finally:
                _discard(path)

        if self.tool == "spectacle":
            path = _tempfile()
            try:
                with traces.spectacle_settings_kept(path):
                    result = _run(_spectacle_args(path, region=True), timeout=300)
                if not os.path.exists(path) or os.path.getsize(path) == 0:
                    # Nothing written. Esc during the rectangle looks exactly like this,
                    # and some Spectacle versions also exit non-zero for it, so only call
                    # it a failure when the tool actually complained about something.
                    complaint = _complaint(result) if result.returncode != 0 else ""
                    if complaint:
                        raise CaptureError(f"spectacle failed: {complaint}")
                    return None
                return _load(path)
            finally:
                _discard(path)

        if self.tool == "gnome-screenshot":
            path = _tempfile()
            try:
                result = _run(["gnome-screenshot", "-a", "-f", path], timeout=300)
                # Esc leaves no file, or an empty one, depending on the version - and
                # says nothing, which is how it is told from a failure.
                if not os.path.exists(path) or os.path.getsize(path) == 0:
                    complaint = _complaint(result) if result.returncode != 0 else ""
                    if complaint:
                        raise CaptureError(f"gnome-screenshot failed: {complaint}")
                    return None
                return _load(path)
            finally:
                _discard(path)

        raise CaptureError(f"Unsupported tool: {self.tool}")

    # ---- fullscreen -------------------------------------------------------

    def capture_fullscreen(self):
        if not self.tool:
            raise CaptureError("No screenshot tool installed")
        path = _tempfile()
        try:
            if self.tool == "grim":
                result = _run(["grim", path])
            elif self.tool == "spectacle":
                with traces.spectacle_settings_kept(path):
                    result = _run(_spectacle_args(path, region=False))
            elif self.tool == "gnome-screenshot":
                result = _run(["gnome-screenshot", "-f", path])
            elif self.tool == "cinnamon":
                return self._cinnamon_screenshot(path)
            else:
                raise CaptureError(f"Unsupported tool: {self.tool}")
            if result.returncode != 0 and not os.path.exists(path):
                raise CaptureError(f"{self.tool} failed: {result.stderr.strip()}")
            return _load(path)
        finally:
            _discard(path)

    @staticmethod
    def _cinnamon_screenshot(path):
        """The whole screen through Cinnamon's own D-Bus, written to `path`.

        org.Cinnamon.Screenshot takes (include_cursor, flash, filename) - its XML calls
        the first include_frame - and was sent (false, path), which fits no signature,
        so it failed every time. Each argument goes as GVariant text, which is what
        gdbus reads, rather than leaving the quoting of a path to gdbus's guess. The
        method answers before the picture is written, so the file is waited for.
        """
        result = _run(["gdbus", "call", "--session", "--dest", "org.Cinnamon",
                       "--object-path", "/org/Cinnamon", "--method",
                       "org.Cinnamon.Screenshot", "false", "false",
                       GLib.Variant("s", path).print_(False)])
        if result.returncode != 0:
            raise CaptureError(f"Cinnamon's Screenshot failed: {result.stderr.strip()}")
        return _await_image(path, CINNAMON_WRITE_TIMEOUT)
