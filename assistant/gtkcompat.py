"""Pin every GI namespace version in one place.

Importing Gdk without pinning it loads 4.0 (both typelibs are installed on Mint 22.3),
which then makes every later `require_version('Gdk','3.0')` fail. Any module that touches
GTK imports this first.

This module also resolves the tray indicator namespace. Hardcoding
`gi.require_version('AppIndicator3','0.1')` would stop the app starting at all on Mint
22.3, which ships only AyatanaAppIndicator3-0.1.typelib. And, being first, it names the
program before GTK starts (PROGRAM).
"""

import os

import gi
from gi.repository import GLib

from . import hostenv

# The program's name, which GTK gives the app's windows - WM_CLASS on X11, the app id on
# Wayland - and by which the desktop ties them to a launcher: da-assistant.desktop, its
# StartupWMClass the same. GTK takes argv[0]'s when it initialises, so this is set
# before the first GTK import. argv[0]'s was "run-assistant", which no
# entry is called, and the windows had a generic icon and, on Wayland, a dock entry of
# their own. Not APP_ID: that is the D-Bus name and the portal's app id, and the entry
# named after it is the hidden one the portal needs (keybindings.app_entry).
PROGRAM = "da-assistant"
GLib.set_prgname(PROGRAM)

# No OpenGL in this process. Once a GL driver starts here it keeps its threads for as long
# as the process lives: with Mesa's software renderer (no GPU, or a VM) that was 17
# threads on an 8-CPU machine, all still there long after the last window had closed.
# Two things started it:
# - WebKit's DMA-BUF renderer, as soon as the first WebKit object was made (even a bare
#   Settings()), on X11 and Wayland alike. Without it WebKit paints pages on the CPU in its
#   web process, which ends with its window: what it already does with NVIDIA's driver.
# - GTK's Wayland backend, which made a GL context to draw the page into the window the
#   first time it was shown. GDK_GL=disable has GTK draw it with cairo, as on X11.
# A chat transcript needs no more. Set here, before GTK, WebKit or any thread starts, for
# this process and its web processes only: the programs the app starts get the values
# they had (hostenv.host_env). A value of the user's own wins, so
# WEBKIT_DISABLE_DMABUF_RENDERER=0 GDK_GL= brings GPU compositing back.
GL_SWITCHES = {"WEBKIT_DISABLE_DMABUF_RENDERER": "1", "GDK_GL": "disable"}
for _name, _value in GL_SWITCHES.items():
    if _name not in os.environ:
        hostenv.set_own(_name, _value)

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")


def _load_webkit():
    """Import the first supported WebKit namespace. Its first use may still fail."""
    for version in ("4.1", "4.0"):
        try:
            gi.require_version("WebKit2", version)
        except ValueError:
            continue
        try:
            from gi.repository import WebKit2
            return WebKit2
        except ImportError:
            return None
    return None


def webkit_is_usable(module):
    """True only if WebKit2 can actually be used, not merely imported.

    The two can come apart on a host whose WebKit is broken or half-installed. There
    are two ways that goes wrong, and only one of them looks like a failure:

      - the typelib is missing, or importing it raises ImportError. Easy to see.
      - the typelib loads but its shared library does not, because something it needs
        on the host cannot be resolved. gi prints "Failed to load shared library ...
        referenced by the typelib" as a *warning* and hands back a module whose every
        class is an unclassed 'void' type. The import succeeds. The first attempt to
        use any of it then raises TypeError: could not get a reference to type class -
        by which point we are in the middle of building a window, so the user gets no
        chat window at all and no reason for it. A KDE/Arch host did this when an
        AppImage carried a GTK stack of its own and shadowed a library WebKit needed.

    So the check is a real instantiation. WebKitSettings is a plain GObject: no web
    process, just the type lookup that is the thing in doubt.
    """
    try:
        module.Settings()
    except Exception:
        return False
    return True


_WEBKIT = None
_USABLE_WEBKIT = None

_HAS_NOTIFY = False
try:
    gi.require_version("Notify", "0.7")
    _HAS_NOTIFY = True
except ValueError:
    _HAS_NOTIFY = False


def has_webkit():
    """Load and try WebKit once, when a view or diagnostic first needs it.

    Even the namespace import can bring in graphics libraries. Leave both steps
    out of the idle tray and the short-lived --action and --version processes.
    """
    global _WEBKIT, _USABLE_WEBKIT
    if _USABLE_WEBKIT is None:
        _WEBKIT = _load_webkit()
        _USABLE_WEBKIT = _WEBKIT is not None and webkit_is_usable(_WEBKIT)
    return _USABLE_WEBKIT


def webkit_failure_detail():
    """Why the host's WebKit will not load, in the dynamic loader's own words.

    gi reports this as a warning on stderr and then carries on, so by the time anything
    notices, the message is long gone. Asking the loader directly gets it back, and it
    is the message that matters: it names the library and the missing symbol.
    """
    import ctypes

    first = ""
    for soname in ("libwebkit2gtk-4.1.so.0", "libwebkit2gtk-4.0.so.37"):
        try:
            ctypes.CDLL(soname)
            return ""                      # it loads; the trouble is elsewhere
        except OSError as e:
            first = first or str(e)
    return first


def webkit_advice():
    """What to install for the rendered chat view, when WebKit will not load; else "".
    The AppImage uses the host's WebKitGTK too, so the answer is the same either way."""
    if has_webkit():
        return ""
    return ("  -> for the rendered view install WebKitGTK: sudo apt install "
            "gir1.2-webkit2-4.1 (Ubuntu, Mint, Debian), sudo dnf install webkit2gtk4.1 "
            "(Fedora), sudo pacman -S webkit2gtk-4.1 (Arch, CachyOS)")


def webkit_status():
    """One line for --probe and the diagnostics window."""
    from . import webkitguard

    if not has_webkit():
        kind = "typelib missing" if _WEBKIT is None else "library unusable"
        detail = webkit_failure_detail()
        return f"no ({kind}; plain text)" + (f" - {detail}" if detail else "")
    blocked, reason = webkitguard.blocked()
    return f"no ({reason})" if blocked else "yes"


def has_notify():
    return _HAS_NOTIFY


def load_indicator():
    """Return (module, kind) for the best available tray backend.

    Order: Ayatana (Mint, Debian, most of Arch) -> legacy AppIndicator3 (older distros)
    -> XApp.StatusIcon (Cinnamon/MATE/XFCE native, works on Wayland) -> Gtk.StatusIcon.
    """
    for namespace, version in (("AyatanaAppIndicator3", "0.1"), ("AppIndicator3", "0.1")):
        try:
            gi.require_version(namespace, version)
            module = __import__("gi.repository", fromlist=[namespace])
            return getattr(module, namespace), "appindicator"
        except (ValueError, ImportError, AttributeError):
            continue
    try:
        gi.require_version("XApp", "1.0")
        from gi.repository import XApp
        return XApp, "xapp"
    except (ValueError, ImportError):
        pass
    return None, "gtk"
