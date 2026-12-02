"""Clipboard reads that work on both X11 and Wayland.

The logic is the same either way - ask GTK first, then shell out - so it is written once
here.

Why the fallbacks matter more on Wayland than they look: a Wayland client is only offered
the clipboard while it holds keyboard focus. This app is a tray icon driven by a hotkey
and has no focused window at the moment it reads, so Gtk.Clipboard.wait_for_text() has
nothing current to give - not because the clipboard is empty, but because nobody is
allowed to tell us. Everything below exists to get an answer anyway:

  wl-paste  - wl-clipboard's own protocol (wlr/ext-data-control), which is exempt from
              the focus rule. Needs the wl-clipboard package.
  klipper   - Plasma's clipboard manager, over D-Bus. Already running on any KDE desktop,
              so it is the one that needs nothing installed.

The highlighted text - X11's PRIMARY selection, what a middle click pastes, which
Wayland keeps too - is read the same way (get_selection), for the user's own actions
set to work on it (Settings > Actions): nothing has to be copied first.

On Wayland GTK is asked last, not first. It hears of a new clipboard only while the app
has focus, and otherwise answers with what it last heard - so once one of the app's
windows had been focused, the text copied after it closed came back as the text before
(measured on KDE, GNOME 50 and Hyprland, Nov 2026): Translate clipboard text translated
the wrong text. wl-paste and Klipper ask the compositor afresh each time. And GTK is
asked at all only while one of the app's windows has focus, when what it heard is
current, or while what it holds is the app's own, which it lets go of as soon as
another app copies. Asked at any other time, with neither tool to read it, it gave
back the app's own Copy from an hour before as the clipboard - text, picture or file -
with nothing to say it was not; now the read comes back empty, and unreadable_hint
says why.
"""

import shutil
import subprocess
import threading
import time
from contextlib import contextmanager

from . import gtkcompat  # noqa: F401  (pins GI versions)
from . import APP_NAME, hostenv, procs, session
from gi.repository import Gdk, GLib, Gtk

FALLBACKS = [
    # --type text: left to choose, wl-paste hands back whatever is on offer, and for a
    # copied image that is the PNG itself.
    (["wl-paste", "-n", "--type", "text"], "wl-paste"),
    (["xclip", "-selection", "clipboard", "-o"], "xclip"),
    (["xsel", "--clipboard", "--output"], "xsel"),
]

SELECTION_FALLBACKS = [
    (["wl-paste", "-n", "--primary", "--type", "text"], "wl-paste"),
    (["xclip", "-selection", "primary", "-o"], "xclip"),
    (["xsel", "--primary", "--output"], "xsel"),
]

KLIPPER = ["gdbus", "call", "--session", "--dest", "org.kde.klipper",
           "--object-path", "/klipper", "--method",
           "org.kde.klipper.klipper.getClipboardContents"]

# The most a read takes in, of text and of a picture: twice the text of the longest
# context any model takes, and more than a PNG of a whole 4K screen can come to.
TEXT_LIMIT = 8 * 1024 * 1024
IMAGE_LIMIT = 64 * 1024 * 1024


# How long one read - of the clipboard, the highlighted text or a picture, every reader
# asked in turn - may take in all, and how long the clipboard's owner is given to answer
# GTK. GTK's own wait_for_text and the rest waited 30 seconds for an owner that did not
# answer, each, one after the other - an app stuck, its clipboard still its own - and a
# Translate, a Look up or a paste waited with them. A read that is over says what it
# found by then, which is nothing.
READ_SECONDS = 5.0
GTK_SECONDS = 2.0
_deadline = None            # time.monotonic() by which the read under way is over


@contextmanager
def _reading():
    """One read, READ_SECONDS at most for all of it - nested reads share it."""
    global _deadline
    outer = _deadline is not None
    if not outer:
        _deadline = time.monotonic() + READ_SECONDS
    try:
        yield
    finally:
        if not outer:
            _deadline = None


