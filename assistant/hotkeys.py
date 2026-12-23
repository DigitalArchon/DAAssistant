"""Global shortcuts: the keys the user chose in Settings > Shortcuts, by whatever means
this session allows.

config.hotkeys maps an action to a key combination (shortcuts.py), and an action not in
it has no shortcut. New installs start with none; an install from before shortcuts
could be chosen keeps the keys it had (migrate). Who listens for them depends on the
session, and is decided here (choose):

  x11      An X11 session - Cinnamon, MATE, XFCE, KDE or GNOME on Xorg. The app grabs
           the keys itself, and knows at once if another program holds one.
  portal   org.freedesktop.portal.GlobalShortcuts, on Wayland where a backend binds the
           keys itself: KDE Plasma 6, and GNOME from 48. The keys are suggestions; the
           desktop owns them, may ask the user to confirm them, and can change them in
           its own settings. What it actually bound is read back and shown.
  desktop  Wayland without a usable portal: the shortcuts are written into the
           desktop's own keybindings (keybindings.py) - GNOME's and Cinnamon's custom
           shortcuts, Hyprland's and Sway's config. Hyprland's portal is passed over
           on purpose: it binds nothing until the user writes `global` binds by hand.
  manual   Anything else: Settings > Shortcuts lists the commands to bind by hand.

What the app wrote into a desktop is recorded (config.hotkeys_installed), so that when
another mechanism takes over - an X11 session after a Wayland one, shortcuts switched
off - it is taken back out rather than left to fire as well.

The X11 grabber grabs every combination of the lock modifiers too: X11 reports NumLock
and CapsLock in the event state, so a single grab would leave every key dead with
NumLock on.
"""

import re
import threading

from . import gtkcompat  # noqa: F401  (pins GI versions)
from gi.repository import GLib

from . import APP_ID, coredumps, keybindings, shortcuts
from .config import RETIRED_ACTIONS

# (action, menu label, suggested key). The suggestions are what "Use suggested keys"
# fills in; none is bound until the user says so.
ACTIONS = [
    ("ask_anything", "Ask anything", "<Control><Shift>9"),
    ("translate_text", "Translate clipboard text", "<Control><Shift>1"),
    ("ocr_translate", "Translate image selection", "<Control><Shift>2"),
    ("query_text", "Query clipboard text", "<Control><Shift>3"),
    ("query_image", "Query image selection", "<Control><Shift>4"),
    ("ocr_only", "OCR only", "<Control><Shift>5"),
    ("look_up_word", "Look up word", "<Control><Shift>6"),
    ("search_encyclopedia", "Search Encyclopedia", "<Control><Shift>7"),
    ("ask_encyclopedia", "Ask Encyclopedia", "<Control><Shift>8"),
    ("ask_notes", "Ask Your Notes", "<Control><Shift>0"),
]

# The user's own actions (Settings > Actions, config.custom_actions): a prompt applied
# to the clipboard, the highlighted text or a screen region. Six fixed slots, so that
# every place an action is known by name - X11 grabs, the portal's shortcut ids, the
# desktop's keybindings, --action - knows these too, and an action keeps its slot,
# and its key, when another is taken out. A slot is offered only once it is defined.
CUSTOM_SLOTS = 6
CUSTOM_ACTIONS = tuple(f"custom_{n}" for n in range(1, CUSTOM_SLOTS + 1))
ACTIONS += [(name, f"Your action {n}", None) for n, name in enumerate(CUSTOM_ACTIONS, 1)]

# Only for those with the encyclopedia DVD: see config.encyclopedia_enabled.
ENCYCLOPEDIA_ACTIONS = ("search_encyclopedia", "ask_encyclopedia")
# Only for those with DA Notesnook Unofficial: see config.notesnook_enabled.
NOTES_ACTIONS = ("ask_notes",)

# What versions before Settings > Shortcuts bound, which an existing install keeps.
LEGACY_KEYS = {name: key for name, _, key in ACTIONS
               if key and name not in ("ask_anything", *NOTES_ACTIONS)}

LABELS = {name: label for name, label, _ in ACTIONS}

# config.hotkey_mode: which mechanism, when "auto" is not what is wanted.
MECHANISMS = ("auto", "x11", "portal", "desktop", "off")


def action_names():
    return [name for name, _, _ in ACTIONS]


def custom_defined(config):
    """{slot's action name: the action} for each of the user's own actions that has a
    name and a prompt."""
    found = {}
    for action in getattr(config, "custom_actions", None) or []:
        if not isinstance(action, dict):
            continue
        slot = action.get("slot")
        if isinstance(slot, int) and 1 <= slot <= CUSTOM_SLOTS \
                and str(action.get("name") or "").strip() \
                and str(action.get("prompt") or "").strip():
            found[f"custom_{slot}"] = action
    return found


def labels(config):
    """LABELS, with each of the user's own actions under its own name."""
    out = dict(LABELS)
    for name, action in custom_defined(config).items():
        out[name] = str(action["name"]).strip()
    return out


def switched_off(config):
    """{action's name: what has to be on for it} for the actions that are not offered
    now: the encyclopedia's, and Ask Your Notes, are for those who have what they need."""
    off = {}
    if not getattr(config, "encyclopedia_enabled", False):
        off.update(dict.fromkeys(ENCYCLOPEDIA_ACTIONS, "the encyclopedia"))
    if not getattr(config, "notesnook_enabled", False):
        off.update(dict.fromkeys(NOTES_ACTIONS, "Notesnook"))
    return off


def enabled_actions(config):
    """ACTIONS less those switched off (switched_off), so that their keys are not taken
    from other programs by someone without the DVD, say - and less the slots for the
    user's own actions that hold none, the rest under their own names."""
    off = switched_off(config)
    named, defined = labels(config), custom_defined(config)
    return [(name, named[name], key) for name, _label, key in ACTIONS
            if name not in off
            and (name not in CUSTOM_ACTIONS or name in defined)]


def bindings(config):
    """{action: canonical key} for the shortcuts to bind now: chosen, valid, and for an
    action that is switched on. A key given to two actions goes to the first."""
    chosen = getattr(config, "hotkeys", None) or {}
    out, taken = {}, set()
    for name, _, _ in enabled_actions(config):
        key = shortcuts.canonical(chosen.get(name))
        if key and key not in taken:
            out[name] = key
            taken.add(key)
    return out


