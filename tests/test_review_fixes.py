"""Regression tests for the defects found in the September 2026 review.

Each of these was live in a build where "all features are working as intended": they sit
on paths that are only reached when something else has already gone slightly wrong, or
on a desktop other than the one the app was written on.

Run:  python3 -m unittest tests.test_review_fixes -v
"""

import io
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (the suite's own cache, before the app is imported)

import requests
from PIL import Image

from assistant import gtkcompat  # noqa: F401
from assistant import (atomic, clipboard, errors, imaging, models, session, theming,
                       webkitguard)
from assistant.capture import cli
from assistant.config import Config
from assistant.llm import LLMClient, LLMError
from assistant.ui.chat import history_for
from assistant.ui.markdown_html import render_markdown

ROOT = pathlib.Path(__file__).resolve().parent.parent


class TempDir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class UnclosedTagsDoNotEatTheAnswer(unittest.TestCase):
    def test_a_mentioned_script_tag_keeps_what_follows(self):
        out = render_markdown("Add a <script> tag to your page.\n\nThen reload it.")
        self.assertIn("Then reload it.", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertNotIn("<script", out)

    def test_the_same_for_iframe_and_style(self):
        for tag in ("iframe", "style", "object"):
            out = render_markdown(f"Use an <{tag}> for that.\n\nSecond paragraph.")
            self.assertIn("Second paragraph.", out, tag)
            self.assertNotIn(f"<{tag}", out, tag)

    def test_a_real_script_element_is_still_dropped_whole(self):
        out = render_markdown("before <script>alert(1)</script> after")
        self.assertNotIn("alert(1)", out)
        self.assertIn("after", out)

    def test_an_unclosed_one_cannot_smuggle_a_closed_one_through(self):
        out = render_markdown("<script>alert(1)</script> and then a bare <script> tag")
        self.assertNotIn("<script", out)


class HistorySentUpstream(unittest.TestCase):
    def test_errors_are_for_the_reader_only(self):
        history = history_for([
            {"role": "user", "content": "q"},
            {"role": "assistant", "content": "**Error:** HTTP 503", "error": True},
        ])
        self.assertEqual(history, [{"role": "user", "content": "q"}])

    def test_an_unanswered_turn_is_folded_into_the_next_not_dropped(self):
        # The first turn is the one carrying the captured text; losing it would leave
        # "try again" with nothing to try again on.
        history = history_for([
            {"role": "user", "content": "what is this?\n\n---\nERR 0x80070643",
             "search_query": "0x80070643"},
            {"role": "assistant", "content": "**Error:** timed out", "error": True},
            {"role": "user", "content": "try again"},
        ])
        self.assertEqual([turn["role"] for turn in history], ["user"])
        self.assertIn("0x80070643", history[0]["content"])
        self.assertIn("try again", history[0]["content"])
        self.assertEqual(history[0]["search_query"], "0x80070643")

    def test_an_ordinary_conversation_is_untouched(self):
        turns = [{"role": "user", "content": "a"},
                 {"role": "assistant", "content": "b", "is_premium": True},
                 {"role": "user", "content": "c", "display": "shown"}]
        self.assertEqual(history_for(turns), [{"role": "user", "content": "a"},
                                              {"role": "assistant", "content": "b"},
                                              {"role": "user", "content": "c"}])


class CorruptConfigIsSetAside(TempDir):
    def test_saving_does_not_destroy_the_file_it_could_not_read(self):
        path = os.path.join(self.dir, "config.json")
        broken = '{"api_key": "sk-precious", "max_tokens": 4096,}'
        with open(path, "w") as f:
            f.write(broken)
        os.chmod(path, 0o600)

        config = Config(path)
        self.assertIsNotNone(config.load_error)
        config.use_premium = True           # the tray checkbox
        config.save()

        with open(path + ".corrupt") as f:
            self.assertEqual(f.read(), broken)
        self.assertEqual(os.stat(path + ".corrupt").st_mode & 0o777, 0o600)
        self.assertTrue(Config(path).use_premium)


class DetachedConfig(TempDir):
    def test_trying_values_out_leaves_the_live_config_alone(self):
        path = os.path.join(self.dir, "config.json")
        live = Config(path)
        live.api_key = "saved"
        live.save()

        trial = live.detached(api_key="typed-but-not-saved", use_premium=True,
                              not_a_setting=1)
        self.assertEqual(trial.api_key, "typed-but-not-saved")
        self.assertEqual(trial.active_text_model(), live.premium_text_model)
        self.assertFalse(hasattr(trial, "not_a_setting"))

        self.assertEqual(live.api_key, "saved")
        # Nothing marked dirty either: that set is what the next save() writes over
        # whatever is on disk.
        with open(path, "w") as f:
            json.dump({"vision_model": "edited-by-hand"}, f)
        live.save()
        self.assertEqual(Config(path).vision_model, "edited-by-hand")


class ClipboardThatIsNotText(unittest.TestCase):
    def test_wl_paste_is_asked_for_text(self):
        argv = next(argv for argv, name in clipboard.FALLBACKS if name == "wl-paste")
        self.assertEqual(argv[argv.index("--type") + 1], "text")

    def test_undecodable_output_is_not_an_exception(self):
        gtk_clipboard = support.FakeBoard(image=True)
        # A reader that hands back a PNG where text was asked for.
        png = [([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\x89PNG\\r\\n')"],
                "wl-paste")]
        with mock.patch.object(clipboard.Gtk.Clipboard, "get",
                               return_value=gtk_clipboard), \
                mock.patch.object(clipboard.session, "session_type", return_value="x11"), \
                mock.patch.object(clipboard, "FALLBACKS", png):
            self.assertEqual(clipboard.get_text(), (None, "image"))


class FakeSession:
    def __init__(self, error):
        self.error = error
        self.posts = []

    def post(self, url, **kwargs):
        self.posts.append(kwargs)
        raise self.error


class TimeoutsAndRetries(TempDir):
    def _client(self, error):
        config = Config(os.path.join(self.dir, "c.json"))
        config.api_key = "k"
        client = LLMClient(config)
        client.session = FakeSession(error)
        return client

    def test_a_request_that_was_received_is_not_sent_again(self):
        client = self._client(requests.exceptions.ReadTimeout("read timed out"))
        with self.assertRaises(LLMError) as raised:
            client.complete("m", [{"role": "user", "content": "hi"}])
        self.assertEqual(len(client.session.posts), 1)
        self.assertIn("No response within 180 seconds", str(raised.exception))

    def test_a_timeout_of_one_second_is_one_second(self):
        client = self._client(requests.exceptions.ReadTimeout("read timed out"))
        client.config.request_timeout = 1
        with self.assertRaises(LLMError) as raised:
            client.complete("m", [{"role": "user", "content": "hi"}])
        self.assertIn("No response within 1 second", str(raised.exception))
        self.assertNotIn("1 seconds", str(raised.exception))

    def test_one_that_never_arrived_still_is(self):
        client = self._client(requests.exceptions.ConnectTimeout("no route"))
        with mock.patch("assistant.llm.time.sleep"), self.assertRaises(LLMError):
            client.complete("m", [{"role": "user", "content": "hi"}])
        self.assertEqual(len(client.session.posts), 3)

    def test_connecting_gets_seconds_and_answering_gets_minutes(self):
        client = self._client(requests.exceptions.ReadTimeout())
        with self.assertRaises(LLMError):
            client.complete("m", [{"role": "user", "content": "hi"}])
        connect, read = client.session.posts[0]["timeout"]
        self.assertLessEqual(connect, 15)
        self.assertEqual(read, client.config.request_timeout)


class ModelCacheBelongsToAProvider(TempDir):
    def test_another_providers_catalogue_is_a_miss(self):
        cache = os.path.join(self.dir, "models.json")
        with mock.patch.object(models, "CACHE_DIR", self.dir), \
                mock.patch.object(models, "CACHE_FILE", cache):
            models.save_cache([{"id": "a/b"}], "https://one.example/v1/models")
            self.assertIsNotNone(models.load_cache(url="https://one.example/v1/models"))
            self.assertIsNone(models.load_cache(url="https://two.example/v1/models"))

    def test_two_saves_at_once_leave_one_whole_list(self):
        # The start-up refresh and a first request's ensure_listed, on two threads:
        # both part way through writing when either renames its file into place.
        import threading
        cache = os.path.join(self.dir, "models.json")
        both_writing = threading.Barrier(2, timeout=10)
        real_fsync = os.fsync

        def fsync(fd):
            # Both temp files written, neither yet in place (atomic.write_bytes).
            real_fsync(fd)
            both_writing.wait()

        lists = {"long": [{"id": f"vendor/model-{n}"} for n in range(500)],
                 "short": [{"id": "a/b"}]}
        with mock.patch.object(models, "CACHE_DIR", self.dir), \
                mock.patch.object(models, "CACHE_FILE", cache), \
                mock.patch.object(atomic.os, "fsync", fsync):
            savers = [threading.Thread(target=models.save_cache,
                                       args=(listed, "https://one.example/v1/models"))
                      for listed in lists.values()]
            for saver in savers:
                saver.start()
            for saver in savers:
                saver.join(15)
        with open(cache) as f:
            saved = json.load(f)["models"]
        self.assertIn(saved, list(lists.values()))
        self.assertEqual(os.listdir(self.dir), ["models.json"])


class CaptureTempFiles(unittest.TestCase):
    def test_the_path_sits_in_a_directory_nobody_else_can_enter(self):
        path = cli._tempfile()
        try:
            directory = os.path.dirname(path)
            self.assertEqual(stat.S_IMODE(os.stat(directory).st_mode), 0o700)
            # Left for the tool to create: spectacle and Cinnamon refuse an existing file.
            self.assertFalse(os.path.exists(path))
        finally:
            cli._discard(path)
        self.assertFalse(os.path.exists(directory))

    def test_discard_copes_with_a_tool_that_wrote_nothing(self):
        path = cli._tempfile()
        cli._discard(path)
        cli._discard(path)          # and with being called twice
        self.assertFalse(os.path.exists(os.path.dirname(path)))


class DebugCapturesArePrivate(TempDir):
    def test_directory_and_file_modes(self):
        with mock.patch.object(imaging.os.path, "expanduser",
                               return_value=os.path.join(self.dir, "captures")):
            os.makedirs(os.path.join(self.dir, "captures"), mode=0o775)
            path = imaging._save_debug(b"png")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)


class PlainHttpIsRefused(unittest.TestCase):
    """It was only warned about, and sent all the same. See tests/test_https.py."""

    def test_only_a_remote_http_url_is_refused(self):
        from assistant import netguard
        self.assertTrue(netguard.problem("http://api.example.com/v1/chat/completions"))
        self.assertIsNone(netguard.problem("https://nano-gpt.com/api/v1/chat/completions"))
        self.assertIsNone(netguard.problem("http://localhost:11434/v1/chat/completions"))
        self.assertIsNone(netguard.problem("http://127.0.0.1:8080/v1"))


class HotkeyRestart(TempDir):
    def test_switching_hotkeys_off_stops_reporting_the_old_mechanism(self):
        from assistant.hotkeys import HotkeyManager
        config = Config(os.path.join(self.dir, "c.json"))
        manager = HotkeyManager(config, lambda action: None,
                                run=lambda args: (0, ""))
        manager.mode, manager.detail = "x11", "X11 key grabs"
        config.hotkey_mode = "off"
        with mock.patch.object(session, "desktop", return_value="cinnamon"):
            manager.start()
        self.assertEqual(manager.mode, "off")
        self.assertEqual(manager.detail, "switched off in Settings > Advanced")


if __name__ == "__main__":
    unittest.main()


class KdePortalCannotPickARegion(unittest.TestCase):
    """The KDE portal's screenshot dialog offers whole screens and windows only.

    Its three choices - full screen, current screen, active window - contain no
    rectangular region, so taking that rung on KDE handed back an uncropped screen as
    though the user had selected it, and Spectacle's own picker was never reached.
    """

    def _manager(self, desktop, spectacle=True, portal_version=2):
        from assistant import capture

        which = lambda name: "/usr/bin/" + name if name == "spectacle" and spectacle else None
        with mock.patch.object(session, "session_type", return_value="wayland"), \
                mock.patch.object(session, "desktop", return_value=desktop), \
                mock.patch.object(session, "portal_has", return_value=True), \
                mock.patch.object(session, "portal_version", return_value=portal_version), \
                mock.patch.object(session, "has_cinnamon_screenshot", return_value=False), \
                mock.patch.object(capture.cli.shutil, "which", side_effect=which):
            manager = capture.CaptureManager()
            return manager.describe_chain()

    def test_kde_asks_spectacle_for_the_region_and_never_the_portal_picker(self):
        chain = self._manager("kde")
        self.assertNotIn("portal-interactive", chain)
        self.assertEqual(chain[0], "cli-spectacle")

    def test_other_desktops_still_lead_with_the_portal(self):
        chain = self._manager("gnome", spectacle=False)
        self.assertEqual(chain[0], "portal-interactive")

    def test_kde_without_spectacle_falls_to_fullscreen_and_our_own_crop(self):
        chain = self._manager("kde", spectacle=False)
        self.assertNotIn("portal-interactive", chain)
        self.assertEqual(chain[0], "portal-fullscreen+crop")

    def test_the_backend_refuses_the_rung_even_if_called_directly(self):
        from assistant.capture.portal import PortalBackend

        backend = PortalBackend()
        backend._version = 2
        errors = []
        with mock.patch.object(session, "desktop", return_value="kde"):
            backend.select_region(lambda image: None, errors.append)
        self.assertEqual(len(errors), 1)
        self.assertNotEqual(errors[0].strip().lower(), "cancelled")   # must fall through


class SpectacleFlagProbing(unittest.TestCase):
    def test_a_short_flag_is_not_found_inside_a_long_one(self):
        self.assertFalse(cli._has_flag("  -o, --output <file>\n  --nonotify", "-n"))
        self.assertTrue(cli._has_flag("  -n, --nonotify", "-n"))
        self.assertTrue(cli._has_flag("  -r, --region", "--region"))

    def test_plasma_6_options_produce_long_flags(self):
        help_text = ("-b, --background\n-n, --nonotify\n-r, --region\n"
                     "-f, --fullscreen\n-o, --output <fileName>")
        with mock.patch.object(cli.procs, "run",
                               return_value=subprocess.CompletedProcess(
                                   [], 0, stdout=help_text, stderr="")):
            args = cli._spectacle_args("/tmp/x.png", region=True)
        self.assertEqual(args, ["spectacle", "--background", "--nonotify", "--region",
                                "--output", "/tmp/x.png"])


class SpectacleCancellationIsNotAFailure(unittest.TestCase):
    def _select(self, returncode, stderr, write=False):
        backend = cli.CliBackend.__new__(cli.CliBackend)
        backend.tool = "spectacle"

        def fake_run(cmd, timeout=120):
            if write:
                with open(cmd[-1], "wb") as fh:
                    Image.new("RGB", (4, 4)).save(fh, "PNG")
            return subprocess.CompletedProcess(cmd, returncode, stdout="", stderr=stderr)

        with mock.patch.object(cli, "_run", side_effect=fake_run), \
                mock.patch.object(cli, "_spectacle_args",
                                  side_effect=lambda path, region: ["spectacle", path]):
            return backend._select_blocking()

    def test_escape_leaves_no_file_and_reads_as_cancelled(self):
        self.assertIsNone(self._select(0, ""))
        self.assertIsNone(self._select(1, ""))          # some versions exit non-zero

    def test_a_tool_that_complained_is_still_a_failure(self):
        with self.assertRaises(cli.CaptureError):
            self._select(1, "Unknown option 'region'")

    def test_a_written_file_comes_back_as_an_image(self):
        self.assertEqual(self._select(0, "", write=True).size, (4, 4))


FakeClipboard = support.FakeBoard


def _fake_gtk(board):
    return mock.Mock(Clipboard=mock.Mock(get=mock.Mock(return_value=board)))


class ClipboardOnWaylandWithoutFocus(unittest.TestCase):
    """A Wayland client is offered the clipboard only while it has keyboard focus.

    A tray app never has it, so GTK hands back nothing and every clipboard action
    reported "the clipboard is empty" - on KDE Wayland, always.
    """

    def _get_text(self, board, tools=(), klipper=None, session_type="x11"):
        gdbus = subprocess.CompletedProcess([], 0, stdout=klipper or "", stderr="")
        with mock.patch.object(clipboard, "Gtk", _fake_gtk(board)), \
                mock.patch.object(clipboard.session, "session_type",
                                  return_value=session_type), \
                mock.patch.object(clipboard.shutil, "which",
                                  side_effect=lambda n: "/usr/bin/" + n if n in tools else None), \
                mock.patch.object(clipboard, "_run", return_value=gdbus):
            return clipboard.get_text()

    def test_klipper_answers_when_gtk_and_the_tools_cannot(self):
        text, kind = self._get_text(FakeClipboard(None), tools=("gdbus",),
                                    klipper="('hello from klipper',)\n")
        self.assertEqual((text, kind), ("hello from klipper", "text"))

    def test_klipper_text_keeps_its_quotes_and_newlines(self):
        text, _ = self._get_text(FakeClipboard(None), tools=("gdbus",),
                                 klipper="('it\\'s \"here\"\\nline two',)\n")
        self.assertEqual(text, "it's \"here\"\nline two")

    def test_an_empty_klipper_is_not_mistaken_for_content(self):
        _, kind = self._get_text(FakeClipboard(None), tools=("gdbus",), klipper="('',)\n")
        self.assertEqual(kind, "empty")

    def test_gtk_still_wins_when_it_has_an_answer(self):
        text, kind = self._get_text(FakeClipboard("from gtk"), tools=("gdbus",),
                                    klipper="('stale',)\n")
        self.assertEqual((text, kind), ("from gtk", "text"))

    def test_the_hint_names_the_missing_package_only_where_it_helps(self):
        with mock.patch.object(clipboard.session, "session_type", return_value="wayland"), \
                mock.patch.object(clipboard.shutil, "which", return_value=None), \
                mock.patch.object(clipboard, "_klipper_text", return_value=None):
            self.assertIn("wl-clipboard", clipboard.unreadable_hint())

        with mock.patch.object(clipboard.session, "session_type", return_value="x11"):
            self.assertEqual(clipboard.unreadable_hint(), "")   # empty really is empty

        with mock.patch.object(clipboard.session, "session_type", return_value="wayland"), \
                mock.patch.object(clipboard.shutil, "which", return_value="/usr/bin/wl-paste"):
            self.assertEqual(clipboard.unreadable_hint(), "")

    def test_klipper_does_not_read_the_highlighted_text(self):
        # KDE without wl-clipboard: the clipboard is read through Klipper, and needs no
        # hint; the highlighted text cannot be, and does.
        with mock.patch.object(clipboard.session, "session_type", return_value="wayland"), \
                mock.patch.object(clipboard.shutil, "which", return_value=None), \
                mock.patch.object(clipboard, "_klipper_text", return_value="copied"):
            self.assertEqual(clipboard.unreadable_hint(), "")
            hint = clipboard.unreadable_hint(selection=True)
        self.assertIn("highlighted text", hint)
        self.assertIn("wl-clipboard", hint)


class WebKitThatKillsTheProcess(TempDir):
    """A crash cannot be caught in the process it kills, so it is caught on the way back."""

    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.dir, "webkit-crash")
        self.patches = [mock.patch.object(webkitguard, "STATE_FILE", self.state),
                        mock.patch.object(webkitguard, "LOG_DIR", self.dir),
                        mock.patch.dict(os.environ, {}, clear=False)]
        for p in self.patches:
            p.start()
        os.environ.pop(webkitguard.FORCE_OFF, None)
        self.restart()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.restart()
        super().tearDown()

    @staticmethod
    def restart():
        """The app starting again: nothing of the last run's is loading."""
        webkitguard._loading.clear()

    def test_two_views_that_never_rendered_disable_webkit(self):
        self.assertFalse(webkitguard.blocked()[0])
        webkitguard.note_attempt()          # the process dies here
        self.restart()
        self.assertFalse(webkitguard.blocked()[0], "one strike is not a verdict")
        webkitguard.note_attempt()          # and again
        blocked, reason = webkitguard.blocked()
        self.assertTrue(blocked)
        self.assertIn(self.state, reason)   # and says how to undo it

    def test_a_view_that_rendered_leaves_nothing_behind(self):
        webkitguard.note_attempt()
        webkitguard.note_success()
        self.assertFalse(webkitguard.blocked()[0])

    def test_one_stray_kill_is_forgiven_by_the_next_view_that_works(self):
        # A logout or an OOM kill mid-load looks identical to a crash from here, and
        # must not cost the rendered view for good.
        webkitguard.note_attempt()
        self.restart()
        webkitguard.note_attempt()
        webkitguard.note_success()
        webkitguard.note_attempt()
        self.assertFalse(webkitguard.blocked()[0])

    def test_two_windows_loading_at_once_are_one_run_not_two_crashes(self):
        first, second, third = object(), object(), object()
        webkitguard.note_attempt(first)
        webkitguard.note_attempt(second)
        self.assertFalse(webkitguard.blocked()[0])
        webkitguard.note_success(first)
        self.assertTrue(os.path.exists(self.state), "the second is still loading")
        webkitguard.note_attempt(third)
        self.assertFalse(webkitguard.blocked()[0])
        webkitguard.note_success(second)
        webkitguard.note_success(third)
        self.assertFalse(os.path.exists(self.state))

    def test_quitting_mid_load_does_not_count_as_a_crash(self):
        webkitguard.note_attempt()
        webkitguard.note_clean_exit()
        self.assertFalse(webkitguard.blocked()[0])

    def test_the_environment_can_force_it_off(self):
        os.environ[webkitguard.FORCE_OFF] = "1"
        self.assertTrue(webkitguard.blocked()[0])
        os.environ[webkitguard.FORCE_OFF] = "0"
        self.assertFalse(webkitguard.blocked()[0])


class FailuresReachTheUser(TempDir):
    def test_an_unhandled_callback_error_is_logged_and_shown(self):
        seen = []
        log = os.path.join(self.dir, "errors.log")
        with mock.patch.object(errors, "LOG_DIR", self.dir), \
                mock.patch.object(errors, "LOG_FILE", log), \
                mock.patch.object(sys, "stderr", io.StringIO()) as printed:
            errors.install(lambda message, urgency="low": seen.append(message))
            try:
                errors._handle(*self._raise())
            finally:
                sys.excepthook = sys.__excepthook__
        self.assertIn("ValueError: from a callback", seen[0])
        self.assertIn("Traceback", printed.getvalue())
        with open(log) as fh:
            self.assertIn("Traceback", fh.read())

    @staticmethod
    def _raise():
        try:
            raise ValueError("from a callback")
        except ValueError:
            return sys.exc_info()


class WebKitThatImportsButDoesNotWork(unittest.TestCase):
    """The failure that left KDE users with no chat window and no message.

    gi reports a typelib whose shared library could not be loaded as a *warning*, then
    hands back a namespace whose every class is an unclassed 'void' type. Importing it
    succeeds; the first use raises TypeError, in the middle of building a window.
    """

    class Broken:
        @staticmethod
        def Settings():
            raise TypeError("could not get a reference to type class")

    class Working:
        @staticmethod
        def Settings():
            return object()

    def test_a_namespace_that_raises_on_first_use_is_not_usable(self):
        self.assertFalse(gtkcompat.webkit_is_usable(self.Broken))

    def test_one_that_answers_is(self):
        self.assertTrue(gtkcompat.webkit_is_usable(self.Working))

    def test_the_status_line_tells_the_two_kinds_of_no_apart(self):
        with mock.patch.object(gtkcompat, "has_webkit", return_value=False), \
                mock.patch.object(gtkcompat, "_WEBKIT", None):
            self.assertIn("typelib missing", gtkcompat.webkit_status())
        with mock.patch.object(gtkcompat, "has_webkit", return_value=False), \
                mock.patch.object(gtkcompat, "_WEBKIT", self.Broken):
            self.assertIn("unusable", gtkcompat.webkit_status())

    def test_tray_and_shortcuts_leave_webkit_unloaded(self):
        # Discovery already imported every window. Exercise the real import chain
        # in a fresh interpreter, without taking the desktop's shortcuts or bus.
        code = """
import sys
from unittest import mock
from assistant import __main__, app, gtkcompat
tray = app.Assistant.__new__(app.Assistant)
tray.tray = tray.capture = mock.MagicMock()
tray.hotkeys = mock.MagicMock(wanted={}, problems={})
with mock.patch.object(app.Gtk, 'main'), mock.patch.object(app.recentguard, 'put_back'):
    tray.run()
tray._settings_changed_in_chats()
tray._make_open_windows_private()
tray._release_privacy_holds()
assert 'gi.repository.WebKit2' not in sys.modules
assert gtkcompat._USABLE_WEBKIT is None
"""
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, timeout=15,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_first_view_probes_the_library_once_even_when_broken(self):
        with mock.patch.object(gtkcompat, "_WEBKIT", None), \
                mock.patch.object(gtkcompat, "_USABLE_WEBKIT", None), \
                mock.patch.object(gtkcompat, "_load_webkit", return_value=self.Broken) as load:
            self.assertFalse(gtkcompat.has_webkit())
            self.assertFalse(gtkcompat.has_webkit())
            load.assert_called_once_with()


class NoGraphicsDriverThreadsForWebKit(unittest.TestCase):
    """WebKit's DMA-BUF renderer set up OpenGL in the app's own process when its first
    object was made, and GTK's Wayland backend did when a page was first drawn; the
    driver kept its threads for the life of the process: 17 of the 23 threads left once a
    chat window had closed, with Mesa's software renderer on 8 CPUs. gtkcompat switches
    both off before anything starts, for the app and its web processes only. Each case is
    a fresh interpreter: gtkcompat does this on import. (GTK's part shows only on
    Wayland, which the suite does not run on; it was checked on the lab's desktops.)"""

    def run_python(self, code, **env):
        environ = {k: v for k, v in os.environ.items()
                   if k not in gtkcompat.GL_SWITCHES}
        environ.update(env)
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, timeout=30,
                                capture_output=True, text=True, env=environ)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_off_for_the_app_and_back_as_it_was_for_what_it_starts(self):
        self.run_python("""
import os
from assistant import gtkcompat, hostenv
assert os.environ["WEBKIT_DISABLE_DMABUF_RENDERER"] == "1"
assert os.environ["GDK_GL"] == "disable"
children = hostenv.host_env()
assert "WEBKIT_DISABLE_DMABUF_RENDERER" not in children and "GDK_GL" not in children
""")

    def test_a_value_of_the_users_own_wins(self):
        self.run_python("""
import os
from assistant import gtkcompat, hostenv
assert os.environ["WEBKIT_DISABLE_DMABUF_RENDERER"] == "0"
assert os.environ["GDK_GL"] == ""
assert not hostenv._own
""", WEBKIT_DISABLE_DMABUF_RENDERER="0", GDK_GL="")

    @unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display")
    @unittest.skipUnless(gtkcompat.has_webkit(), "needs WebKitGTK")
    def test_the_first_webkit_object_starts_no_driver_threads(self):
        # Without the switch, a bare Settings() started 21 threads here: GLib's own, which
        # the running app has anyway, and 17 of Mesa's (llvmpipe-0..7, 8 unnamed, disk$0).
        out = self.run_python("""
import collections, json, os
names = lambda: collections.Counter(open(f"/proc/self/task/{t}/comm").read().strip()
                                    for t in os.listdir("/proc/self/task"))
from assistant import gtkcompat
before = names()
assert gtkcompat.has_webkit()
gtkcompat._WEBKIT.Settings()
print(json.dumps(names() - before))
""")
        started = json.loads(out.splitlines()[-1])
        for glibs_own in ("gmain", "gdbus", "pool-spawner"):
            started.pop(glibs_own, None)
        self.assertLessEqual(sum(started.values()), 1, started)


