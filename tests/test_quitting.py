"""Quitting always ends the app, and nothing it was waiting for holds it.

- A dialog open as Quit is chosen - Settings, a question, a file chooser - waits in a loop
  of its own, which Gtk.main_quit does not end: the app ran on, and a Save pressed in it
  then set the shortcuts up again for an app that was ending.
- The pools that attest a model's instances are threads Python waits for at exit, each
  task queued in them too, with the tray icon gone and the bus name held.
- The portal's connection, flushed as the shortcuts stop, and a notification, shown on the
  main loop, each waited for the other side for as long as it took.
- A second instance handing its action to the first tried 20 times, 5 seconds each.
"""

import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (the suite's own cache, before the app is imported)

from assistant import gtkcompat  # noqa: E402,F401
from gi.repository import GLib, Gtk  # noqa: E402

from assistant import __main__ as entry  # noqa: E402
from assistant import app as app_module  # noqa: E402
from assistant import hotkeys, ipc, notices  # noqa: E402


class ADialogOpenAsTheAppQuits(unittest.TestCase):
    def test_its_own_loop_is_ended(self):
        dialog = Gtk.Dialog(title="A question")
        dialog.add_button("_Yes", Gtk.ResponseType.YES)
        self.addCleanup(dialog.destroy)
        GLib.timeout_add(100, lambda: app_module.Assistant._end_dialogs() and False)
        failsafe = GLib.timeout_add(5000, lambda: dialog.response(Gtk.ResponseType.YES))
        started = time.monotonic()
        response = dialog.run()
        if time.monotonic() - started < 5:
            GLib.source_remove(failsafe)
        self.assertEqual(response, Gtk.ResponseType.DELETE_EVENT)
        self.assertLess(time.monotonic() - started, 2)

    def test_settings_saved_after_quit_change_nothing(self):
        assistant = app_module.Assistant.__new__(app_module.Assistant)
        assistant._settings_dialog = None
        assistant.config = mock.Mock()
        assistant.client = None
        assistant.encyclopedia = mock.Mock()
        assistant.hotkeys = mock.Mock()
        assistant.service = mock.Mock()
        assistant.notify = mock.Mock()

        class Pressed:
            """Settings, with Quit chosen from the tray while it is open, then Save."""

            def __init__(self, *_args, **_kwargs):
                pass

            def run(self):
                with mock.patch.object(app_module.Gtk, "main_quit"):
                    assistant.quit()
                return Gtk.ResponseType.OK

            def values(self):
                raise AssertionError("nothing of Settings is read after Quit")

            def destroy(self):
                pass

        with mock.patch.object(app_module, "SettingsDialog", Pressed), \
                mock.patch.object(app_module.coredumps, "quitting"), \
                mock.patch.object(app_module.webkitguard, "note_clean_exit"):
            assistant.show_settings()
        assistant.config.save.assert_not_called()
        assistant.hotkeys.start.assert_not_called()

    def test_an_action_arriving_as_it_quits_is_not_done(self):
        assistant = app_module.Assistant.__new__(app_module.Assistant)
        assistant._quitting = True
        assistant.hotkeys = mock.Mock()
        with mock.patch.object(assistant, "ask_anything") as asked:
            assistant.dispatch("ask_anything")
        asked.assert_not_called()


class WorkersLeftAtTheEnd(unittest.TestCase):
    def test_a_pool_still_at_work_does_not_hold_the_process(self):
        from concurrent.futures import ThreadPoolExecutor
        release = threading.Event()
        pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(pool.shutdown, wait=False)
        self.addCleanup(release.set)
        pool.submit(release.wait, 30)
        pool.submit(release.wait, 30)               # queued behind it
        with mock.patch.object(app_module.os, "_exit") as ended, \
                mock.patch("atexit._run_exitfuncs") as handlers:
            app_module.leave(0)
        ended.assert_called_once_with(0)
        handlers.assert_called_once_with()

    def test_with_none_left_it_ends_as_usual(self):
        with mock.patch("threading.enumerate", return_value=[threading.main_thread()]), \
                mock.patch.object(app_module.os, "_exit") as ended:
            self.assertEqual(app_module.leave(3), 3)
        ended.assert_not_called()


class StoppingTheShortcuts(unittest.TestCase):
    def test_a_bus_that_takes_nothing_more_is_not_waited_for(self):
        stuck = threading.Event()
        self.addCleanup(stuck.set)

        class Bus:
            def __init__(self):
                self.closed = False

            def signal_unsubscribe(self, _sub):
                pass

            def call(self, *_args):
                pass

            def flush_sync(self, _cancellable):
                stuck.wait(30)

            def close(self, *_args):
                self.closed = True

        portal = hotkeys.PortalHotkeys(lambda name: None, {"ocr_only": "<Control>1"})
        portal.bus = bus = Bus()
        portal.session_handle = "/org/freedesktop/portal/desktop/session/1_42/t"
        started = time.monotonic()
        portal.stop()
        self.assertLess(time.monotonic() - started, hotkeys.FLUSH_SECONDS + 1)
        self.assertTrue(bus.closed)


class Notifications(unittest.TestCase):
    """Sent on the main loop at every start and after most of what the app does: the
    server's answer is never waited for."""

    class Bus:
        def __init__(self):
            self.calls = []

        def call(self, name, path, interface, method, parameters, reply, flags, timeout,
                 cancellable, callback):
            self.calls.append((method, parameters.unpack(), timeout, callback))

        def call_finish(self, result):
            return GLib.Variant("(u)", (result,))

    def test_one_is_sent_without_waiting_and_the_next_replaces_it(self):
        bus = self.Bus()
        notifier = notices.Notifier("DA Assistant", bus=bus)
        self.assertTrue(notifier.show("Settings saved"))
        method, (app, replaces, _icon, summary, body, _actions, hints, _expire), \
            timeout, answered = bus.calls[0]
        self.assertEqual((method, app, replaces, summary, body),
                         ("Notify", "DA Assistant", 0, "DA Assistant", "Settings saved"))
        self.assertEqual(hints["urgency"], 0)
        self.assertLessEqual(timeout, notices.NOTIFY_SECONDS * 1000)
        answered(bus, 42)                           # the server's answer, when it comes
        notifier.show("Text model: x", urgency="normal")
        self.assertEqual(bus.calls[1][1][1], 42)
        self.assertEqual(bus.calls[1][1][6]["urgency"], 1)

    def test_the_app_says_it_through_the_notifier(self):
        assistant = app_module.Assistant.__new__(app_module.Assistant)
        assistant._notifier = notices.Notifier("DA Assistant", bus=self.Bus())
        assistant.notify("hello")
        self.assertEqual(assistant._notifier._bus.calls[0][1][4], "hello")


class TheNameAsTheAppQuits(unittest.TestCase):
    def test_it_is_let_go_of_without_waiting(self):
        bus = mock.Mock()
        service = ipc.Service(lambda action: None)
        service.bus, service.registration_id = bus, 7
        service.release()
        bus.unregister_object.assert_called_once_with(7)
        args = bus.call.call_args[0]
        self.assertEqual(args[3], "ReleaseName")
        self.assertIsNone(args[-1], "no answer waited for")


class HandingTheActionOver(unittest.TestCase):
    def test_it_is_tried_for_a_few_seconds_in_all(self):
        class Second:
            is_primary = False

            def __init__(self, initial_action=None):
                pass

        def unanswered(action, timeout_ms=5000):
            time.sleep(timeout_ms / 1000)           # a first instance that does not answer
            return False, "no answer"

        with mock.patch.object(app_module, "Assistant", Second), \
                mock.patch.object(ipc, "send_action", side_effect=unanswered):
            started = time.monotonic()
            self.assertEqual(entry.run_app("ocr_only", seconds=1.0), 1)
        self.assertLess(time.monotonic() - started, 2.5)


if __name__ == "__main__":
    unittest.main()