def choose(config):
    """(mechanism, why) for this session: see the module docstring."""
    from . import session
    wanted = (getattr(config, "hotkey_mode", None) or "auto").lower()
    if wanted not in MECHANISMS:
        wanted = "auto"                 # "static", from before: the app writes them now
    if wanted == "off":
        return "off", "switched off in Settings > Advanced"
    desktop = session.desktop()
    x11 = session.session_type() == "x11" and X11Hotkeys.available()
    portal = PortalHotkeys.available()
    if wanted == "x11":
        return ("x11", "X11 key grabs") if x11 else ("off", "not an X11 session")
    if wanted == "portal":
        return (("portal", "org.freedesktop.portal.GlobalShortcuts") if portal
                else ("off", "the GlobalShortcuts portal is not available"))
    if wanted == "auto":
        if x11:
            return "x11", "X11 key grabs"
        if portal and desktop != "hyprland":
            return "portal", "org.freedesktop.portal.GlobalShortcuts"
    found = keybindings.writer(desktop)
    if found is not None:
        return "desktop", found.describe()
    return "manual", f"no automatic setup for this desktop ({desktop})"


def migrate(config):
    """Give a config from before Settings > Shortcuts the keys it had working.

    Config.load leaves config.hotkeys None for such a file. "off" had none; "static"
    had the old script's bindings in the desktop, which the app now takes over; "auto"
    and "portal" had keys only where the app could listen itself - X11, or a portal
    that binds them. Anything else had none working, and is not given keys now that
    would suddenly be written into the desktop. True if the config was migrated.
    """
    if getattr(config, "hotkeys", None) is not None:
        return False
    from . import session
    old = (getattr(config, "hotkey_mode", None) or "auto").lower()
    keys = {}
    if old == "static":
        keys = dict(LEGACY_KEYS)
        config.hotkeys_installed = {"mechanism": "legacy"}
    elif old != "off":
        x11 = session.session_type() == "x11" and X11Hotkeys.available()
        portal = PortalHotkeys.available() and session.desktop() != "hyprland"
        if x11 or portal:
            keys = dict(LEGACY_KEYS)
    config.hotkeys = keys
    config.hotkey_mode = "auto"
    try:
        config.save()
    except OSError as e:
        print(f"[hotkeys] migrated settings not saved: {e}")
    return True


# A key in GTK's syntax as GNOME's portal writes it into a sentence: its modifiers, if
# any, and its name. Key names are ASCII, so a key ends where a word of the sentence
# begins, whether a space comes between them or not. A + is part of the name - GDK's
# U+0561 - which also keeps KDE's own "Ctrl+F5" from being read as F5.
_DESCRIBED_KEY = re.compile(r"((?:<[A-Za-z0-9_]+>)*)([A-Za-z0-9_+]+)")


def described_keys(text):
    """The keys a portal's description of a shortcut names in GTK's syntax, as written.

    GNOME names the keys it holds in a sentence of the session's language - "Press %s",
    "Drücken Sie %s", "%s を押す", or for two keys "Press %s or %s", "Pulse %s o %s"
    (xdg-desktop-portal-gnome 50) - so a key is found wherever the sentence has it, by
    its form rather than by the words around it. A word with no modifier before it is
    taken for a key only when it is a function key, the one kind the app binds alone:
    any word could be the name of a key, and Spanish's "o", for "or", is the O key's."""
    found = []
    for match in _DESCRIBED_KEY.finditer(text or ""):
        mods, key = match.groups()
        if mods or shortcuts.canonical(key):
            found.append(match.group(0))
    return found


def readable_trigger(text):
    """A portal's description of a key, for people: the keys GNOME names in it, as the
    rest of the app writes keys - "Drücken Sie <Shift><Control>1" reads "Ctrl+Shift+1",
    and two keys "Ctrl+( or Ctrl+Shift+9". Only the English "Press " was taken off once,
    and in any other language the menu showed GNOME's whole sentence, GTK's syntax and
    all. A description with no such key in it, KDE's "Ctrl+(", is left as it is."""
    keys = described_keys(text)
    if not keys:
        return (text or "").strip()
    return " or ".join(_key_label(key) for key in keys)


def _key_label(accel):
    """`accel`, in any of GTK's spellings, as the app writes keys; as it is when it has
    a modifier the app has no name for, "<Hyper>x"."""
    try:
        return shortcuts.label(shortcuts.canonical(accel) or accel)
    except (KeyError, ValueError):
        return accel


def shift_lost(accel, description):
    """Whether GNOME holds `accel`, a key with Shift that makes a symbol of its own, as
    that symbol without Shift: what 3.4.0 sent every desktop's portal (Ctrl+! for
    Ctrl+Shift+1), which KDE matches and GNOME never does. GNOME keeps a shortcut it was
    once given, and is not asked again, so it stays until changed in its own Settings.
    `description` is GNOME's own account of the keys it holds (described_keys).

    Only that very key, the symbol with the other modifiers in any order, is one: once
    any key without Shift in it counted, so a key the user had chosen in GNOME's own
    settings - perhaps through Change in system settings… - was reported as one that no
    key press matches, kept out of the tray menu, and blamed on 3.4.0 at every start.
    It is compared as a key combination with each key the description names, wherever
    the sentence has it: compared as text with the English "Press " taken off, it was
    never found in German or Japanese, and the menu showed a key no press matches as
    working. Where GNOME holds two keys, both must be that one: the other still works."""
    mods, key = shortcuts.parts(accel)
    symbol = shortcuts.shifted(key) if "shift" in mods else None
    if symbol is None:
        return False
    lost = shortcuts.canonical("".join(f"<{mod}>" for mod in mods - {"shift"}) + symbol)
    held = [shortcuts.canonical(found) for found in described_keys(description)]
    return lost is not None and bool(held) and all(found == lost for found in held)


