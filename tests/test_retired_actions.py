"""Translate selected text is gone (4.7.1): read the highlighted text without copying it,
it was not reliable from one desktop to another, and saved only a copy. An install that
had a key for it keeps nothing of it: not the key in its settings, not the shortcut its
desktop keeps for it - only the app's own, and only that one.

Run:  python3 -m unittest tests.test_retired_actions -v
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (the suite's own cache, before the app is imported)

from assistant import APP_ID, hotkeys, keybindings, session  # noqa: E402
from assistant.config import RETIRED_ACTIONS, Config  # noqa: E402

GONE = "translate_selection"

# What GNOME's portal keeps for the app with 4.7.0's two keys bound, as gsettings says it
# (Ubuntu 26.04, Dec 2026).
GNOME_HELD = ("[('translate_text', {'shortcuts': <['<Shift><Control>1']>, 'description': "
              "<'Translate clipboard text'>}), ('translate_selection', {'shortcuts': "
              "<['<Shift><Control>0']>, 'description': <'Translate selected text'>})]")
GNOME_PATH = (f"org.gnome.settings-daemon.global-shortcuts.application:"
              f"/org/gnome/settings-daemon/global-shortcuts/{APP_ID}/")


class Host:
    """The host's programs: gsettings answering with what GNOME holds, gdbus with what
    kglobalaccel answers; every call written down."""

    def __init__(self, held=GNOME_HELD, unregistered="(true,)"):
        self.held, self.unregistered, self.calls = held, unregistered, []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ["gsettings", "get"]:
            return 0, self.held + "\n"
        if args[:2] == ["gsettings", "set"]:
            self.held = args[4]
            return 0, ""
        if args[0] == "gdbus":
            return 0, self.unregistered + "\n"
        return 0, ""

    def sets(self):
        return [c for c in self.calls if c[:2] == ["gsettings", "set"]]


class TheActionIsGone(unittest.TestCase):
    def test_no_action_menu_item_or_key_for_it(self):
        self.assertNotIn(GONE, hotkeys.action_names())
        self.assertNotIn(GONE, hotkeys.LABELS)
        self.assertNotIn(GONE, hotkeys.LEGACY_KEYS)
        self.assertNotIn("<Control><Shift>0", [key for _n, _l, key in hotkeys.ACTIONS])
        self.assertEqual(RETIRED_ACTIONS, {GONE: "Translate selected text"})

    def test_reading_the_highlighted_text_stays_for_the_users_own_actions(self):
        from assistant import clipboard
        from assistant.ui.dialogs import SettingsDialog
        self.assertTrue(callable(clipboard.get_selection))
        self.assertIn("selection", dict(SettingsDialog.ACTION_SOURCES))


class ItsKeyIsDroppedFromTheSettings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.json")

    def test_read_and_saved_without_it(self):
        with open(self.path, "w") as f:
            json.dump({"hotkeys": {"translate_text": "<Control><Shift>1",
                                   GONE: "<Control><Shift>0"}}, f)
        config = Config(self.path)
        self.assertEqual(config.hotkeys, {"translate_text": "<Control><Shift>1"})
        with open(self.path) as f:
            self.assertEqual(json.load(f)["hotkeys"], {"translate_text": "<Control><Shift>1"})

    def test_settings_without_it_are_not_written_for_it(self):
        with open(self.path, "w") as f:
            json.dump({"hotkeys": {"translate_text": "<Control><Shift>1"}}, f)
        before = os.stat(self.path).st_mtime_ns
        Config(self.path)
        self.assertEqual(os.stat(self.path).st_mtime_ns, before)


class TheDesktopsRecordOfItsShortcut(unittest.TestCase):
    def test_gnome_keeps_the_others_and_drops_only_it(self):
        host = Host()
        self.assertEqual(keybindings.forget_portal_shortcuts("gnome", (GONE,), APP_ID, host),
                         [GONE])
        sets = host.sets()
        self.assertEqual(len(sets), 1)
        self.assertEqual(sets[0][2:4], [GNOME_PATH, "shortcuts"])
        self.assertIn("translate_text", sets[0][4])
        self.assertNotIn(GONE, sets[0][4])
        # Only the app's own: no other app's path is read or written.
        self.assertTrue(all(call[2] == GNOME_PATH for call in host.calls))

    def test_gnome_with_nothing_of_it_writes_nothing(self):
        for held in ("[('translate_text', {'shortcuts': <['<Shift><Control>1']>})]",
                     "@a(sa{sv}) []"):
            host = Host(held)
            self.assertEqual(
                keybindings.forget_portal_shortcuts("gnome", (GONE,), APP_ID, host), [])
            self.assertEqual(host.sets(), [])

    def test_gnome_its_only_shortcut_leaves_an_empty_list(self):
        host = Host("[('translate_selection', {'shortcuts': <['<Shift><Control>0']>})]")
        keybindings.forget_portal_shortcuts("gnome", (GONE,), APP_ID, host)
        self.assertEqual(host.held, "@a(sa{sv}) []")

    def test_gnome_without_the_schema_is_passed_over(self):
        def host(args):
            return 1, "No such schema"
        self.assertEqual(keybindings.forget_portal_shortcuts("gnome", (GONE,), APP_ID, host),
                         [])

    def test_kde_unregisters_only_the_apps_own(self):
        host = Host()
        self.assertEqual(keybindings.forget_portal_shortcuts("kde", (GONE,), APP_ID, host),
                         [GONE])
        self.assertEqual(host.calls, [[
            "gdbus", "call", "--session", "--dest", "org.kde.kglobalaccel", "--object-path",
            "/kglobalaccel", "--method", "org.kde.KGlobalAccel.unregister", APP_ID, GONE]])
        self.assertEqual(
            keybindings.forget_portal_shortcuts("kde", (GONE,), APP_ID, Host(
                unregistered="(false,)")), [])

    def test_elsewhere_nothing_is_asked(self):
        for desktop in ("cinnamon", "hyprland", "sway", "xfce", "unknown"):
            host = Host()
            self.assertEqual(
                keybindings.forget_portal_shortcuts(desktop, (GONE,), APP_ID, host), [])
            self.assertEqual(host.calls, [])


class OnStart(unittest.TestCase):
    """The manager asks once a run, once the shortcuts have been set up, off the main loop."""

    def started(self, desktop, hotkeys_wanted=None):
        config = Config(os.path.join(tempfile.mkdtemp(), "c.json"))
        config.hotkeys = dict(hotkeys_wanted or {})
        config.hotkey_mode = "off"
        host = Host()
        with mock.patch.object(session, "desktop", return_value=desktop), \
                mock.patch.object(session, "session_type", return_value="wayland"):
            manager = support.settled_manager()(config, lambda action: None, run=host)
            manager.start()
            self.assertTrue(support.pump(lambda: manager._retired_asked and any(
                c[0] in ("gsettings", "gdbus") for c in host.calls), 5)
                or desktop not in ("gnome", "kde"))
            support.pump(lambda: False, 0.2)
            manager.start()                 # set up again: not asked a second time
            support.pump(lambda: False, 0.2)
        return host

    def test_kde_and_gnome_are_asked_once(self):
        kde = self.started("kde")
        self.assertEqual(sum(c[0] == "gdbus" for c in kde.calls), 1)
        gnome = self.started("gnome")
        self.assertEqual(len(gnome.sets()), 1)
        self.assertNotIn(GONE, gnome.held)

    def test_other_desktops_are_not(self):
        self.assertEqual(self.started("hyprland").calls, [])


class WhatTheAppWroteIntoTheDesktop(unittest.TestCase):
    """The desktop mechanism (GNOME before 48, Cinnamon, Hyprland, Sway) rewrites what it
    wrote whole, so the shortcut for an action that is gone goes with the next start."""

    def test_gnomes_custom_shortcut_for_it_is_taken_out(self):
        ours = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/da-assistant-"
        listed = f"['{ours}translate_text/', '{ours}{GONE}/', '/the/users/own/']"

        class Gsettings:
            def __init__(self):
                self.listed, self.calls = listed, []

            def __call__(self, args):
                self.calls.append(list(args))
                if args[:3] == ["gsettings", "get",
                                "org.gnome.settings-daemon.plugins.media-keys"]:
                    return 0, self.listed
                if args[:2] == ["gsettings", "set"] and args[3] == "custom-keybindings":
                    self.listed = args[4]
                return 0, ""

        host = Gsettings()
        keybindings.GSettingsKeybindings("gnome", host).apply(
            {"translate_text": "<Control><Shift>1"}, dict(hotkeys.LABELS),
            hotkeys.action_names())
        self.assertNotIn(GONE, host.listed)
        self.assertIn("/the/users/own/", host.listed)
        self.assertIn(["gsettings", "reset-recursively",
                       "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:"
                       f"{ours}{GONE}/"], host.calls)


if __name__ == "__main__":
    unittest.main()