class ThemeThatTheDesktopAskedForButCannotSupply(TempDir):
    """An AppImage is styled by the host: the name comes from the desktop, the theme
    from /usr/share/themes. When only the first arrives, GTK silently draws Adwaita and
    the app matches nothing around it - on Wayland especially, where there is no
    XSettings daemon and the name comes from a settings.ini that KDE only writes when
    kde-gtk-config is installed."""

    def _with_themes(self, *names):
        for name in names:
            os.makedirs(os.path.join(self.dir, "themes", name, "gtk-3.0"))
            open(os.path.join(self.dir, "themes", name, "gtk-3.0", "gtk.css"), "w").close()
        return mock.patch.dict(os.environ, {"XDG_DATA_DIRS": self.dir,
                                            "XDG_DATA_HOME": self.dir,
                                            "HOME": self.dir})

    def test_a_theme_on_disk_is_found(self):
        with self._with_themes("Breeze"):
            self.assertTrue(theming.find_theme("Breeze").endswith("gtk.css"))

    def test_an_older_gtk_directory_still_counts(self):
        os.makedirs(os.path.join(self.dir, "themes", "Breeze", "gtk-3.20"))
        open(os.path.join(self.dir, "themes", "Breeze", "gtk-3.20", "gtk.css"), "w").close()
        with mock.patch.dict(os.environ, {"XDG_DATA_DIRS": self.dir,
                                          "XDG_DATA_HOME": self.dir, "HOME": self.dir}):
            self.assertIsNotNone(theming.find_theme("Breeze"))

    def test_a_missing_one_is_named_as_missing_with_a_way_out(self):
        with self._with_themes("Adwaita"), \
                mock.patch.object(theming, "settings",
                                  return_value={"gtk-theme-name": "Breeze",
                                                "gtk-icon-theme-name": "breeze"}), \
                mock.patch.object(theming, "backend", return_value="wayland"):
            text = "\n".join(theming.summary())
        self.assertIn("NOT FOUND", text)
        self.assertIn("breeze-gtk", text)       # what to install
        self.assertIn("breeze", text)           # icons came through; the theme did not

    def test_gtks_own_themes_are_not_reported_as_missing(self):
        with self._with_themes(), \
                mock.patch.object(theming, "settings",
                                  return_value={"gtk-theme-name": "Adwaita"}), \
                mock.patch.object(theming, "backend", return_value="x11"):
            theme = theming.theme_line()
        self.assertIn("built into GTK", theme)
        self.assertNotIn("NOT FOUND", theme)

    def test_an_icon_theme_nobody_asked_for_is_not_called_missing(self):
        with mock.patch.object(theming, "settings", return_value={}), \
                mock.patch.object(theming, "backend", return_value="wayland"):
            lines = theming.summary()
        icons = [line for line in lines if line.startswith("Icon theme")][0]
        self.assertEqual(icons.split(":", 1)[1].strip(), "(unset)")

    def test_no_theme_setting_at_all_is_described_as_that(self):
        # Not "NOT FOUND, install (unset)": nothing was asked for, so nothing is
        # missing. It means no desktop settings reached this process.
        with mock.patch.object(theming, "settings", return_value={}), \
                mock.patch.object(theming, "backend", return_value="wayland"), \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GTK_THEME", None)
            line = theming.theme_line()
            advice = "\n".join(theming.summary())
        self.assertIn("no theme setting reached this process", line)
        self.assertNotIn("NOT FOUND", line)
        self.assertNotIn("(unset)", advice.split("->")[-1] if "->" in advice else "")