class X11Hotkeys:
    """python-xlib grabs on the root window. X11 sessions only."""

    def __init__(self, dispatch, wanted):
        self.dispatch = dispatch
        self.wanted = dict(wanted)          # {action: canonical key}
        self.display = None
        self.root = None
        self.running = False
        self.bindings = {}                  # (keycode, modifier mask) -> action
        self.failed = {}                    # action -> why it is not bound
        self._source_id = None

    @staticmethod
    def available():
        try:
            from Xlib import display  # noqa: F401
        except ImportError:
            return False
        return True

    @staticmethod
    def _mask(mods):
        from Xlib import X
        bits = {"control": X.ControlMask, "shift": X.ShiftMask, "alt": X.Mod1Mask,
                "super": X.Mod4Mask}
        mask = 0
        for mod in mods:
            mask |= bits[mod]
        return mask

    @staticmethod
    def keysym(name):
        """The X keysym of a key's name - "F5", "Cyrillic_ef", "XF86Calculator",
        "U0561" - or 0.

        GDK's key values are X keysyms, and shortcuts.key_value reads the names the
        config holds, with GDK's help. python-xlib's XK.string_to_keysym knows only
        its Latin-1 and miscellany tables, and gave 0 for Cyrillic and Greek letters,
        dead keys, the euro sign and every XF86 key: each such shortcut was reported as
        "no such key on this keyboard" and never bound.
        """
        return shortcuts.key_value(name)

    def start(self):
        from Xlib import X, display, error

        self.display = display.Display()
        self.root = self.display.screen().root
        locks = [0, X.LockMask, X.Mod2Mask, X.Mod5Mask,
                 X.LockMask | X.Mod2Mask, X.LockMask | X.Mod5Mask,
                 X.Mod2Mask | X.Mod5Mask, X.LockMask | X.Mod2Mask | X.Mod5Mask]

        for action, accel in self.wanted.items():
            mods, key = shortcuts.parts(accel)
            keysym = self.keysym(key)
            keycode = self.display.keysym_to_keycode(keysym) if keysym else 0
            if not keycode:
                self.failed[action] = "no such key on this keyboard"
                continue
            mask = self._mask(mods)
            # BadAccess: another client holds the grab. Caught per key, so one taken
            # key is reported rather than silently dead, and the rest still bind.
            caught = error.CatchError(error.BadAccess)
            for lock in locks:
                self.root.grab_key(keycode, mask | lock, True, X.GrabModeAsync,
                                   X.GrabModeAsync, onerror=caught)
            self.display.sync()
            if caught.get_error():
                for lock in locks:
                    self.root.ungrab_key(keycode, mask | lock)
                self.display.sync()
                self.failed[action] = "taken by another program"
                continue
            self.bindings[(keycode, mask)] = action

        self.running = True
        # Wake on the X connection fd rather than polling.
        self._source_id = GLib.io_add_watch(
            self.display.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN, self._on_readable)
        return list(self.bindings.values())

    def _on_readable(self, _fd, _condition):
        from Xlib import X
        if not self.running:
            return False
        significant = X.ControlMask | X.ShiftMask | X.Mod1Mask | X.Mod4Mask
        try:
            while self.display.pending_events():
                event = self.display.next_event()
                if event.type != X.KeyPress:
                    continue
                action = self.bindings.get((event.detail, event.state & significant))
                if action:
                    GLib.idle_add(self.dispatch, action)
        except Exception as e:
            print(f"[hotkeys] X11 event error: {e}")
        return True

    def stop(self):
        self.running = False
        if self._source_id is not None:
            GLib.source_remove(self._source_id)
            self._source_id = None
        if self.display is not None:
            try:
                from Xlib import X
                for keycode, _mask in self.bindings:
                    self.root.ungrab_key(keycode, X.AnyModifier)
                self.display.sync()
                self.display.close()
            except Exception:
                pass
            self.display = None


