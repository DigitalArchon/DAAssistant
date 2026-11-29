"""Where the API key is kept: the desktop's keyring, never config.json.

On Linux that is the Secret Service - GNOME Keyring, or KWallet on Plasma - reached
through the `keyring` package. The key is encrypted at rest there and unlocked with the
login session, where a file in ~/.config is readable by anything running as the user
and travels with every backup of the home folder.

With no keyring to hand (none installed, or none unlocked), a key typed into Settings
is used until the app quits and not stored anywhere; problem() says why, for Settings
and Diagnostics to show.

A keyring that is locked asks for its password, and waits for the answer - for good
when there is nobody there to give it: no prompt shown (an autologin session, a desktop
whose keyring is not its own), or a prompt nobody sees. The app read its keys that way
at every start, before the tray icon was there, and with no limit. So the keyring is
asked on a thread of its own, one call at a time, and a call it has not answered in
ANSWER_SECONDS fails as a locked keyring does (NotAnswering): the app goes on without
the keys kept there. While a call that went unanswered is still waiting, the calls after
it fail at once rather than wait behind it; once the keyring answers - its password
given - it is asked again as before, and whoever asked (when_answering) is told, to read
the keys then. A call given up before it started is never made late. The same rule as
DA Media Browser's creds.py (Nov 2026).
"""

import queue
import threading

SERVICE = "da-assistant"

# How long a call to the keyring is waited for.
ANSWER_SECONDS = 2.0


class KeychainError(Exception):
    pass


class NotAnswering(KeychainError):
    """The keyring did not answer in time."""

    def __init__(self):
        super().__init__(f"The keyring did not answer in {ANSWER_SECONDS:g} seconds: it "
                         f"may be locked, waiting for its password.")


class _Call:
    def __init__(self, fn, args):
        self.fn, self.args = fn, args
        self.done = threading.Event()
        self.value = self.error = None
        self.given_up = False


_calls = queue.Queue()
_lock = threading.Lock()
_asker = None
_current = None
_answering = []             # callbacks for when a call given up is answered after all


def _ask_the_keyring():
    global _current
    while True:
        call = _calls.get()
        with _lock:
            if call.given_up:
                continue        # its caller has gone on without it: not done late
            _current = call
        try:
            call.value = call.fn(*call.args)
        except BaseException as error:  # noqa: BLE001 - handed to the caller
            call.error = error
        with _lock:
            _current = None
            late = call.given_up
            waiting = list(_answering) if late else []
        call.done.set()
        for callback in waiting:
            try:
                callback()
            except Exception as e:  # noqa: BLE001 - a caller's own: never this thread's end
                print(f"[keychain] {e!r}")


def _call(fn, *args):
    """fn(*args) on the keyring's own thread; NotAnswering if it has not answered in
    ANSWER_SECONDS, or a call before it is still waiting."""
    global _asker
    call = _Call(fn, args)
    with _lock:
        if _current is not None and _current.given_up:
            raise NotAnswering()
        if _asker is None or not _asker.is_alive():
            _asker = threading.Thread(target=_ask_the_keyring, daemon=True,
                                      name="da-assistant-keyring")
            _asker.start()
        _calls.put(call)
    if not call.done.wait(ANSWER_SECONDS):
        with _lock:
            call.given_up = True
        if not call.done.is_set():
            raise NotAnswering()
    if call.error is not None:
        raise call.error
    return call.value


def waiting():
    """Whether a call the keyring did not answer in time is waiting for it still."""
    with _lock:
        return _current is not None and _current.given_up


def when_answering(callback):
    """callback(), on the keyring's own thread, each time a call that was given up gets
    its answer after all: the keyring answers again (its password given), and what
    could not be read from it can be read now."""
    with _lock:
        _answering.append(callback)


def _backend():
    import keyring
    return keyring.get_keyring()


def _get(name):
    import keyring
    return keyring.get_password(SERVICE, name)


def _set(name, value):
    import keyring
    keyring.set_password(SERVICE, name, value)


def _delete(name):
    import keyring
    from keyring.errors import PasswordDeleteError
    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        pass                                # nothing stored: already as asked


class SystemKeychain:
    """The desktop's keyring. Every failure comes back as KeychainError: a locked
    keyring, a refused unlock prompt, a missing D-Bus and a keyring that does not answer
    (NotAnswering) all mean the same here. Each call is asked as _call asks it."""

    def problem(self):
        """Why secrets cannot be stored, or None when they can."""
        try:
            backend = _call(_backend)
        except NotAnswering as e:
            return str(e)
        except Exception as e:  # noqa: BLE001 - an import error, a broken backend: said
            return f"No keyring available: {e}"
        if getattr(backend, "priority", 0) < 1:
            return ("No secure keyring available. Install and unlock a Secret Service "
                    "provider such as GNOME Keyring or KWallet.")
        return None

    def describe(self):
        """For Diagnostics: the keyring in use, or why there is none."""
        problem = self.problem()
        if problem:
            return problem
        try:
            backend = _call(_backend)
        except Exception as e:  # noqa: BLE001 - said, as problem() says it
            return f"No keyring available: {e}"
        names = [getattr(b, "name", type(b).__name__)
                 for b in getattr(backend, "backends", [backend])]
        return ", ".join(names)

    def waiting(self):
        return waiting()

    def get(self, name):
        try:
            return _call(_get, name)
        except NotAnswering:
            raise
        except Exception as e:
            raise KeychainError(f"Could not read the keyring: {e}") from e

    def set(self, name, value):
        problem = self.problem()
        if problem:
            raise NotAnswering() if waiting() else KeychainError(problem)
        try:
            _call(_set, name, value)
        except NotAnswering:
            raise
        except Exception as e:
            raise KeychainError(f"Could not write to the keyring: {e}") from e

    def delete(self, name):
        try:
            _call(_delete, name)
        except NotAnswering:
            raise
        except Exception as e:
            raise KeychainError(f"Could not write to the keyring: {e}") from e


class MemoryKeychain:
    """Secrets for this process only. What a Config with a file of its own uses, so
    that one made for a test or a second profile never touches the user's keyring."""

    def __init__(self):
        self.secrets = {}

    def problem(self):
        return None

    def describe(self):
        return "memory only (a config with its own file)"

    def waiting(self):
        return False

    def get(self, name):
        return self.secrets.get(name)

    def set(self, name, value):
        self.secrets[name] = value

    def delete(self, name):
        self.secrets.pop(name, None)
