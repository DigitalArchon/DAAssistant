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

import json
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
import support  # noqa: E402  (the suite's own cache, before the app is imported)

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
            code, _said = keybindings.run_host(["sh", "-c", "sleep 6 & echo started"])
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

    def test_nothing_copied_is_read_as_nothing_without_reading_an_empty_answer(self):
        """request_targets, and get_targets of an answer with no data, hand PyGObject
        3.58 a NULL array of length -1, which it dereferences: the AppImage died at Look
        up word with nothing copied and one of its windows focused (seen live). TARGETS
        is asked for as contents, and an empty answer is not read (support.FakeBoard
        refuses request_targets, and FakeSelection an empty get_targets)."""
        from assistant import clipboard
        empty = support.FakeBoard()
        self.assertEqual(clipboard._targets(empty), set())
        self.assertEqual(clipboard.offers(empty), (False, False))
        self.assertEqual(empty.asked, ["targets", "targets"])
        held = support.FakeBoard("glorp", image=True)
        self.assertEqual(clipboard._targets(held), {"UTF8_STRING", "text/plain",
                                                    "image/png"})
        self.assertEqual(clipboard.offers(held), (True, True))
        with mock.patch.object(clipboard.Gtk.Clipboard, "get", return_value=empty), \
                mock.patch.object(clipboard.session, "session_type",
                                  return_value="wayland"), \
                mock.patch.object(clipboard, "_current", return_value=True), \
                mock.patch.object(clipboard.shutil, "which", lambda name: None):
            self.assertEqual(clipboard.get_text(), (None, "empty"))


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



