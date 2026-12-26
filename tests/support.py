"""Imported by every test module before anything of the app's: no core dumps, as the app
has none, and a cache of the suite's own.

The suite turns core dumps off first, with the app's own guard (coredumps.no_core_dumps),
before any test runs: its process undumpable, its memory left out of any dump, its core
size limit 1. Its WebKit processes - every test window's - and anything else a test starts
inherit the limit of 1 and the filter of 0, so one that crashes leaves no core either: a
test's WebKitWebProcess that aborted left a core of 5-6 MB in systemd-coredump on the lab's
Fedora and Omarchy (Nov 14 2026). Discovery imports every test module before it runs any,
and each imports this first.

The app keeps its error log, the WebKit breadcrumb, model lists, the dictionary index and
debug captures under $XDG_CACHE_HOME/da-assistant, decided when it is first imported
(assistant/paths.py). Tests simulate a WebKit that fails, count strikes against WebViews
and write model lists; all of that has to land somewhere that goes away with the run, not
in the cache of whoever runs the tests - where a simulated failure reads as a real one,
and a run killed mid-window leaves a strike that switches their app to plain text.

$XDG_DATA_HOME is a folder of the run's own too, set before GTK is: a file chooser's code
path makes GTK's recent files manager (recentguard), which reads the recent files list
there and writes it as the loop ends, and no test may touch the list of whoever runs it.
"""

import atexit
import os
import shutil
import tempfile

from assistant.coredumps import no_core_dumps
from assistant import no_telemetry as _no_telemetry

no_core_dumps()
# The app sealed its environment as it was imported (no_telemetry.seal): the user's own,
# which user_environment() hands what the app opens for the user, is the test's, as the
# test sets it.
_no_telemetry._BEFORE = None

if "DA_ASSISTANT_TEST_CACHE" not in os.environ:
    CACHE = tempfile.mkdtemp(prefix="da-assistant-tests-")
    os.environ["DA_ASSISTANT_TEST_CACHE"] = CACHE
    os.environ["XDG_CACHE_HOME"] = CACHE
    atexit.register(shutil.rmtree, CACHE, ignore_errors=True)
else:
    CACHE = os.environ["DA_ASSISTANT_TEST_CACHE"]
os.environ["XDG_DATA_HOME"] = os.path.join(CACHE, "data")
os.makedirs(os.environ["XDG_DATA_HOME"], mode=0o700, exist_ok=True)

# No test reaches the network for a model list. A request that finds no cached list
# fetches one first (models.ensure_listed), from wherever the test's settings point -
# nano-gpt.com with a key of "k", as often as not. A test that wants a list patches
# models._get or models._post itself, which this leaves it free to do.
from assistant import models as _models  # noqa: E402


def _offline(url, **_kwargs):
    raise _models.requests.exceptions.ConnectionError(
        f"the tests make no network requests ({url})")


_models._get = _models._post = _offline

# Nor is a private model attested ahead of a message, as a private window or dialog opens
# (privacy.PrivacySession.attest_ahead): many tests open one, whose models are nano-gpt's.
# A test of it, with an enclave of its own, puts attest_ahead back.
from assistant import privacy as _privacy  # noqa: E402

if not hasattr(_privacy, "attests_ahead"):      # this file can be imported under two names
    _privacy.attests_ahead = _privacy.PrivacySession.attest_ahead
attest_ahead = _privacy.attests_ahead
_privacy.PrivacySession.attest_ahead = lambda _self, _models: None

# Nor does any test ask the desktop's own Secret Service whether it is locked
# (keychain._state): xvfb hides windows only, the session bus is still the real one. A
# test that asks puts a stand-in of its own in place (and this back after it).
try:
    import secretstorage as _secretstorage
except ImportError:
    _secretstorage = None
if _secretstorage is not None:
    def _no_bus(*_args, **_kwargs):
        raise _secretstorage.exceptions.SecretServiceNotAvailableException("not in tests")

    _secretstorage.dbus_init = _no_bus