class WhyWebKitWouldNotLoad(unittest.TestCase):
    def test_the_loaders_own_message_is_reported(self):
        with mock.patch("ctypes.CDLL",
                        side_effect=OSError("/usr/lib/libavif.so.16: undefined symbol: "
                                            "SharpYuvConvertWithOptions")):
            detail = gtkcompat.webkit_failure_detail()
        self.assertIn("libavif", detail)
        self.assertIn("SharpYuvConvertWithOptions", detail)

    def test_a_library_that_loads_reports_nothing(self):
        with mock.patch("ctypes.CDLL", return_value=object()):
            self.assertEqual(gtkcompat.webkit_failure_detail(), "")

    def test_the_status_line_carries_it(self):
        with mock.patch.object(gtkcompat, "has_webkit", return_value=False), \
                mock.patch.object(gtkcompat, "_WEBKIT", object()), \
                mock.patch.object(gtkcompat, "webkit_failure_detail",
                                  return_value="libavif.so.16: undefined symbol: X"):
            status = gtkcompat.webkit_status()
        self.assertIn("library unusable", status)
        self.assertIn("libavif", status)


class AMissingThemeIsSaidOutLoud(TempDir):
    def test_a_theme_that_is_not_installed_is_reported_at_startup(self):
        with mock.patch.dict(os.environ, {"XDG_DATA_DIRS": self.dir,
                                          "XDG_DATA_HOME": self.dir, "HOME": self.dir},
                             clear=False), \
                mock.patch.object(theming, "settings",
                                  return_value={"gtk-theme-name": "Breeze"}):
            os.environ.pop("GTK_THEME", None)
            self.assertIn("breeze-gtk", theming.problem())

    def test_a_theme_that_is_installed_says_nothing(self):
        os.makedirs(os.path.join(self.dir, "themes", "Breeze", "gtk-3.0"))
        open(os.path.join(self.dir, "themes", "Breeze", "gtk-3.0", "gtk.css"), "w").close()
        with mock.patch.dict(os.environ, {"XDG_DATA_DIRS": self.dir,
                                          "XDG_DATA_HOME": self.dir, "HOME": self.dir},
                             clear=False), \
                mock.patch.object(theming, "settings",
                                  return_value={"gtk-theme-name": "Breeze"}):
            os.environ.pop("GTK_THEME", None)
            self.assertEqual(theming.problem(), "")

    def test_nor_does_one_of_gtks_own(self):
        with mock.patch.object(theming, "settings",
                               return_value={"gtk-theme-name": "Adwaita"}):
            self.assertEqual(theming.problem(), "")