def _left(most):
    """How long the next step of the read under way may take: `most`, or less, what is
    left of its READ_SECONDS; 0 once that is over."""
    if _deadline is None:
        return most
    return max(0.0, min(most, _deadline - time.monotonic()))


def _request(board, method, *args, take=None):
    """GTK's answer to board.`method`(*args, callback) - request_text, request_image,
    request_contents - with the main loop kept turning, as GTK's wait_for_* turns it (the
    owner may be this very app), until it comes: GTK_SECONDS at most, and no more than
    the read has left. None when it has not come by then; GTK's answer, if it comes
    later, is let go of. `take(answer)`, if given, is what is kept of it, read while the
    callback runs: a Gtk.SelectionData is GTK's to free once it returns."""
    wait = _left(GTK_SECONDS)
    if wait <= 0:
        return None
    box = []

    def answered(_board, value, *_rest):
        box.append(take(value) if take is not None else value)

    getattr(board, method)(*args, answered)
    deadline = time.monotonic() + wait
    context = GLib.MainContext.default()
    while not box and time.monotonic() < deadline:
        if not context.iteration(False):
            time.sleep(0.005)
    return box[0] if box else None


def _named_targets(data):
    """The target names in a TARGETS answer, read only where the owner gave one.

    Nothing copied - no owner at all - is answered with no data, and both GTK's
    request_targets and SelectionData.get_targets then hand PyGObject a NULL array of
    length -1, which PyGObject 3.58 (the AppImage's) dereferences: the app died, SIGSEGV
    in _gi, at Look up word, Translate or Query clipboard text, or a paste into a chat,
    with nothing on the clipboard and one of its windows focused (seen live on Omarchy;
    the same under X11). PyGObject 3.48 gave an empty list."""
    try:
        if data is None or data.get_length() <= 0:
            return set()
        found, atoms = data.get_targets()
    except Exception:  # noqa: BLE001 - an answer that cannot be read offers nothing
        return set()
    names = set()
    for atom in (atoms or ()) if found else ():
        name = atom.name() if hasattr(atom, "name") else atom
        names.add(str(name))
    return names


def _targets(board):
    """The names of what `board` offers (its targets: "UTF8_STRING", "image/png",
    "text/uri-list"), asked for as TARGETS (request_contents), as _request asks; an
    empty set for no answer. Not request_targets: see _named_targets."""
    names = _request(board, "request_contents", Gdk.Atom.intern("TARGETS", False),
                     take=_named_targets)
    return names if isinstance(names, set) else set()


def _offers_image(board):
    return any(name.startswith("image/") for name in _targets(board))


def _offers_uris(board):
    return "text/uri-list" in _targets(board)


def offers(board):
    """(whether `board` offers text, whether it offers a picture) - for a paste to
    decide what to take, without waiting on an owner that does not answer (GTK_SECONDS
    at most). (False, False) for no answer."""
    with _reading():
        names = _targets(board)
    text = bool(names & _TEXT_TARGETS) or any(name.startswith("text/plain")
                                                for name in names)
    return text, any(name.startswith("image/") for name in names)


_TEXT_TARGETS = {"UTF8_STRING", "STRING", "TEXT", "COMPOUND_TEXT", "text/plain",
                 "text/plain;charset=utf-8"}


class _TooLarge(Exception):
    """A reader had more to give than its limit, the number of bytes in args[0]."""


# What the last read found too large to take in, for unreadable_hint: ("the clipboard"
# or "the highlighted text", the limit), or None.
_too_large = None


