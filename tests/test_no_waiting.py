"""Nothing the main loop does waits without a short, fixed limit for something outside
the app: a program it runs, the session bus, the desktop's own keybindings.

- The portal's and Cinnamon's probes were gdbus runs of 5 s each on the main loop: at
  every start, every capture, every 10 s for two minutes while the portal did not answer,
  and in Diagnostics - one after another.
- A program killed at its timeout was then waited for with no limit (subprocess.run),
  and one that left its output open to a program of its own held its caller until that
  one ended.
- The desktop's keybindings were read and written on the main loop at every start:
  gsettings once per schema and per custom shortcut, hyprctl twice, 15 s each at most.
"""

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (the suite's own cache, before the app is imported)

from assistant import gtkcompat  # noqa: E402,F401
from assistant import hotkeys, keybindings, procs, session  # noqa: E402
from assistant.config import Config  # noqa: E402


class AProgramThatDoesNotEnd(unittest.TestCase):
    def test_one_whose_output_stays_open_is_not_waited_for_after_its_time(self):
        # sh ends at once; the sleep it leaves behind holds its output open.
        started = time.monotonic()
        with self.assertRaises(procs.subprocess.TimeoutExpired):
            procs.run(["sh", "-c", "sleep 6 & echo started"], capture_output=True,
                      text=True, timeout=0.5)
        self.assertLess(time.monotonic() - started, 0.5 + procs.END_SECONDS + 1.5)

    def test_the_desktops_programs_are_run_so(self):
        with mock.patch.object(keybindings, "HOST_SECONDS", 0.5):
            started = time.monotonic()
            code, said = keybindings.run_host(["sh", "-c", "sleep 6 & echo started"])
        self.assertLess(time.monotonic() - started, 0.5 + procs.END_SECONDS + 1.5)
        self.assertNotEqual(code, 0)

    def test_one_that_ends_in_time_is_read_whole(self):
        done = procs.run(["sh", "-c", "echo hello; echo there >&2"], capture_output=True,
                         text=True, timeout=5)
        self.assertEqual((done.returncode, done.stdout, done.stderr),
                         (0, "hello\n", "there\n"))


class AProbeThatDoesNotAnswer(unittest.TestCase):
    def setUp(self):
        saved = {name: getattr(session, name) for name in
                 ("_portal_xml", "_portal_names", "_portal_unanswered", "_PORTAL")}

        def restore():
            for name, value in saved.items():
                setattr(session, name, value)
        self.addCleanup(restore)
        session._portal_xml = session._portal_names = session._portal_unanswered = None
        session._PORTAL = session._Question()
        self.release = threading.Event()
        self.addCleanup(self.release.set)

    def stalled(self, *_args):
        self.release.wait(20)
        return ""

    def test_the_main_loop_waits_once_and_briefly(self):
        with mock.patch.object(session, "_dbus_introspect", side_effect=self.stalled), \
                mock.patch.object(session, "WAIT_SECONDS", 0.3):
            started = time.monotonic()
            self.assertFalse(session.portal_has("Screenshot"))
            first = time.monotonic() - started
            started = time.monotonic()
            self.assertFalse(session.portal_has("GlobalShortcuts"))
            self.assertFalse(session.portal_answered())
            again = time.monotonic() - started
        self.assertLess(first, 1.0)
        self.assertLess(again, 0.2, "the probe under way is not waited for again")

    def test_its_answer_is_taken_when_it_comes(self):
        xml = ("node /org/freedesktop/portal/desktop {\n"
               "  interface org.freedesktop.portal.Screenshot {\n"
               "    properties:\n      readonly u version = 2;\n  };\n};\n")

        def late(*_args):
            self.release.wait(20)
            return xml

        with mock.patch.object(session, "_dbus_introspect", side_effect=late), \
                mock.patch.object(session, "WAIT_SECONDS", 0.2):
            self.assertFalse(session.portal_has("Screenshot"))      # not yet
            self.release.set()
            self.assertTrue(support.pump(lambda: session._PORTAL.answered, 5))
            self.assertTrue(session.portal_has("Screenshot"))
            self.assertEqual(session.portal_version("Screenshot"), 2)

    def test_a_timer_asking_again_never_waits(self):
        with mock.patch.object(session, "_dbus_introspect", side_effect=self.stalled):
            started = time.monotonic()
            self.assertFalse(session.portal_answered(wait=0))
        self.assertLess(time.monotonic() - started, 0.2)


class AClipboardWhoseOwnerDoesNotAnswer(unittest.TestCase):
    """GTK's wait_for_text, wait_is_image_available and the rest waited 30 s each, one
    after the other, for an owner that did not answer - an app stuck with its clipboard
    still its own - and a reader killed at its time was then waited for with no limit."""

    def test_a_read_is_over_in_its_time(self):
        from assistant import clipboard
        board = support.FakeBoard("never given", answers=False)
        with mock.patch.object(clipboard.Gtk.Clipboard, "get", return_value=board), \
                mock.patch.object(clipboard.session, "session_type", return_value="x11"), \
                mock.patch.object(clipboard.shutil, "which", lambda name: None), \
                mock.patch.object(clipboard, "READ_SECONDS", 1.5), \
                mock.patch.object(clipboard, "GTK_SECONDS", 0.5):
            started = time.monotonic()
            self.assertEqual(clipboard.get_text(), (None, "empty"))
            self.assertLess(time.monotonic() - started, 2.5)
            started = time.monotonic()
            self.assertEqual(clipboard.offers(board), (False, False))
            self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn("text", board.asked)

    def test_a_reader_whose_output_stays_open_is_let_go_of(self):
        from assistant import clipboard
        started = time.monotonic()
        # Killed at its time; the sleep it started holds its output open.
        self.assertIsNone(clipboard._run(["sh", "-c", "sleep 8 & exec sleep 30"],
                                         timeout=0.5))
        self.assertLess(time.monotonic() - started, 0.5 + procs.END_SECONDS + 1.5)


class TheDesktopsKeybindings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.release = threading.Event()
        self.addCleanup(self.release.set)

    def test_they_are_written_off_the_main_loop_and_said_once_written(self):
        config = Config(os.path.join(self.dir, "config.json"))
        config.hotkeys = {"ocr_only": "<Control><Shift>5"}
        asked = []

        def slow_gsettings(args):
            asked.append(args)
            self.release.wait(20)
            return 0, "@as []" if args[:2] == ["gsettings", "get"] else ""

        changed = []
        manager = hotkeys.HotkeyManager(config, lambda action: None,
                                        on_change=lambda: changed.append(True),
                                        run=slow_gsettings)
        with mock.patch.object(session, "desktop", return_value="cinnamon"), \
                mock.patch.object(session, "session_type", return_value="wayland"), \
                mock.patch.object(session, "portal_has", return_value=False), \
                mock.patch.object(session, "portal_answered", return_value=True):
            started = time.monotonic()
            manager.start()
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertEqual(manager.mode, "desktop")
            self.assertFalse(manager.answered(), "being written")
            self.assertIsNone(manager.trigger_label("ocr_only"))
            told = []
            manager.when_answered(lambda: told.append(True))
            self.release.set()
            self.assertTrue(support.pump(manager.answered, 10))
        self.assertTrue(asked)
        self.assertEqual(told, [True])
        self.assertEqual(changed, [True])
        self.assertEqual(manager.trigger_label("ocr_only"), "Ctrl+Shift+5")
        self.assertEqual(Config(config.config_file).hotkeys_installed["mechanism"],
                         "desktop:cinnamon")

    def test_a_job_overtaken_by_a_stop_brings_nothing_back(self):
        config = Config(os.path.join(self.dir, "config.json"))
        config.hotkeys = {"ocr_only": "<Control><Shift>5"}

        def slow(args):
            self.release.wait(20)
            return 0, "@as []" if args[:2] == ["gsettings", "get"] else ""

        manager = hotkeys.HotkeyManager(config, lambda action: None, run=slow)
        with mock.patch.object(session, "desktop", return_value="cinnamon"), \
                mock.patch.object(session, "session_type", return_value="wayland"), \
                mock.patch.object(session, "portal_has", return_value=False), \
                mock.patch.object(session, "portal_answered", return_value=True):
            manager.start()
            manager.stop()
            self.release.set()
            support.pump(lambda: False, 0.5)
        self.assertFalse(config.hotkeys_installed, "nothing it wrote is recorded")


if __name__ == "__main__":
    unittest.main()