class PortalHotkeys:
    """org.freedesktop.portal.GlobalShortcuts.

    The keys sent are preferred triggers only: the desktop decides, may ask the user,
    and keeps whatever the user later changes in its own settings. So what it reports
    back - in BindShortcuts' response, and ShortcutsChanged after - is what the menu and
    Settings show, in `triggers`.

    The portal must know which app this is. It names an unsandboxed app from its
    systemd scope, which only a launch from a .desktop file gives it; started any other
    way - autostart on some desktops, a terminal - it has none, and KDE refuses the
    session outright: "An app id is required" (Plasma 6.7, xdg-desktop-portal 1.22). So
    the app registers its id (org.freedesktop.host.portal.Registry), which the portal
    accepts only for an id with a .desktop file installed: keybindings.app_entry writes
    a hidden one. Registering has to come before the connection's first portal request,
    so the session gets a connection of its own rather than the one GTK and the
    screenshot portal share.
    """

    # Restarting reuses the process id, and the portal will not export a second session
    # at a path it is still holding the first one on.
    _sessions = 0
    _stopped = False
    _cancellable = None
    # How long after the portal - or one of its desktop's backends - has gone or come
    # back the session is asked for again: a restart is a burst of owner changes, and
    # the portal starts a backend as it is first asked. See _watch_portal.
    AGAIN_AFTER_MS = 1500
    _again_source = None

    def __init__(self, dispatch, wanted, on_change=None, labels=None):
        self.dispatch = dispatch
        self.wanted = dict(wanted)
        self.on_change = on_change or (lambda: None)
        # What the desktop's own shortcut settings call each: the user's own actions
        # under their own names.
        self.labels = labels or LABELS
        self.triggers = {}                  # action -> the desktop's description
        self.failed = {}
        # action -> the key the desktop kept for it, which is not the one asked for
        # (GNOME, which keeps a key it was once given): see _take.
        self.kept = {}
        # Whether the desktop has answered: BindShortcuts' response, or CreateSession's
        # refusal. Both come after start() has returned.
        self.answered = False
        self.bus = None
        self.session_handle = None
        self._subs = []
        self._watching = []                 # see _watch_portal

    @staticmethod
    def available():
        from . import session
        return session.portal_has("GlobalShortcuts")

    @staticmethod
    def version():
        from . import session
        return session.portal_version("GlobalShortcuts") or 1

    def _token(self):
        import os
        PortalHotkeys._sessions += 1
        return f"daassistant{os.getpid()}_{PortalHotkeys._sessions}"

    def _request_path(self, token):
        unique = self.bus.get_unique_name()[1:].replace(".", "_")
        return f"/org/freedesktop/portal/desktop/request/{unique}/{token}"

    def _on_response(self, token, then):
        """Subscribe to the Response of the request made with `token`, once."""
        from gi.repository import Gio

        def handler(_c, _s, _p, _i, _sig, params):
            self.bus.signal_unsubscribe(sub)
            self._subs.remove(sub)
            code, results = params.unpack()
            then(code, results)

        sub = self.bus.signal_subscribe(
            "org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request",
            "Response", self._request_path(token), None, Gio.DBusSignalFlags.NONE,
            handler)
        self._subs.append(sub)

    def _connect(self, then):
        """A session bus connection of this session's own, registered as APP_ID: then(bus)
        once it is, or then(None) when there is none. Nothing here waits on the main
        loop: the connection is made, and the portal asked, each with its answer read
        when it comes - CreateSession was asked with D-Bus's own 25 s limit, and
        Register with 5 s, every time the shortcuts were set up."""
        from gi.repository import Gio
        cancellable = self._cancellable = Gio.Cancellable()
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)

        def connected(_source, result):
            try:
                bus = Gio.DBusConnection.new_for_address_finish(result)
            except GLib.Error as e:
                if not cancellable.is_cancelled():
                    print(f"[hotkeys] no connection for the portal: {e.message}")
                    then(None)
                return
            if cancellable.is_cancelled():
                bus.close(None, None, None)         # stopped meanwhile
                return
            self._register(bus, then)

        Gio.DBusConnection.new_for_address(
            address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, cancellable,
            connected)

    def _register(self, bus, then):
        from gi.repository import Gio
        try:
            keybindings.app_entry()
        except OSError as e:
            print(f"[hotkeys] no .desktop entry for the portal: {e}")
        # Dumpable while the portal answers: it refuses a process that is not
        # (coredumps.py), and knows this connection from then on.
        answered = coredumps.asking_the_portal()
        cancellable = getattr(self, "_cancellable", None)

        def registered(connection, result):
            answered()
            try:
                connection.call_finish(result)
            except GLib.Error as e:
                # Known already by its scope, or a portal from before the call (1.19):
                # CreateSession says whether that is enough.
                print(f"[hotkeys] portal registration as {APP_ID}: {e.message}")
            if cancellable is not None and cancellable.is_cancelled():
                connection.close(None, None, None)
                return
            then(connection)

        try:
            bus.call("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                     "org.freedesktop.host.portal.Registry", "Register",
                     GLib.Variant("(sa{sv})", (APP_ID, {})), None,
                     Gio.DBusCallFlags.NONE, REGISTER_TIMEOUT_MS, None, registered)
        except Exception:
            answered()
            raise

    def start(self):
        """Ask the portal for a session, and bind the shortcuts in it: all of it answered
        after start() has returned (answered)."""
        self._stopped = False
        self._connect(self._create)
        return True

    def _refused(self, why):
        self.failed = {action: why for action in self.wanted}
        self.answered = True
        self.on_change()

    def _create(self, bus):
        from gi.repository import Gio

        if self._stopped:
            return
        if bus is None:
            self._refused("no connection to the portal")
            return
        self.bus = bus
        self._watch_portal()
        token = self._token()

        def created(code, results):
            if code != 0:
                print(f"[hotkeys] GlobalShortcuts session refused (code {code})")
                self.failed = {action: "refused by the desktop" for action in self.wanted}
                self.answered = True
                self.on_change()
                return
            self.session_handle = results.get("session_handle")
            self._bind()

        self._on_response(token, created)
        for signal, handler in (("Activated", self._on_activated),
                                ("ShortcutsChanged", self._on_changed)):
            self._subs.append(self.bus.signal_subscribe(
                "org.freedesktop.portal.Desktop",
                "org.freedesktop.portal.GlobalShortcuts", signal, None, None,
                Gio.DBusSignalFlags.NONE, handler))

        options = {"handle_token": GLib.Variant("s", token),
                   "session_handle_token": GLib.Variant("s", token)}

        def refused(error):
            if not self._stopped:
                self._refused(f"refused by the desktop ({error.message})")

        self._ask("/org/freedesktop/portal/desktop",
                  "org.freedesktop.portal.GlobalShortcuts", "CreateSession",
                  GLib.Variant("(a{sv})", (options,)), GLib.VariantType("(o)"),
                  failed=refused)

    def _watch_portal(self):
        """Ask for the session again when the portal no longer holds it.

        The shortcuts live in the portal's session, and the session in the portal - the
        GlobalShortcuts backend (xdg-desktop-portal-gnome, -kde) and the portal in front
        of it. Either restarted - updated, crashed, `systemctl --user restart` - took the
        session with it, and the shortcuts stopped working for the rest of the run, the
        menu and Settings still showing them bound (seen live: Ubuntu 26.04, after
        xdg-desktop-portal-gnome had been restarted). So the portal's name, or one of
        its desktop backends' names, gone or taken over by another process, or the
        session said to be closed, has the session asked for again (_again):
        registered anew - a portal that is a new one knows nothing of this connection -
        created and bound, each answer read when it comes, as at the start. Nothing is
        waited for on the main loop. A desktop that already holds the shortcuts binds
        them again without asking."""
        from gi.repository import Gio
        if self._watching or self.bus is None:
            return

        def owner_changed(_c, _s, _p, _i, _sig, params):
            try:
                name, old, _new = params.unpack()
            except ValueError:
                return
            # Gone, or replaced: what held the session is no longer there. One that only
            # starts - the portal starting a backend as the session is first asked for,
            # at login - took nothing with it, and the session it is helping to make (a
            # dialog the user may be answering) is not asked for over again.
            if old and (name == "org.freedesktop.portal.Desktop"
                        or name.startswith("org.freedesktop.impl.portal.desktop.")):
                self._again(f"{name} has gone")

        def closed(_c, _s, path, _i, _sig, _params):
            if self.session_handle and path == self.session_handle:
                self._again("the session was closed")

        dbus = ("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
                "/org/freedesktop/DBus")
        self._watching = [
            self.bus.signal_subscribe(*dbus, "org.freedesktop.portal.Desktop",
                                      Gio.DBusSignalFlags.NONE, owner_changed),
            self.bus.signal_subscribe(*dbus, "org.freedesktop.impl.portal",
                                      Gio.DBusSignalFlags.MATCH_ARG0_NAMESPACE,
                                      owner_changed),
            self.bus.signal_subscribe("org.freedesktop.portal.Desktop",
                                      "org.freedesktop.portal.Session", "Closed", None,
                                      None, Gio.DBusSignalFlags.NONE, closed)]

    def _again(self, why):
        """The session asked for again AGAIN_AFTER_MS from now, once for a burst."""
        if self._stopped or self.bus is None or self._again_source is not None:
            return
        print(f"[hotkeys] {why}: the shortcuts' session is asked for again")
        self._again_source = GLib.timeout_add(self.AGAIN_AFTER_MS, self._recreate)

    def _recreate(self):
        """A timeout callback: let go of the session the portal no longer holds, and ask
        for a new one (_register, _create), its answers read as they come."""
        self._again_source = None
        if self._stopped or self.bus is None:
            return False
        for sub in self._subs:
            self.bus.signal_unsubscribe(sub)
        self._subs.clear()
        if self.session_handle:
            # Told, not asked: a portal that has started again knows nothing of it.
            self._tell(self.session_handle, "org.freedesktop.portal.Session", "Close",
                       None)
            self.session_handle = None
        self.answered = False
        self._register(self.bus, self._create)
        return False

    def _ask(self, path, interface, method, parameters, reply_type=None, failed=None):
        """One request of the portal's, not waited for: dumpable until it is answered
        (coredumps.asking_the_portal), and what went wrong, if anything, said - and
        handed to failed(error), when given."""
        from gi.repository import Gio
        answered = coredumps.asking_the_portal()

        def finished(bus, result):
            answered()
            try:
                bus.call_finish(result)
            except GLib.Error as e:
                # Closed with it unanswered - stop() closes the connection - is no news.
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CLOSED):
                    print(f"[hotkeys] the portal's {method}: {e.message}")
                    if failed is not None:
                        failed(e)

        try:
            self.bus.call("org.freedesktop.portal.Desktop", path, interface, method,
                          parameters, reply_type, Gio.DBusCallFlags.NONE,
                          REQUEST_TIMEOUT_MS, None, finished)
        except Exception:
            answered()
            raise

    def _tell(self, path, interface, method, parameters):
        """A message to the portal with no answer to wait for: sent with none asked for
        (no callback: GDBus marks it NO_REPLY_EXPECTED), and never with the process made
        dumpable for it. Nothing would ever say it was answered: Session.Close, sent so as
        the app quit, left the process dumpable until it exited (coredumps.py). The portal
        knows this connection by then, from its earlier answers; were it to refuse the
        Close, the session would end all the same as the connection closes."""
        from gi.repository import Gio
        self.bus.call("org.freedesktop.portal.Desktop", path, interface, method,
                      parameters, None, Gio.DBusCallFlags.NONE, -1, None, None)

    def _bind(self):
        from . import session
        desktop = session.desktop()
        listed = [(name, {"description": GLib.Variant("s", self.labels.get(name, label)),
                          "preferred_trigger": GLib.Variant(
                              "s", shortcuts.portal_trigger(self.wanted[name],
                                                            desktop=desktop))})
                  for name, label, _ in ACTIONS if name in self.wanted]
        token = self._token()

        def bound(code, results):
            if code != 0:
                self.failed = {action: "not confirmed in the desktop's dialog"
                               for action in self.wanted}
            self.answered = True
            self._take(results.get("shortcuts") or [])

        self._on_response(token, bound)
        self._ask("/org/freedesktop/portal/desktop",
                  "org.freedesktop.portal.GlobalShortcuts", "BindShortcuts",
                  GLib.Variant("(oa(sa{sv})sa{sv})", (
                      self.session_handle, listed, "",
                      {"handle_token": GLib.Variant("s", token)})),
                  GLib.VariantType("(o)"))

    def _take(self, listed):
        """Note what the desktop says each shortcut is bound to.

        And, on GNOME, whether that is the key asked for. GNOME keeps the key it was
        first given and is not asked again (see shift_lost), so a key changed in
        Settings > Shortcuts does not reach it: the old one goes on working, and is the
        one shown, but nothing said the change had not taken. GNOME names its keys in
        GTK's syntax, which can be compared with the one asked for; KDE's own names
        cannot, and there a key other than the one asked for is the user's choice in
        KDE's dialog anyway."""
        from . import session
        gnome = session.desktop() == "gnome"
        for name, props in listed:
            if name in self.wanted:
                said = (props or {}).get("trigger_description")
                trigger = readable_trigger(said)
                self.triggers[name] = trigger
                self.kept.pop(name, None)
                if not trigger:
                    self.failed[name] = "not assigned by the desktop"
                elif gnome and shift_lost(self.wanted[name], said):
                    self.failed[name] = (f"GNOME holds it as {trigger}, which no key press "
                                         f"matches; change it in GNOME's Settings > Apps > "
                                         f"DA Assistant")
                else:
                    self.failed.pop(name, None)
                    held = [shortcuts.canonical(key) for key in described_keys(said)]
                    if gnome and held and self.wanted[name] not in held:
                        self.kept[name] = trigger
        self.on_change()

    def _on_changed(self, _c, _s, _p, _i, _sig, params):
        try:
            session_handle, listed = params.unpack()
        except ValueError:
            return
        if session_handle == self.session_handle:
            self._take(listed)

    def _on_activated(self, _c, _s, _p, _i, _sig, params):
        try:
            session_handle, shortcut_id, _ts, _opts = params.unpack()
        except ValueError:
            return
        # Only this session's, and only one still wanted: an earlier session the
        # desktop has not let go of yet must not fire a shortcut since taken off.
        if session_handle == self.session_handle and shortcut_id in self.wanted:
            GLib.idle_add(self.dispatch, shortcut_id)

    def can_configure(self):
        return self.session_handle is not None and self.version() >= 2

    def configure(self):
        """Open the desktop's own dialog for these shortcuts (portal version 2+)."""
        self._ask("/org/freedesktop/portal/desktop",
                  "org.freedesktop.portal.GlobalShortcuts", "ConfigureShortcuts",
                  GLib.Variant("(osa{sv})", (self.session_handle, "", {})))

    def stop(self):
        self._stopped = True
        if self._again_source is not None:
            GLib.source_remove(self._again_source)
            self._again_source = None
        cancellable = getattr(self, "_cancellable", None)
        if cancellable is not None:
            cancellable.cancel()            # a connection or a Register under way
        if self.bus is not None:
            for sub in self._subs + getattr(self, "_watching", []):
                self.bus.signal_unsubscribe(sub)
            self._subs.clear()
            self._watching = []
            if self.session_handle:
                # Otherwise the compositor keeps the shortcuts bound to a session
                # nobody is listening to. A Close has no answer to read: told, not
                # asked, so it never leaves the process dumpable (_tell).
                self._tell(self.session_handle, "org.freedesktop.portal.Session", "Close",
                           None)
                self.session_handle = None
            # Ours alone: the portal ends whatever is left on it when it goes. The Close
            # is given a moment to be written, on the way out, and no more: a bus that
            # does not take it held the quit for as long as it did not.
            _flush(self.bus)
            self.bus.close(None, None, None)
            self.bus = None