def _run(argv, timeout=3, binary=False):
    """Run a reader and return its CompletedProcess, or None; _TooLarge, the reader
    stopped, once it has given more than a read takes in - IMAGE_LIMIT bytes of a
    `binary` read, a picture's, and TEXT_LIMIT of any other.

    The main loop is kept turning while it runs: the clipboard may be the app's own - an
    answer's Copy button - and on Wayland the reader then has to be served it by this
    very process, which, waiting with its loop stopped, would serve nothing until the
    time limit ran out.

    Its output is taken a piece at a time, up to the limit. Taken whole, as it once was,
    100 MB on the clipboard took the app from 85 MB to 372 MB, and 300 MB had it killed
    under a 900 MB limit. What it says on stderr is not wanted, and not kept."""
    limit = IMAGE_LIMIT if binary else TEXT_LIMIT
    timeout = _left(timeout)
    if timeout <= 0:
        return None                     # the read's time is up: not asked
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=hostenv.host_env())
    except (OSError, ValueError):
        return None
    out, ended = bytearray(), {}

    def collect():
        try:
            while len(out) <= limit:
                chunk = proc.stdout.read1(1 << 16)
                if not chunk:
                    return
                out.extend(chunk)
        except (OSError, ValueError):
            ended["failed"] = True

    def too_slow():
        ended["late"] = True
        proc.kill()

    reader = threading.Thread(target=collect, daemon=True)
    timer = threading.Timer(timeout, too_slow)
    timer.daemon = True
    reader.start()
    timer.start()
    context = GLib.MainContext.default()
    serve = threading.current_thread() is threading.main_thread()
    # Killed at its time, a reader is given procs.END_SECONDS more to go, and then let
    # go of: one that cannot be ended was waited for, and with it whatever asked.
    end_by = time.monotonic() + timeout + procs.END_SECONDS
    while reader.is_alive() and time.monotonic() < end_by:
        if not (serve and context.iteration(False)):
            reader.join(0.01)
    timer.cancel()
    if reader.is_alive():
        procs.end(proc, close=False)    # its output is the reading thread's to close
        return None
    if len(out) > limit:
        proc.kill()
    proc.stdout.close()
    try:
        proc.wait(procs.END_SECONDS)
    except subprocess.TimeoutExpired:
        procs.end(proc)
    if len(out) > limit:
        raise _TooLarge(limit)
    if ended:
        return None
    out = bytes(out)
    if not binary:
        try:
            # Not text: neither of the readers' own failures, and it used to escape
            # from here and take the "clipboard holds an image" notice with it.
            out = out.decode("utf-8")
        except ValueError:
            return None
    return subprocess.CompletedProcess(argv, proc.returncode, out, b"" if binary else "")


def _bounded(text):
    """`text`, which GTK has read in whole, unless it is more than a read takes in -
    in bytes, as the other readers count: 8 million characters of Japanese are 24 MB.
    Encoded only where the characters alone cannot tell."""
    if text and len(text) * 4 > TEXT_LIMIT and (
            len(text) > TEXT_LIMIT
            or len(text.encode("utf-8", "surrogatepass")) > TEXT_LIMIT):
        raise _TooLarge(TEXT_LIMIT)
    return text


def _klipper_text():
    """Plasma's clipboard manager, which answers regardless of who has focus.

    Klipper is part of plasmashell, so on KDE this path needs nothing installed - which
    is what makes it the one that rescues a stock Plasma Wayland session.
    """
    if not shutil.which("gdbus"):
        return None
    result = _run(KLIPPER)
    if result is None or result.returncode != 0 or not result.stdout.strip():
        return None
    # gdbus prints a GVariant tuple: ('the text',). GLib parses its own format, and
    # doing it that way keeps escapes and quotes in the text intact.
    try:
        value = GLib.Variant.parse(None, result.stdout.strip(), None, None).unpack()
    except GLib.Error:
        return None
    text = value[0] if isinstance(value, tuple) and value else value
    return text if isinstance(text, str) and text.strip() else None


def _wayland():
    return session.session_type() == "wayland"


def _focused():
    """Whether one of the app's windows has the keyboard now: on Wayland, a time when
    what GTK says of the clipboard is current (see the module docstring)."""
    return any(window.is_active() for window in Gtk.Window.list_toplevels())