class StaleGtkOnWayland(unittest.TestCase):
    """GTK hears of a new clipboard only while the app has focus, and otherwise answers
    with what it last heard: after one of the app's windows had been focused, the text
    copied once it closed came back as the text before (KDE, GNOME 50 and Hyprland).
    On Wayland the tools, which ask the compositor afresh, come first."""

    def read(self, call, board, answers, session_type="wayland", tools=("wl-paste",)):
        def run(argv, timeout=3, binary=False):
            out = answers.get(argv[0] + (" --primary" if "--primary" in argv else "")
                              + (" image" if "image/png" in argv else ""))
            return subprocess.CompletedProcess(argv, 0 if out else 1, out or "", "")

        with mock.patch.object(clipboard, "Gtk", _fake_gtk(board)), \
                mock.patch.object(clipboard.session, "session_type",
                                  return_value=session_type), \
                mock.patch.object(clipboard.shutil, "which",
                                  side_effect=lambda n: "/usr/bin/" + n if n in tools else None), \
                mock.patch.object(clipboard, "_run", side_effect=run):
            return call()

    def test_the_text_copied_last_is_read_not_gtks_old_one(self):
        self.assertEqual(self.read(clipboard.get_text, FakeClipboard("AAA from before"),
                                   {"wl-paste": "BBB copied since"}),
                         ("BBB copied since", "text"))

    def test_so_is_the_highlighted_text(self):
        self.assertEqual(self.read(clipboard.get_selection, FakeClipboard("old"),
                                   {"wl-paste --primary": "new"}), "new")

    def test_a_picture_is_found_by_the_tool_not_by_gtks_memory(self):
        board = FakeClipboard("AAA from before")
        with mock.patch.object(clipboard, "get_image", return_value=object()):
            self.assertEqual(self.read(clipboard.get_text, board, {}), (None, "image"))

    def test_with_no_tool_gtk_is_still_asked(self):
        # While a window of the app's has focus, when GTK is current; see
        # test_selection_and_pictures.NothingStaleOnWayland for any other time.
        with mock.patch.object(clipboard, "_focused", return_value=True):
            self.assertEqual(self.read(clipboard.get_text, FakeClipboard("all there is"),
                                       {}, tools=()), ("all there is", "text"))

    def test_on_x11_gtk_comes_first_as_it_always_did(self):
        self.assertEqual(self.read(clipboard.get_text, FakeClipboard("from gtk"),
                                   {"wl-paste": "never asked"}, session_type="x11"),
                         ("from gtk", "text"))


class ReadersRunWithTheLoopTurning(unittest.TestCase):
    def test_text_comes_back_decoded(self):
        result = clipboard._run([sys.executable, "-c", "print('héllo')"])
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "héllo"))

    def test_bytes_come_back_as_they_are(self):
        result = clipboard._run([sys.executable, "-c",
                                 "import sys; sys.stdout.buffer.write(bytes([0x89, 0x50]))"],
                                binary=True)
        self.assertEqual(result.stdout, bytes([0x89, 0x50]))

    def test_output_that_is_not_text_is_none(self):
        self.assertIsNone(clipboard._run([sys.executable, "-c",
                                          "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')"]))

    def test_a_reader_that_hangs_is_given_up_on(self):
        import time
        started = time.monotonic()
        self.assertIsNone(clipboard._run([sys.executable, "-c", "import time; time.sleep(30)"],
                                         timeout=0.5))
        self.assertLess(time.monotonic() - started, 5)

    def test_a_missing_reader_is_none(self):
        self.assertIsNone(clipboard._run(["/nonexistent/wl-paste"]))