class FilesTheUserPicked(unittest.TestCase):
    """A file attached, a chat saved, a chooser opened where the last one was: each may
    be on a share, and each was read or written, or looked at, on the main loop."""

    def setUp(self):
        from assistant.ui import chat
        self.chat = chat
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        config = Config(os.path.join(self.dir, "c.json"))
        app = type("App", (), {"config": config, "client": None,
                               "notify": lambda self, *a, **k: None})()
        with mock.patch.object(chat, "WebKit2", None):
            self.window = chat.ChatWindow(app, "Ask anything", [
                {"role": "user", "content": "q", "display": "q"},
                {"role": "assistant", "content": "a", "model": "m"}])
        self.addCleanup(self.window.destroy)

    def test_a_file_attached_is_read_off_the_main_loop(self):
        from assistant import attachments
        path = os.path.join(self.dir, "notes.md")
        with open(path, "w") as f:
            f.write("# Notes\n")
        read = attachments.read_file

        def slow(chosen):
            self.release.wait(20)
            return read(chosen)

        with mock.patch.object(attachments, "read_file", side_effect=slow):
            started = time.monotonic()
            self.window.attach_files([path])
            self.assertLess(time.monotonic() - started, self.window.FILE_WAIT + 1)
            self.assertEqual(self.window.status.get_text(), "Reading notes.md…")
            self.release.set()
            self.assertTrue(support.pump(lambda: self.window._attachments, 10))
        self.assertEqual([a["name"] for a in self.window._attachments], ["notes.md"])

    def test_one_that_does_not_answer_is_not_attached_and_the_rest_go_ahead(self):
        from assistant import attachments, offloop
        first, second = (os.path.join(self.dir, name) for name in ("gone.md", "here.md"))
        for path in (first, second):
            with open(path, "w") as f:
                f.write("text\n")
        read, run = attachments.read_file, offloop.run

        def stuck(chosen):
            if chosen == first:
                self.release.wait(20)
            return read(chosen)

        with mock.patch.object(attachments, "read_file", side_effect=stuck), \
                mock.patch.object(offloop, "run",
                                  lambda *a, **k: run(*a, **dict(k, seconds=0.3))):
            self.window.attach_files([first, second])
            self.assertTrue(support.pump(lambda: self.window._attachments, 10))
        self.assertEqual([a["name"] for a in self.window._attachments], ["here.md"])

    def test_a_save_is_written_off_the_main_loop(self):
        from assistant.ui import chat
        path = os.path.join(self.dir, "out.md")
        chooser = mock.Mock()
        chooser.run.return_value = chat.Gtk.ResponseType.ACCEPT
        chooser.get_filename.return_value = path
        write = chat.write_whole

        def slow(target, data):
            self.release.wait(20)
            write(target, data)

        with mock.patch.object(chat.Gtk.FileChooserNative, "new", return_value=chooser), \
                mock.patch.object(chat, "write_whole", side_effect=slow):
            started = time.monotonic()
            self.window._on_save_markdown(None)
            self.assertLess(time.monotonic() - started, 2 * self.window.FILE_WAIT + 1)
            self.assertEqual(self.window.status.get_text(), "Saving…")
            self.release.set()
            self.assertTrue(support.pump(
                lambda: self.window.status.get_text().startswith("Saved"), 10))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), self.window._markdown() + "\n")

    def test_a_remembered_folder_on_a_share_that_has_gone_is_not_waited_for(self):
        from assistant import disk
        with mock.patch.object(disk, "remote", return_value=True), \
                mock.patch.object(disk, "ask", return_value=None):
            self.assertEqual(disk.start_folder("/mnt/nas/saved"), os.path.expanduser("~"))
        self.assertEqual(disk.start_folder(os.path.join(self.dir, "not-there")), "")
        self.assertEqual(disk.start_folder(self.dir), self.dir)

    def asked(self, path, statvfs):
        """What disk.ask's process answers of `path`, run here with `statvfs` in place of
        os.statvfs: [isdir, parent isdir, exists], or the exception it ended with."""
        import contextlib
        import io
        import runpy

        from assistant import disk
        script = os.path.join(tempfile.mkdtemp(dir=self.dir), "ask.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(disk._ASK)
        out = io.StringIO()
        with mock.patch.object(sys, "argv", [script, path]), \
                mock.patch.object(os, "statvfs", side_effect=statvfs), \
                contextlib.redirect_stdout(out):
            runpy.run_path(script, run_name="__main__")
        return json.loads(out.getvalue())

    def test_a_share_is_asked_what_its_client_cannot_answer_from_its_cache(self):
        """isdir and exists were answered from the client's cache a few seconds after a
        CIFS share was cut, and the lookup then waited in open() (seen live); statvfs is
        always asked of the server."""
        asked = []
        self.assertEqual(self.asked(self.dir, lambda path: asked.append(path)),
                         [True, True, True])
        self.assertEqual(asked, [self.dir])
        # Not there: the folder it would be in is asked instead.
        missing = os.path.join(self.dir, "not-there")
        asked.clear()

        def refused(path):
            asked.append(path)
            if path == missing:
                raise FileNotFoundError(path)

        self.assertEqual(self.asked(missing, refused), [False, True, False])
        self.assertEqual(asked, [missing, self.dir])

        class Gone(Exception):
            """statvfs on a share that has gone: it never comes back (the process is
            ended at its time), and nothing is printed."""

        def gone(_path):
            raise Gone()

        with self.assertRaises(Gone):
            self.asked(self.dir, gone)

    def test_the_kernels_table_says_which_mounts_are_shares(self):
        from assistant import disk
        table = ("22 1 8:1 / / rw - ext4 /dev/sda1 rw\n"
                 "40 22 0:50 / /mnt/nas rw - cifs //nas/share rw\n"
                 "41 22 0:51 / /mnt/my\\040disk rw - fuseblk /dev/sdb1 rw\n"
                 "42 22 0:52 / /run/user/1000/gvfs rw - fuse.gvfsd-fuse gvfsd rw\n")
        self.assertTrue(disk.remote("/mnt/nas/dictionaries", table))
        self.assertFalse(disk.remote("/home/me/dictionaries", table))
        self.assertFalse(disk.remote("/mnt/my disk/dvd", table))
        self.assertTrue(disk.remote("/run/user/1000/gvfs/smb-share/dvd", table))


class AnImportStuckOnTheDvd(unittest.TestCase):
    """An import reading the DVD's copy on a share that had gone held its flag, and the
    Import button with it, for good - and it had no Stop."""

    def test_it_is_let_go_of_and_what_it_builds_later_is_not_put_in_place(self):
        import types

        from assistant.reference import encyclopedia as module
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        release = threading.Event()
        self.addCleanup(release.set)
        made = module.Encyclopedia(types.SimpleNamespace(encyclopedia_dir=root),
                                   data_dir=os.path.join(root, "data"))

        def stuck(dvd, dest, report, cancel, building=None):
            open(building, "w").close()
            release.wait(20)                    # deaf to cancel: stuck in a read
            return {"EB": 1, "EBI": 0, "EBK": 0}

        replaced = []
        with mock.patch.object(module, "import_dvd", side_effect=stuck), \
                mock.patch.object(module.atomic, "replace",
                                  side_effect=lambda *a: replaced.append(a)):
            worker = threading.Thread(target=lambda: self.assertRaises(
                module.EncyclopediaError, made.import_from, root), daemon=True)
            worker.start()
            self.assertTrue(support.pump(lambda: made._partial, 5))
            building = made._partial[0]
            started = time.monotonic()
            made.stop_import(wait=0.2)
            self.assertLess(time.monotonic() - started, 1)
            self.assertIsNone(made.importing, "the Import button is the user's again")
            self.assertFalse(os.path.exists(building))
            release.set()
            worker.join(5)
        self.assertEqual(replaced, [])
        self.assertIsNone(made.importing)

    def test_one_stopped_says_nothing_more_once_its_thread_comes_back(self):
        """Stopped while it was asking whether the DVD's copy answers, it was let go of
        at once - and ten seconds on, as that question ended, it said "Encyclopedia
        import failed: … did not answer" all the same (seen live)."""
        import types

        from assistant import disk
        from assistant.reference import encyclopedia as module
        from assistant.ui.dialogs import SettingsDialog
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        release = threading.Event()
        self.addCleanup(release.set)
        config = Config(os.path.join(root, "c.json"))
        config.encyclopedia_enabled = True
        config.encyclopedia_dir = root
        made = module.Encyclopedia(types.SimpleNamespace(encyclopedia_dir=root),
                                   data_dir=os.path.join(root, "data"))
        said = []

        def asked(path, timeout=disk.SHARE_SECONDS):
            release.wait(20)                    # the share's question, still running
            raise disk.ShareGone(path, timeout)

        dialog = SettingsDialog(None, config, type("C", (), {"config": config}),
                                encyclopedia=made,
                                notify=lambda message, urgency="low": said.append(message))
        self.addCleanup(dialog.destroy)
        with mock.patch.object(module.disk, "answers", side_effect=asked):
            dialog._on_import(None)
            self.assertTrue(support.pump(lambda: made._stop is not None, 5))
            dialog._on_stop_import(None)
            self.assertIsNone(made.importing, "the Import button is the user's again")
            release.set()
            support.pump(lambda: False, 1)
        self.assertEqual(said, [], "an import stopped says nothing more")


class ALateAnswer(unittest.TestCase):
    def test_is_said_as_what_happened_not_as_the_apps_own_fault(self):
        """offloop.Late was a plain Exception, and errors.describe said it as "something
        went wrong inside the app (Late); the details are in errors.log" - a share that
        had gone, in the Look up window, Settings and the encyclopedia (seen live)."""
        from assistant import errors, offloop
        late = offloop.Late(10, "The dictionaries folder")
        self.assertIsInstance(late, OSError)
        self.assertEqual(errors.describe(late),
                         "The dictionaries folder did not answer in 10 seconds")


class APortalThatStartsAgain(unittest.TestCase):
    """The shortcuts live in the portal's session. xdg-desktop-portal-gnome restarted,
    and the session went with it: the shortcuts did nothing for the rest of the run,
    while the menu and Settings still showed them bound (seen live, Ubuntu 26.04)."""

    class Bus:
        """A connection that keeps what is subscribed and asked, and answers nothing
        until told to - never on the main loop's time."""

        def __init__(self):
            self.subscribed, self.sent, self.pending = {}, [], []

        def get_unique_name(self):
            return ":1.42"

        def signal_subscribe(self, sender, interface, member, path, arg0, flags, handler):
            sub = len(self.subscribed) + 1
            self.subscribed[sub] = (member, arg0, handler)
            return sub

        def signal_unsubscribe(self, sub):
            self.subscribed.pop(sub, None)

        def call(self, _dest, path, _interface, method, *args):
            self.sent.append((method, path))
            self.pending.append(args[-1])

        def call_sync(self, *_args):
            raise AssertionError("nothing is waited for on the main loop")

        def call_finish(self, _result):
            return None

        def answer(self, method):
            """The portal's answer to the last `method` asked, as GDBus hands it over."""
            index = max(i for i, (asked, _path) in enumerate(self.sent) if asked == method)
            self.pending[index](self, None)

        def emit(self, member, arg0, path, params):
            for name, matched, handler in list(self.subscribed.values()):
                if name == member and matched in (None, arg0) or (
                        name == member and matched and arg0.startswith(matched + ".")):
                    handler(None, None, path, None, member, params)

    def setUp(self):
        from gi.repository import GLib
        self.GLib = GLib
        patches = [mock.patch.object(hotkeys.PortalHotkeys, "AGAIN_AFTER_MS", 20),
                   mock.patch.object(hotkeys.keybindings, "app_entry")]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.bus = self.Bus()
        self.portal = hotkeys.PortalHotkeys(lambda name: None, {"ocr_only": "<Control>1"})
        self.portal._create(self.bus)
        self.portal.session_handle = "/org/freedesktop/portal/desktop/session/1_42/old"

    def owner(self, name, old, new):
        self.bus.emit("NameOwnerChanged", name, "/org/freedesktop/DBus",
                      self.GLib.Variant("(sss)", (name, old, new)))

    def asked(self):
        return [method for method, _path in self.bus.sent]

    def asked_again(self):
        """Whether the session is asked for again once the portal has answered Register,
        each step waiting for nothing."""
        if not support.pump(lambda: "Register" in self.asked(), 5):
            return False
        self.assertEqual(self.asked().count("CreateSession"), 1, "not before Register")
        self.bus.answer("Register")
        return self.asked().count("CreateSession") == 2

    def test_the_session_is_asked_for_again_when_the_desktops_backend_goes(self):
        self.assertEqual(self.asked(), ["CreateSession"])
        self.owner("org.freedesktop.impl.portal.desktop.gnome", ":1.7", "")
        self.owner("org.freedesktop.impl.portal.desktop.gnome", "", ":1.99")
        self.assertTrue(self.asked_again())
        # The old one let go of, the connection registered with the portal anew, then
        # one new session - one for the whole burst.
        self.assertEqual(self.asked(), ["CreateSession", "Close", "Register",
                                        "CreateSession"])
        self.assertEqual(self.bus.sent[1][1],
                         "/org/freedesktop/portal/desktop/session/1_42/old")
        self.assertIsNone(self.portal.session_handle)
        self.assertFalse(self.portal.answered)

    def test_and_when_the_portal_itself_goes(self):
        self.owner("org.freedesktop.portal.Desktop", ":1.5", "")
        self.assertTrue(self.asked_again())

    def test_and_when_the_session_is_said_to_be_closed(self):
        self.bus.emit("Closed", None, self.portal.session_handle, None)
        self.assertTrue(self.asked_again())

    def test_a_backend_only_starting_asks_for_nothing_again(self):
        """At login the portal starts its backends as the session is asked for: the
        session being made - a dialog the user may be answering - is left alone."""
        self.owner("org.freedesktop.impl.portal.desktop.gtk", "", ":1.88")
        self.owner("org.freedesktop.impl.portal.PermissionStore", ":1.3", "")
        support.pump(lambda: False, 0.3)
        self.assertEqual(self.asked(), ["CreateSession"])

    def test_once_stopped_nothing_is_asked_again(self):
        self.bus.flush_sync = self.bus.close = lambda *_a: None
        self.portal.stop()
        self.assertEqual(self.bus.subscribed, {}, "nothing left listening")
        self.owner("org.freedesktop.portal.Desktop", ":1.5", "")
        support.pump(lambda: False, 0.3)
        self.assertNotIn("Register", self.asked())



class TinfoilsClientIsNotImportedOnTheMainLoop(unittest.TestCase):
    """Importing it brings some 1,200 modules with it: the first private request, the
    tray's Privacy Mode and every review dialog asked for it on the main loop."""

    def test_a_session_begun_there_does_not_import_it(self):
        from assistant import privacy, sealed
        config = Config(os.path.join(tempfile.mkdtemp(), "c.json"))
        self.addCleanup(shutil.rmtree, os.path.dirname(config.config_file), True)
        config.api_key = "k"
        config.privacy_mode = True
        config.private_text_model = config.private_premium_model = "private/glm-5-3"
        with mock.patch.object(sealed, "_known", None), \
                mock.patch.object(sealed, "available",
                                  side_effect=AssertionError("imported on the main loop")):
            session = privacy.PrivacySession.start(config, uses=("text",), wait=False)
        self.assertIsNotNone(session)

    def test_the_app_begins_its_sessions_so_and_imports_it_beforehand(self):
        from assistant import app as app_module
        from assistant import sealed
        assistant = app_module.Assistant.__new__(app_module.Assistant)
        assistant.config = mock.Mock(privacy_mode=True, private_text_model="private/x",
                                     private_premium_model="", private_vision_model="")
        with mock.patch.object(app_module.privacy_module.PrivacySession, "start",
                               return_value=None) as start:
            assistant._start_privacy(("text",))
        self.assertIs(start.call_args.kwargs.get("wait"), False)
        with mock.patch.object(sealed, "known", return_value=None), \
                mock.patch.object(sealed, "check") as check:
            assistant._import_private_client()
        check.assert_called_once_with()

    def test_only_models_in_use_need_the_client_at_startup(self):
        from assistant import app, sealed
        from assistant.config import DEFAULTS
        from types import SimpleNamespace
        tray = app.Assistant.__new__(app.Assistant)
        tray.config = SimpleNamespace(**DEFAULTS)
        with mock.patch.object(sealed, "known", return_value=None), \
                mock.patch.object(sealed, "check") as check:
            tray._import_private_client()
            check.assert_not_called()  # inactive private/ defaults
            tray.config.vision_provider = "tinfoil"
            tray._import_private_client()
            check.assert_called_once_with()
            check.reset_mock()
            tray.config.privacy_mode = True
            tray.config.private_text_model = "Chutes::a/b-TEE"
            tray.config.private_vision_model = tray.config.private_premium_model = "TEE/x"
            tray._import_private_client()
            check.assert_not_called()  # the ordinary vision provider is inactive now
            tray.config.private_premium_model = "Tinfoil::glm"
            tray._import_private_client()
            check.assert_called_once_with()



class MoreOfTheSameKind(unittest.TestCase):
    def test_diagnostics_does_not_import_tinfoils_client_to_say_whether_it_is_there(self):
        from assistant import privacy, sealed
        config = Config(os.path.join(tempfile.mkdtemp(), "c.json"))
        self.addCleanup(shutil.rmtree, os.path.dirname(config.config_file), True)
        with mock.patch.object(sealed, "_known", None), \
                mock.patch.object(sealed, "check") as check, \
                mock.patch.object(sealed, "available",
                                  side_effect=AssertionError("imported on the main loop")):
            lines = privacy.summary_lines(config, wait=False)
        self.assertIn("E2EE client   : being looked for", lines)
        check.assert_called_once_with()

    def test_whether_the_encyclopedia_is_there_waits_for_no_search(self):
        import types

        from assistant.reference.encyclopedia import Encyclopedia
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        encyclopedia = Encyclopedia(types.SimpleNamespace(encyclopedia_dir=""),
                                    data_dir=folder)
        encyclopedia._db, encyclopedia._meta = object(), {"EB": "1"}  # open already
        encyclopedia._lock.acquire()        # a search in another window, under way
        self.addCleanup(encyclopedia._lock.release)
        result = []
        worker = threading.Thread(target=lambda: result.append(encyclopedia.available()),
                                  daemon=True)
        worker.start()
        worker.join(2)
        self.assertEqual(result, [True])


if __name__ == "__main__":
    unittest.main()