def _ours(selection):
    """Whether what `selection` holds is this app's own - an answer's Copy, text
    highlighted in one of its windows - which GTK answers for itself, focused or not.
    It is told the moment another app copies, focused or not, and lets go of it then
    (seen on GNOME 50, KDE and Hyprland, Nov 2026), so it is current too."""
    return Gdk.selection_owner_get(selection) is not None


def _current(selection):
    """On Wayland, whether what GTK says of `selection` is current."""
    return _focused() or _ours(selection)


def _gtk_text(board):
    text = _bounded(_request(board, "request_text"))
    return text if isinstance(text, str) and text.strip() else None


def _limited(what, read, nothing):
    """`read()`, or `nothing` once it found more than it takes in - which is kept, for
    unreadable_hint to say, until the next read."""
    global _too_large
    _too_large = None
    try:
        return read()
    except _TooLarge as e:
        _too_large = (what, e.args[0])
        return nothing


# The picture get_text read, and decoded, to find that the clipboard holds one - kept
# for the get_image that follows it at once, as (image, time.monotonic()), or None. See
# get_image.
_fresh = None
FRESH_FOR = 2.0             # seconds
_reading_text = False       # get_text is running: what get_image reads is kept


def _forget(kept):
    """An idle callback: let go of the picture `kept`, if it is still the one kept - by
    now get_image has had it, or will not ask."""
    global _fresh
    if _fresh is kept:
        _fresh = None
    return False


def get_text():
    """Return (text, kind) where kind is text/image/file/empty - "empty" too for a
    clipboard holding more than a read takes in, as unreadable_hint then says."""
    global _fresh, _reading_text
    _fresh = None
    _reading_text = True
    try:
        with _reading():
            return _limited("the clipboard", _get_text, (None, "empty"))
    finally:
        _reading_text = False


def _get_text():
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    wayland = _wayland()

    if not wayland:
        text = _gtk_text(clipboard)         # X11: GTK is always current
        if text:
            return text, "text"

    for argv, _name in FALLBACKS:
        if not shutil.which(argv[0]):
            continue
        result = _run(argv)
        if result is None:
            continue
        if result.returncode == 0 and result.stdout and result.stdout.strip():
            return result.stdout, "text"

    # A picture before Klipper: asked about a copied image, Klipper answers with a line
    # describing it, which read as the text to translate.
    if (not wayland and _offers_image(clipboard)) or get_image() is not None:
        return None, "image"
    if _too_large is not None:              # a picture, larger than is taken in
        raise _TooLarge(_too_large[1])

    text = _klipper_text()
    if text:
        return text, "text"

    # On Wayland GTK last, and only while it is current: with no window of ours focused
    # it is whatever was copied when one last was - unless that is still ours - and the
    # read is "empty" instead.
    current = not wayland or _current(Gdk.SELECTION_CLIPBOARD)
    if wayland and current:
        text = _gtk_text(clipboard)
        if text:
            return text, "text"
        if _offers_image(clipboard):
            return None, "image"

    if current and _offers_uris(clipboard):
        return None, "file"
    return None, "empty"


def get_selection():
    """The highlighted text, or None: GTK's primary selection, then the command-line
    tools, which on Wayland can read it without focus as they read the clipboard - and
    on Wayland the tools first, and GTK only while one of the app's windows has focus,
    its selection being stale at any other time. None too for more than a read takes
    in, as unreadable_hint then says."""
    with _reading():
        return _limited("the highlighted text", _get_selection, None)


def _get_selection():
    primary = Gtk.Clipboard.get(Gdk.SELECTION_PRIMARY)
    wayland = _wayland()
    if not wayland:
        text = _gtk_text(primary)
        if text:
            return text
    for argv, _name in SELECTION_FALLBACKS:
        if not shutil.which(argv[0]):
            continue
        result = _run(argv)
        if result is not None and result.returncode == 0 and result.stdout \
                and result.stdout.strip():
            return result.stdout
    return _gtk_text(primary) if wayland and _current(Gdk.SELECTION_PRIMARY) else None