# Nor is the Notesnook of whoever runs them asked anything, or started: what it is found
# by is the run's own, where a test puts a stand-in (StandInNotesnook).
from assistant import notesnook as _notesnook  # noqa: E402

NOTESNOOK_SOCKET = os.path.join(CACHE, "notesnook", "mcp.sock")
if not hasattr(_notesnook, "of_this_user"):     # this file can be imported under two names
    _notesnook.of_this_user = _notesnook.socket_path, _notesnook.launcher
notesnook_socket_path, notesnook_launcher = _notesnook.of_this_user
_notesnook.socket_path = lambda: NOTESNOOK_SOCKET
_notesnook.launcher = lambda: None


class StandInNotesnook:
    """What answers at NOTESNOOK_SOCKET, or another path, as DA Notesnook Unofficial
    does, until `test` ends: `answers` {tool: its data, or a function of what it was
    asked with - raise ValueError for a refusal}. `asked` is what it was asked, as
    (tool, arguments). `not_ready`: how many times it says first that it is locked."""

    KEY = "nn_a_key_of_the_tests"

    def __init__(self, test, path=NOTESNOOK_SOCKET, **answers):
        import socket
        import threading

        self.answers = {"connection": {
            "isSignedIn": True, "canTurnSyncOff": False, "asksFirst": False,
            "canSaveAnywhere": False, "notes": 2, "notebook": "nb1",
            "notebooks": [{"id": "nb1", "title": "AI"},
                          {"id": "nb2", "title": "Work / Chats"}]}, **answers}
        self.asked, self.not_ready = [], 0
        self.silent = threading.Event()         # set: it takes what is sent, and is still
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        if os.path.exists(path):
            os.unlink(path)
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(path)
        self._server.listen(8)
        self._path, self._open = path, True
        threading.Thread(target=self._serve, daemon=True).start()
        test.addCleanup(self.close)

    def close(self):
        import socket

        if self._open:
            self._open = False
            self._server.shutdown(socket.SHUT_RDWR)
            self._server.close()
            os.unlink(self._path)

    def _serve(self):
        import threading

        while self._open:
            try:
                connection, _address = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._talk, args=(connection,), daemon=True).start()

    def _talk(self, connection):
        try:
            self._answer_lines(connection)
        except OSError:
            pass                                # gone, as an app that was stopped goes

    def _answer_lines(self, connection):
        import json

        with connection, connection.makefile("rwb") as line:
            if line.readline().strip().decode() != self.KEY:
                line.write(b"refused\n")
                return
            line.write(b"ok\n")
            line.flush()
            for text in line:
                if self.silent.is_set():
                    continue
                asked = json.loads(text)
                line.write(json.dumps({"jsonrpc": "2.0", "id": asked["id"],
                                       **self._answer(**asked["params"])}).encode() + b"\n")
                line.flush()

    def _answer(self, name, arguments):
        if self.not_ready:
            self.not_ready -= 1
            return {"error": {"code": -32001, "message": "Notesnook is locked"}}
        self.asked.append((name, arguments))
        answer = self.answers.get(name)
        if answer is None:
            return {"result": {"isError": True, "content": [
                {"type": "text", "text": f"There is no tool {name}"}]}}
        try:
            data = answer(arguments) if callable(answer) else answer
        except ValueError as e:
            return {"result": {"isError": True, "content": [
                {"type": "text", "text": str(e)}]}}
        return {"result": {"content": [{"type": "text", "text": ""}],
                           "structuredContent": data}}


def pump(until, seconds=5.0):
    """Turn the main loop until `until()` is true, for `seconds` at most: whether it is.
    For what the app now hands back to the main loop from a thread of its own
    (offloop.py)."""
    import time

    from gi.repository import GLib
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while not until():
        if time.monotonic() >= deadline:
            return False
        if not context.iteration(False):
            time.sleep(0.005)
    return True