# How long what is queued on a connection that closes is given to go out.
FLUSH_SECONDS = 1.0
# How long the portal is given to answer Register, and any request of the session's
# (its own Response signal, which comes after the user has answered the desktop's
# dialog, is not limited: nothing waits for it).
REGISTER_TIMEOUT_MS = 5000
REQUEST_TIMEOUT_MS = 30000


def _flush(bus, seconds=FLUSH_SECONDS):
    """bus.flush_sync, waited for `seconds` at most: on a thread of its own, which is
    left to it after that (a daemon, gone with the process)."""
    import threading

    def flush():
        try:
            bus.flush_sync(None)
        except Exception as e:  # noqa: BLE001 - the connection goes all the same
            print(f"[hotkeys] the portal's connection not flushed: {e!r}")

    worker = threading.Thread(target=flush, daemon=True, name="da-assistant-flush")
    worker.start()
    worker.join(seconds)


def _log(what):
    """The exception being handled, into the error log as an unhandled one would go."""
    import traceback
    from datetime import datetime

    from . import errors
    errors.record(f"\n----- {datetime.now().isoformat(timespec='seconds')}\n{what}\n"
                  f"{traceback.format_exc()}")


class HotkeyManager:
    """Binds config.hotkeys by the mechanism choose() picks, and says how it went."""

    # How often the session is looked at again, and how many times, when the portal had
    # not answered as the shortcuts were set up - two minutes in all: see _recheck.
    RECHECK_SECONDS = 10
    RECHECKS = 12

    def __init__(self, config, dispatch, on_change=None, run=keybindings.run_host):
        self.config = config
        self.dispatch = dispatch
        self.on_change = on_change or (lambda: None)
        self.run = run
        self.impl = None
        self.mode = "off"
        self.detail = ""
        self.wanted = {}
        self.problems = {}                  # action -> why it is not bound as asked
        self.error = None                   # the desktop could not be written
        self._settled = False               # see _start
        self._on_answer = []                # see when_answered
        self._recheck_source = None
        self._rechecks = 0
        self._retired_asked = False         # see _forget_retired
        # capture(action, accel) -> bool, while Settings > Shortcuts waits for a key:
        # see captured().
        self.capture = None

    def captured(self, action):
        """Was `action` a press of one of our keys that a capture has taken? The app's
        dispatch asks, and does not run an action that was.

        While Settings > Shortcuts waits for a key, pressing one that is already a
        shortcut never reaches it: on X11 the app's own grab takes the key, on Wayland
        the desktop does, and the action runs instead. So the press is handed to the
        capture, as the key bound to that action. Where the desktop runs `--action=NAME`
        for each key (desktop, manual), that command is how a press arrives, through the
        app's dispatch like the tray menu's items; the button stops waiting soon after
        Settings loses focus to the panel, so the menu is not taken for a key. Elsewhere
        presses come through _activated, and dispatch is left to run what it is given.
        """
        return self.mode in ("desktop", "manual") and self._hand_over(action)

    def _activated(self, action):
        """An X11 grab's or the portal's report of a press: run its action, unless a
        capture takes the key. An idle callback."""
        if not self._hand_over(action):
            self.dispatch(action)
        return False

    def _hand_over(self, action):
        capture = self.capture
        if capture is None or action not in self.wanted:
            return False
        return bool(capture(action, self.wanted[action]))

    def start(self):
        """Bind the shortcuts chosen, by the mechanism choose() picks. Never raises.

        It runs inside Assistant.__init__, so anything escaping it stopped the app from
        starting at all - and at every start after, while the cause was still there: a
        compositor config it could not read, say. What went wrong is kept in `error`,
        which Settings > Shortcuts shows, and written to the error log."""
        try:
            self._start()
        except Exception as e:
            self._failed(e)
        if self._desktop_job is None:
            self._changed()
        if not self._retired_asked:
            # Once the portal has bound what it binds: GNOME rewrites the app's
            # shortcuts as it does, which a cleaner beside it could undo.
            self.when_answered(self._forget_retired)

    def _forget_retired(self):
        """Take out what the desktop still keeps for an action the app no longer has
        (config.RETIRED_ACTIONS: Translate selected text, until 4.7.0): the portal's
        shortcut for it, which KDE keeps, key and all, and GNOME keeps while the app
        binds no other (keybindings.forget_portal_shortcuts). Once a run, on a thread
        of its own; nothing to wait for. The desktop's own keybindings (the desktop
        mechanism) need nothing of this: what the app wrote there is rewritten whole."""
        from . import offloop, session
        self._retired_asked = True
        desktop = session.desktop()
        if desktop not in ("gnome", "kde"):
            return

        def work():
            return keybindings.forget_portal_shortcuts(desktop, tuple(RETIRED_ACTIONS),
                                                       APP_ID, self.run)

        def done(gone):
            for name in gone:
                print(f"[hotkeys] took the desktop's shortcut for "
                      f"{RETIRED_ACTIONS[name]} out: that action is gone")

        def failed(error):
            print(f"[hotkeys] the desktop's shortcuts for actions that are gone were "
                  f"left there: {error}")

        offloop.run(work, done, failed, seconds=self.DESKTOP_SECONDS,
                    name="da-assistant-retired-shortcuts")

    def _failed(self, e):
        self.error = str(e) or type(e).__name__
        print(f"[hotkeys] shortcuts not set up: {self.error}")
        _log("The shortcuts could not be set up:")

    def _changed(self):
        try:
            self.on_change()
        except Exception:
            _log("Showing the shortcuts' keys failed:")

    def _start(self):
        from . import session

        # start() runs again whenever the shortcuts change, so nothing may be left
        # over from last time.
        self.impl, self.problems, self.error = None, {}, None
        self._on_answer = []
        self._cancel_recheck()
        self._let_desktop_go()
        self.mode, self.detail = choose(self.config)
        self.wanted = bindings(self.config) if self.mode != "off" else {}
        asked = (getattr(self.config, "hotkey_mode", None) or "auto").lower()
        if self.mode != "x11" and asked != "off" and bindings(self.config) \
                and not session.portal_answered():
            self._recheck_later()
        desktop = session.desktop()
        target = f"desktop:{desktop}" if self.mode == "desktop" else None
        # Cinnamon names from before 4.0 left in its list at an earlier start, for its
        # rebuild then, which can go now: see keybindings.GSettingsKeybindings.apply.
        installed = dict(getattr(self.config, "hotkeys_installed", None) or {})
        self._settled = bool(installed.get("unfinished"))
        previous = installed.get("mechanism")
        if desktop == "kde" or (previous and previous != target) or self.mode == "desktop":
            self._write_desktop(target, desktop, installed)

        if self.mode == "x11" and self.wanted:
            try:
                self.impl = X11Hotkeys(self._activated, self.wanted)
                self.impl.start()
                self.problems = dict(self.impl.failed)
            except Exception as e:
                self.impl = None
                self.mode, self.detail = "off", f"X11 grab failed: {e}"
        elif self.mode == "portal" and self.wanted:
            try:
                self.impl = PortalHotkeys(self._activated, self.wanted,
                                          self._portal_changed, labels(self.config))
                self.impl.start()
            except Exception as e:
                self.impl = None
                self.mode, self.detail = "off", f"portal failed: {e}"

    # How long the desktop's own keybindings are given to be read and written - by
    # programs (gsettings, hyprctl) each ended at keybindings.HOST_SECONDS - before the
    # shortcuts are said not to be set up, and what that work brings later let go of.
    DESKTOP_SECONDS = 60
    _desktop_job = None
    _desktop_lock = threading.Lock()    # one writer of the desktop's keybindings at once

    def _write_desktop(self, target, desktop, installed):
        """Take out what an earlier mechanism wrote into the desktop, and write the
        shortcuts into it (target), on a thread of its own: each step is a program -
        gsettings once per schema and per custom shortcut, hyprctl twice - which ran on
        the main loop at every start, 15 s each at most. How it went is taken in on the
        main loop (_desktop_done), and said then (on_change, when_answered)."""
        from . import offloop
        wanted, named, settled = dict(self.wanted), labels(self.config), self._settled
        launcher = keybindings.launcher()

        def work():
            with HotkeyManager._desktop_lock:
                return self._desktop_work(target, desktop, installed, settled, wanted,
                                          named, launcher)

        def failed(error):
            self._desktop_job = None
            if isinstance(error, offloop.Late):
                self.error = (f"the desktop's keybindings did not answer in "
                              f"{self.DESKTOP_SECONDS} seconds")
                print(f"[hotkeys] shortcuts not set up: {self.error}")
            else:
                try:
                    raise error
                except Exception as e:  # noqa: BLE001 - logged, as start()'s own are
                    self._failed(e)
            self._answered_now()

        self._desktop_job = offloop.run(work, self._desktop_done, failed,
                                        seconds=self.DESKTOP_SECONDS,
                                        name="da-assistant-keybindings")

    def _let_desktop_go(self):
        """What a desktop job still under way brings is not taken in: the shortcuts are
        being set up again, or stopped."""
        if self._desktop_job is not None:
            self._desktop_job.cancel()
            self._desktop_job = None

    def _desktop_work(self, target, desktop, installed, settled, wanted, named, launcher):
        """_write_desktop's work, on its thread: (the records to keep, in turn, the keys
        that clash, what went wrong). Reads nothing of the config and saves nothing:
        the main loop does that with what this returns."""
        records, problems, error = [], {}, None
        if desktop == "kde":
            try:
                if keybindings.remove_kde_legacy(self.run):
                    print("[hotkeys] removed the old install-hotkeys.sh launchers")
            except OSError as e:
                print(f"[hotkeys] old KDE launchers not removed: {e}")
        installed = self._tidy(target, desktop, installed, settled, records)
        if target is not None:
            error = self._install(target, desktop, installed, settled, wanted, named,
                                  launcher, records, problems)
        return records, problems, error

    def _desktop_done(self, outcome):
        self._desktop_job = None
        records, problems, error = outcome
        for record in records:
            self._record(record)
        if self.mode == "desktop":
            self.problems, self.error = problems, error
        self._answered_now()

    def _answered_now(self):
        self._changed()
        if self.answered() and self._on_answer:
            waiting, self._on_answer = self._on_answer, []
            for callback in waiting:
                callback()

    def _record(self, value):
        self.config.hotkeys_installed = value
        try:
            self.config.save()
        except OSError as e:
            print(f"[hotkeys] could not record the desktop's shortcuts: {e}")

    def _tidy(self, target, desktop, installed, settled, records):
        """Take out what an earlier mechanism wrote into the desktop, if that is not
        what is about to be written now. What the record is then: added to `records`,
        for the main loop to keep, and returned."""
        previous = installed.get("mechanism")
        if not previous or previous == target:
            return installed
        names = action_names()
        if previous == "legacy":
            # The old script's, written for whichever desktop this was.
            found = keybindings.writer(desktop, self.run)
        else:
            found = keybindings.writer(previous.split(":", 1)[1], self.run)
        try:
            if found is not None:
                found.remove(names, settled)
        except (OSError, ValueError) as e:
            print(f"[hotkeys] earlier shortcuts not removed: {e}")
            return installed
        if getattr(found, "unfinished", False):
            installed = dict(installed, unfinished=True)    # done at the next start
        else:
            installed = {}
        records.append(installed)
        return installed

    def _install(self, target, desktop, installed, settled, wanted, named, launcher,
                 records, problems):
        """Write the shortcuts into the desktop - only when they, where the launcher is,
        what they are called or where they go changed since they were last written.

        Where they go is the file, for Hyprland: once the user moves to hyprland.lua,
        hyprland.conf is not read, and with a record that did not say which file it
        was, the block was never written into the new one - while Settings said it
        was, and the menu showed the keys.

        A key that is bound there already (the writer's clashes) is not written: it
        would fire both, and on Sway ours, last in the file, would silently replace the
        user's own. It is a problem instead, said as an X11 grab's "taken by another
        program" is. The record holds what was written, so a key that clashed is looked
        at again at every start, and written once it is free. On _write_desktop's
        thread: the record goes into `records`, the clashes into `problems`, and what
        went wrong writing is returned."""
        found = keybindings.writer(desktop, self.run)
        problems.update(self._clashes(found, wanted))
        bind = {action: key for action, key in wanted.items() if action not in problems}
        record = {"mechanism": target, "bindings": bind,
                  "launcher": launcher, "into": found.describe(),
                  "labels": {action: named[action] for action in bind}}
        if installed == record:
            return None
        if not bind and not installed:
            # No shortcut to write and none of the app's in the desktop: nothing to do,
            # and nothing to record. Recording it saved config.json - and with it every
            # setting at its default, settings nobody had chosen - at the first start of
            # every session whose desktop takes the shortcuts (Hyprland, Sway, Cinnamon,
            # GNOME before 48), before anything was set up.
            return None
        try:
            found.apply(bind, named, action_names(), settled)
        except (OSError, ValueError) as e:
            return str(e)
        # Left unfinished, the record differs from the next start's, which finishes.
        records.append(dict(record, unfinished=True)
                       if getattr(found, "unfinished", False) else record)
        return None

    def _clashes(self, found, wanted):
        """{action: what has its key already} in the desktop `found` writes into. Only
        advice: whatever goes wrong in finding out is logged, and nothing clashes."""
        check = getattr(found, "clashes", None)
        if check is None or not wanted:
            return {}
        try:
            return dict(check(wanted))
        except (OSError, ValueError) as e:
            print(f"[hotkeys] the desktop's own shortcuts could not be read: {e}")
        except Exception:
            _log("Reading the desktop's own shortcuts failed:")
        return {}

    def _portal_changed(self):
        """From the portal's signals, which arrive on the main loop."""
        if self.impl is not None:
            self.problems = dict(self.impl.failed)
        self.on_change()
        if self.answered() and self._on_answer:
            waiting, self._on_answer = self._on_answer, []
            for callback in waiting:
                callback()

    def answered(self):
        """Whether how the shortcuts went is known. Not yet, where the portal binds them,
        until the desktop has answered - which it does after start() has returned, and
        after the user has answered its dialog, if it shows one - nor while the desktop's
        own keybindings are being written (_write_desktop)."""
        if self._desktop_job is not None:
            return False
        return not (self.mode == "portal" and self.impl is not None
                    and not self.impl.answered)

    def when_answered(self, callback):
        """callback() once how the shortcuts went is known: now, or as the portal's
        answer arrives. Only once, and not at all for shortcuts set up again before
        then."""
        if self.answered():
            callback()
        else:
            self._on_answer.append(callback)

    def report(self):
        """What to tell the user of the shortcuts just set up, or None when every key
        went as asked: which were not bound, and why - and where the desktop kept
        another key than the one asked for (PortalHotkeys.kept)."""
        if self.error:
            return f"Shortcuts not saved: {self.error}"
        said = []
        problems = [f"{shortcuts.label(self.wanted[name])} ({problem})"
                    for name, problem in self.problems.items() if name in self.wanted]
        if problems:
            said.append("Not bound: " + "; ".join(problems) + ".")
        kept = getattr(self.impl, "kept", None) if self.mode == "portal" else None
        if kept:
            named = labels(self.config)
            said.append("GNOME kept the key it had: " + "; ".join(
                f"{trigger} for {named.get(name, name)}, not "
                f"{shortcuts.label(self.wanted[name])}"
                for name, trigger in kept.items() if name in self.wanted)
                + ". Change it in GNOME's Settings > Apps > DA Assistant.")
        return " ".join(said) or None

    def _recheck_later(self):
        self._rechecks = 0
        self._recheck_source = GLib.timeout_add_seconds(self.RECHECK_SECONDS,
                                                        self._recheck)

    def _cancel_recheck(self):
        if self._recheck_source is not None:
            GLib.source_remove(self._recheck_source)
            self._recheck_source = None

    def _recheck(self):
        """Set the shortcuts up again once the portal answers, if that changes how.

        Started at login, the app may ask before xdg-desktop-portal answers. The answer
        it did not get was once kept for the whole run, and the shortcuts were written
        into GNOME's keybindings where its portal would have bound them; now the portal
        is asked again (session.PROBE_RETRY), and this looks for its answer, every
        RECHECK_SECONDS for a while. A timeout callback."""
        from . import session
        # Not waited for: a probe begun now is read at the next look (session._asked).
        if session.portal_answered(wait=0):
            self._recheck_source = None
            if choose(self.config)[0] != self.mode:
                print("[hotkeys] the portal has answered: shortcuts set up again")
                self.stop()
                self.start()
            return False
        self._rechecks += 1
        if self._rechecks >= self.RECHECKS:
            self._recheck_source = None
            return False
        return True

    def trigger_label(self, action):
        """The key that runs `action` now, for the menu - or None."""
        if action not in self.wanted or action in self.problems:
            return None
        if self.mode == "portal":
            return (self.impl.triggers.get(action) or None) if self.impl else None
        if self.mode == "desktop" and self._desktop_job is not None:
            return None                 # being written
        if self.mode in ("x11", "desktop") and not self.error:
            return shortcuts.label(self.wanted[action])
        return None

    def describe(self):
        """A sentence for Settings > Shortcuts on how shortcuts work here."""
        if self.mode == "x11":
            return ("This is an X11 session: DA Assistant listens for these keys itself "
                    "while it runs, and says if another program already has one.")
        if self.mode == "portal":
            return ("Your desktop manages these shortcuts (the GlobalShortcuts portal). "
                    "The keys chosen here are suggestions: it may ask you to confirm "
                    "them, and once it has bound one, it keeps it until you change it "
                    "in its own shortcut settings.")
        if self.mode == "desktop":
            return (f"Saved into {self.detail}, each running DA Assistant, when you "
                    f"press Save. A key already bound there is left to what it does, and "
                    f"marked here. Nothing else there is changed"
                    + ("; a backup is kept." if self.detail.startswith("~") else "."))
        if self.mode == "manual":
            return ("This desktop cannot be set up automatically. Bind these commands to "
                    "keys in its keyboard settings:")
        return f"Shortcuts are off: {self.detail}."

    def stop(self):
        self._cancel_recheck()
        self._let_desktop_go()
        if self.impl is not None:
            self.impl.stop()
            self.impl = None