def read_too_much(selection=False):
    """Whether the last read of the clipboard, or of the highlighted text, came back
    empty because there was more than it takes in (see _run) - not because there was
    nothing."""
    what = "the highlighted text" if selection else "the clipboard"
    return _too_large is not None and _too_large[0] == what


def unreadable_hint(selection=False):
    """Why 'empty' may mean 'unreadable', and what the user can do about it.

    Only worth saying on Wayland without wl-paste or Klipper: everywhere else an empty
    clipboard really is empty. Klipper answers for the clipboard and not for the
    highlighted text, so for the `selection` only wl-paste counts: on KDE without
    wl-clipboard, a read of the highlighted text found "nothing highlighted" with text
    highlighted, and never said why (seen on the CachyOS test VM). Or, in any session,
    the read just made found more than it takes in (see _run).
    """
    what = "the highlighted text" if selection else "the clipboard"
    if _too_large is not None and _too_large[0] == what:
        size = f"more than {_too_large[1] // (1024 * 1024)} MB"
        return (f"{'The highlighted text is' if selection else 'It holds'} {size}, more "
                f"than {APP_NAME} reads at once.")
    if session.session_type() != "wayland":
        return ""
    if shutil.which("wl-paste") or (not selection and _klipper_answers()):
        return ""
    return (f"On Wayland an app can only read {what} while it has focus, which a "
            "tray app never does. Install wl-clipboard (wl-paste) to read it anyway.")


def _klipper_answers():
    try:
        return _klipper_text() is not None
    except _TooLarge:
        return True


def get_image():
    """PIL image from the clipboard, or None. On Wayland wl-paste first, and GTK only
    while one of the app's windows has focus, as for text. None too for a picture of
    more than IMAGE_LIMIT bytes, as unreadable_hint then says.

    Read once where get_text has just read it. On Wayland get_text can tell a picture
    from no text only by reading it - wl-paste's PNG, up to 64 MB, and its decoding -
    and the picture operations then asked for it again at once, and it was all done
    twice. So what get_text read is kept, for the call that comes straight after it:
    let go of at the main loop's next idle moment, and good for FRESH_FOR seconds at
    most, so that a picture copied since is never taken for it."""
    global _fresh
    kept, _fresh = _fresh, None
    if kept is not None and time.monotonic() - kept[1] < FRESH_FOR:
        return kept[0]
    with _reading():
        image = _limited("the clipboard", _get_image, None)
    if _reading_text and image is not None:
        _fresh = (image, time.monotonic())
        GLib.idle_add(_forget, _fresh)
    return image


def _get_image():
    from PIL import Image

    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    wayland = _wayland()

    def from_gtk():
        pixbuf = _request(clipboard, "request_image")
        if pixbuf is None or not hasattr(pixbuf, "get_pixels"):
            return None
        width, height = pixbuf.get_width(), pixbuf.get_height()
        mode = "RGBA" if pixbuf.get_has_alpha() else "RGB"
        return Image.frombytes(mode, (width, height), pixbuf.get_pixels(),
                               "raw", mode, pixbuf.get_rowstride())

    if not wayland:
        image = from_gtk()
        if image is not None:
            return image

    # Same focus rule as the text above, and the same way out of it.
    if shutil.which("wl-paste"):
        result = _run(["wl-paste", "--type", "image/png"], binary=True)
        if result is not None and result.returncode == 0 and result.stdout:
            import io
            try:
                with Image.open(io.BytesIO(result.stdout)) as img:
                    img.load()
                    return img.copy()
            except Exception:
                pass
    return from_gtk() if wayland and _current(Gdk.SELECTION_CLIPBOARD) else None


def set_text(text):
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    clipboard.set_text(text, -1)
    clipboard.store()