def settled_manager():
    """hotkeys.HotkeyManager, whose start() waits - turning the main loop - for the
    desktop's own keybindings to be written, which is done on a thread of its own
    (HotkeyManager._write_desktop), so that a test can read how it went at once."""
    from assistant import hotkeys

    class Settled(hotkeys.HotkeyManager):
        def start(self):
            super().start()
            pump(lambda: self._desktop_job is None, 20)

    return Settled


class FakeSelection:
    """A Gtk.SelectionData answering TARGETS: `names`, or - none, nothing being copied -
    no data at all (length -1), whose get_targets PyGObject 3.58 cannot hand back
    without dying, and which is never to be asked (clipboard._named_targets)."""

    def __init__(self, names):
        self.names = list(names)

    def get_length(self):
        return 4 * len(self.names) if self.names else -1

    def get_targets(self):
        if not self.names:
            raise AssertionError("get_targets asked of an empty answer: PyGObject 3.58 "
                                 "dies there")
        return True, [type("Atom", (), {"name": lambda _s, n=n: n})()
                      for n in self.names]


class FakeBoard:
    """A Gtk.Clipboard of a test's own, answering at once the requests the app makes of
    one (clipboard._request): its text, its picture, and the targets that say what it
    holds. GTK's wait_for_* are not asked: they waited 30 s for an owner that did not
    answer."""

    def __init__(self, text=None, image=False, uris=False, pixbuf=None, answers=True):
        self.text, self.image, self.uris, self.pixbuf = text, image, uris, pixbuf
        self.answers = answers          # False: an owner that never answers
        self.asked = []

    def targets(self):
        names = []
        if self.text:
            names += ["UTF8_STRING", "text/plain"]
        if self.image or self.pixbuf is not None:
            names.append("image/png")
        if self.uris:
            names.append("text/uri-list")
        return names

    def _answer(self, what, callback, value, data):
        self.asked.append(what)
        if self.answers:
            callback(self, value, *data)

    def request_text(self, callback, *data):
        self._answer("text", callback, self.text, data)

    def request_image(self, callback, *data):
        self._answer("image", callback, self.pixbuf, data)

    def request_contents(self, target, callback, *data):
        """TARGETS, the only contents the app asks for: answered as GTK answers, with a
        Gtk.SelectionData - one with no data at all when nothing is held (FakeSelection)."""
        name = target.name() if hasattr(target, "name") else str(target)
        if name != "TARGETS":
            raise AssertionError(f"contents asked for as {name}")
        self._answer("targets", callback, FakeSelection(self.targets()), data)

    def request_targets(self, callback, *data):
        raise AssertionError("request_targets is not asked: PyGObject 3.58 dies on its "
                             "answer when nothing is copied (clipboard._named_targets)")

    def wait_for_text(self):
        raise AssertionError("GTK's wait_for_text is not asked")

    wait_for_image = wait_is_image_available = wait_is_uris_available = \
        wait_is_text_available = wait_for_text


def redirecting_server(test, location="https://elsewhere.example/next"):
    """A server on this machine answering every POST with a 307 to `location`, a
    plaintext stream after it, marked as Private Mode: what a relay that redirects a
    sealed request might send. Each request's body is read whole first, so the answer is
    never cut off by a reset. Returns its address and the headers of each request, as it
    got them; stopped when `test` ends."""
    import http.server
    import threading

    seen = []

    class Redirecting(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append({name.lower(): value for name, value in self.headers.items()})
            if self.headers.get("Content-Length"):
                self.rfile.read(int(self.headers["Content-Length"]))
            else:                                   # chunked: EHBP streams its frames
                while True:
                    size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                    if not size:
                        self.rfile.readline()
                        break
                    self.rfile.read(size)
                    self.rfile.readline()
            body = (b'data: {"choices":[{"delta":{"content":"the plaintext"}}]}\n\n'
                    b"data: [DONE]\n\n")
            self.send_response(307)
            self.send_header("Location", location)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("x-nanogpt-private-mode", "tinfoil")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirecting)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions", seen
