"""DA Notesnook Unofficial, asked for what this app does with the user's notes: save one,
look some up, show one.

Notesnook (DA's fork of it, https://github.com/DigitalArchon/notesnook-versioningsync)
has a local socket that only this user can open; nothing here goes over a network. The
user adds this app in Notesnook's settings (DA Config, AI tools), says there which notes
it may read and where it may save, and pastes the key it is given into this app. The
socket speaks a line of JSON a message (MCP's tools/call), once the first line, the key,
has been answered "ok".

Notesnook can be closed, locked, busy with a large sync, or stopped. So every call has a
limit, looks at `cancel` several times a second, and fails with words for the user
(NotesError). None may be made on the main loop.

Nothing but the standard library is used: DA Assistant and DA Toolkit can have the same
file.
"""

import json
import os
import socket
import stat
import struct
import subprocess
import threading
import time

CONNECT_SECONDS = 3         # to connect, and for the key to be answered
ANSWER_SECONDS = 20         # a search, a note opened
SAVE_SECONDS = 90           # pictures to encrypt; or a question the user has to answer
START_SECONDS = 120         # Notesnook started: with its lock, the user has to type too

# Notesnook's own limit on a message, and what an answer of notes can come to.
MOST_SENT = 64 * 1024 * 1024
MOST_RECEIVED = 32 * 1024 * 1024
PICTURE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
LARGEST_PICTURE = 10 * 1024 * 1024

NOT_READY = -32001          # Notesnook's code for: locked, or still starting
_LOOK_AGAIN = 0.2           # how often `cancel` is looked at


class NotesError(RuntimeError):
    """What went wrong, in words for the user."""


class NotRunning(NotesError):
    """Nothing answers there: Notesnook is closed, or its local access is off."""

    def __init__(self):
        super().__init__("Notesnook isn't running, or its local access for AI tools is "
                         "off (Notesnook's settings, DA Config)")


class NotReady(NotesError):
    """Notesnook is locked, or has only just been started."""


class WrongKey(NotesError):
    """Notesnook doesn't know the key, or it is one for an AI tool."""


class Cancelled(NotesError):
    def __init__(self):
        super().__init__("Stopped")


def socket_path():
    """Where Notesnook listens: always there, so there is nothing to set but the key."""
    base = os.environ.get("XDG_RUNTIME_DIR") or os.path.join(
        os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
        "Notesnook DA")
    return os.path.join(base, "notesnook-da", "mcp.sock")


def launcher():
    """The command Notesnook leaves for programs that work with it, which starts it, or
    None: it is there once local access was turned on."""
    path = os.path.expanduser("~/.local/bin/notesnook-da-mcp")
    return path if os.access(path, os.X_OK) else None


def start(env=None):
    """Start Notesnook, as the user would: it goes on when this app ends. `env`: the
    environment for a program of the user's. NotRunning if there is no telling how."""
    command = launcher()
    if command is None:
        raise NotRunning()
    try:
        started = subprocess.Popen([command, "--open"], env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True, cwd=os.path.expanduser("~"))
    except OSError as e:
        raise NotesError(f"Notesnook could not be started: {e.strerror or e}") from e
    # Its end taken note of whenever it comes, so that nothing of it is left behind.
    threading.Thread(target=started.wait, daemon=True, name="notesnook").start()


class Notesnook:
    def __init__(self, key, path=None):
        self._key = (key or "").strip()
        self._path = path or socket_path()

    # ---- what can be asked --------------------------------------------------

    def connection(self, cancel=None):
        """What this app may do: {isSignedIn, canTurnSyncOff, asksFirst,
        canSaveAnywhere, notebooks: [{id, title}], notebook: the id of the one notes go
        to if none is named, notes: how many it can read}."""
        return self._ask("connection", {}, ANSWER_SECONDS, cancel)

    def ready(self, say, cancel=None, env=None, seconds=START_SECONDS):
        """connection(), with Notesnook started first if it isn't running, and waited for
        until it can answer: it may have to be unlocked. say(words) is told of the wait.
        `env`: the environment for a program of the user's."""
        deadline = time.monotonic() + seconds
        started = waiting = False
        while True:
            try:
                return self.connection(cancel)
            except NotRunning:
                if time.monotonic() >= deadline:
                    raise
                if not started:
                    start(env)              # NotRunning, if there is no telling how
                    started = True
                    say("Starting Notesnook…")
            except NotReady:
                if time.monotonic() >= deadline:
                    raise
                if not waiting:
                    waiting = True
                    say("Waiting for Notesnook: unlock it if it asks…")
            _pause(0.5, cancel)

    def find(self, queries, limit=20, characters=50_000, without_tags=(), cancel=None):
        """The notes that fit the `queries` best: {notes: [{id, title, notebooks, tags,
        dateEdited (ms), queries: which of them found it, markdown, isCut}], total}.
        Notesnook looks for notes with every word of a query in them, parts of words
        too; with OR between them, for any."""
        return self._ask("find_notes", {
            "queries": list(queries), "limit": limit, "characters": characters,
            "exceptTags": list(without_tags)}, ANSWER_SECONDS, cancel)

    def save(self, title, markdown, pictures=(), notebook=None, tags=(), sync=True,
             replaces=None, cancel=None):
        """Save a note, all of it or nothing: {id, version, hasReplaced, title,
        notebooks}. `pictures`: [{name, mime, data: base64}], each put where the Markdown
        has ![...](name). `replaces`: what an earlier save returned. That note is replaced
        if the user hasn't changed it since; if they have, a new one is made."""
        pictures = list(pictures)
        for picture in pictures:
            if len(picture["data"]) * 3 // 4 > LARGEST_PICTURE:
                raise NotesError(f"The picture {picture['name']} is larger than "
                                 f"{LARGEST_PICTURE // (1024 * 1024)} MB")
        given = {"title": title, "markdown": markdown, "tags": list(tags),
                 "sync": bool(sync)}
        if pictures:
            given["pictures"] = pictures
        if notebook:
            given["notebook"] = notebook
        if replaces:
            given["replaces"] = {"id": replaces["id"], "version": replaces["version"]}
        return self._ask("save_note", given, SAVE_SECONDS, cancel)

    def open(self, note_id, cancel=None):
        """Show a note in Notesnook's window."""
        return self._ask("open_note", {"id": note_id}, ANSWER_SECONDS, cancel)

    # ---- how it is asked ----------------------------------------------------

    def _ask(self, name, arguments, seconds, cancel):
        # Half a character, which a model's reply can have, can't be written as UTF-8.
        text = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}},
                          ensure_ascii=False).encode("utf-8", "replace") + b"\n"
        if len(text) > MOST_SENT:
            raise NotesError(f"This is {len(text) // (1024 * 1024)} MB with its pictures; "
                             f"Notesnook takes {MOST_SENT // (1024 * 1024)} MB at a time")
        with self._connect() as connection:
            line = _Line(connection, cancel)
            line.send(self._key.encode("utf-8", "replace") + b"\n", CONNECT_SECONDS)
            if line.receive(CONNECT_SECONDS) != b"ok":
                raise WrongKey("Notesnook doesn't know this key. Add this app again in its "
                               "settings (DA Config, AI tools), and paste the new key here")
            deadline = time.monotonic() + seconds
            line.send(text, seconds)
            answer = line.receive(max(0.1, deadline - time.monotonic()), seconds)
        try:
            answer = json.loads(answer)
            error, result = answer.get("error"), answer.get("result") or {}
            if error:
                failure = NotReady if error.get("code") == NOT_READY else NotesError
                raise failure(str(error.get("message") or "Notesnook reported a fault"))
            said = " ".join(str(part.get("text", "")) for part in result.get("content", ()))
            data = result.get("structuredContent")
        except (ValueError, AttributeError, TypeError, RecursionError) as e:
            raise NotesError("Notesnook gave an answer that can't be read") from e
        if result.get("isError"):
            if said.startswith("There is no tool"):
                raise WrongKey("That key is one for an AI tool. In Notesnook's settings (DA "
                               "Config, AI tools), add a tool and choose this app from the "
                               "list")
            raise NotesError(said or "Notesnook refused")
        if not isinstance(data, dict):
            raise WrongKey("That key is one for an AI tool. In Notesnook's settings (DA "
                           "Config, AI tools), add a tool and choose this app from the list")
        return data

    def _connect(self):
        try:
            if not stat.S_ISSOCK(os.stat(self._path).st_mode):
                raise NotRunning()
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except OSError as e:
            raise NotRunning() from e
        try:
            connection.settimeout(CONNECT_SECONDS)
            connection.connect(self._path)
            # The key goes to a program of this user's, and to no other's.
            owner = struct.unpack("3i", connection.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]
            if owner != os.getuid():
                raise NotRunning()
        except (BlockingIOError, TimeoutError) as e:
            connection.close()
            raise _late(CONNECT_SECONDS) from e
        except OSError as e:
            connection.close()
            raise NotRunning() from e
        except NotRunning:
            connection.close()
            raise
        return connection


class _Line:
    """A connection, read and written a line at a time, within a time."""

    def __init__(self, connection, cancel):
        self._connection, self._cancel = connection, cancel
        connection.settimeout(_LOOK_AGAIN)

    def _turn(self, deadline, seconds):
        if self._cancel is not None and self._cancel.is_set():
            raise Cancelled()
        if time.monotonic() >= deadline:
            raise _late(seconds)

    def send(self, data, seconds):
        deadline = time.monotonic() + seconds
        view = memoryview(data)
        while view:
            self._turn(deadline, seconds)
            try:
                view = view[self._connection.send(view[:1024 * 1024]):]
            except TimeoutError:
                continue
            except OSError as e:
                raise _gone() from e

    def receive(self, seconds, said=None):
        """The next line, without its end."""
        deadline = time.monotonic() + seconds
        parts, length = [], 0
        while True:
            self._turn(deadline, said or seconds)
            try:
                data = self._connection.recv(1024 * 1024)
            except TimeoutError:
                continue
            except OSError as e:
                raise _gone() from e
            if not data:
                raise _gone()
            parts.append(data)
            length += len(data)
            # one line for each thing asked, so this ends it
            if data.endswith(b"\n"):
                return b"".join(parts)[:-1].strip()
            if length > MOST_RECEIVED:
                raise NotesError("Notesnook's answer is too large")


def _pause(seconds, cancel):
    if cancel is None:
        time.sleep(seconds)
    elif cancel.wait(seconds):
        raise Cancelled()


def _late(seconds):
    return NotesError(f"Notesnook did not answer in {seconds:g} seconds")


def _gone():
    return NotesError("Notesnook closed the connection")
