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

A locked keyring is asked to unlock only for something the user did (users_own: an
action that needs a key, Settings saved). Its unlock prompt is the desktop keyring's,
not the app's: it stays up after the app has gone on without it, and after the app has
quit, and each call that asks while the keyring is locked queues another. Until Nov
2026 every start read the keys and raised one (KDE Wallet showed them one after another,
14 after 12 starts of another DA app). Nor can a prompt be taken back: Prompt.Dismiss
leaves KDE's dialog up, and closes GNOME Keyring 50's by bringing its whole daemon down
(seen live, Nov 2026). So whether the keyring is locked is found first, without
unlocking it (the collection's Locked property, which raises no prompt), and a call
that may not unlock it fails at once (Locked): the start says the keyring is locked
instead. While one prompt waits for its password, the calls after it fail at once
(Unlocking): never a second.
"""

import contextlib
import contextvars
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


class Unlocking(NotAnswering):
    """The keyring is locked, and its prompt for the password (raised by something the
    user did) has not been answered yet."""

    def __init__(self):
        KeychainError.__init__(self, "The keyring is locked and asks for its password: "
                                     "unlock it, then try again.")


class Locked(KeychainError):
    """The keyring is locked, and nothing the user did needed it unlocked: it was not
    asked to (no prompt), and nothing was read, stored or removed."""

    def __init__(self):
        super().__init__("The keyring is locked, so the API keys kept in it cannot be "
                         "read until it is unlocked.")


# Set while something the user did is being done (users_own): a locked keyring may be
# asked to unlock then.
_users_own = contextvars.ContextVar("da_assistant_users_own", default=False)


@contextlib.contextmanager
def users_own():
    """What is done inside is something the user did that needs the keyring (an action
    that needs a key, Settings saved): a locked keyring is asked to unlock, raising its
    prompt for the password, once. Outside it (the start), never."""
    token = _users_own.set(True)
    try:
        yield
    finally:
        _users_own.reset(token)


class _Call:
    def __init__(self, fn, args):
        self.fn, self.args = fn, args
        self.done = threading.Event()
        self.value = self.error = None
        self.given_up = False
        self.unlocking = False          # it found the keyring locked, asked it to unlock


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
            raise _unanswered(_current)
        if _asker is None or not _asker.is_alive():
            _asker = threading.Thread(target=_ask_the_keyring, daemon=True,
                                      name="da-assistant-keyring")
            _asker.start()
        _calls.put(call)
    if not call.done.wait(ANSWER_SECONDS):
        with _lock:
            call.given_up = True
        if not call.done.is_set():
            raise _unanswered(call)
    if call.error is not None:
        raise call.error
    return call.value


def _unanswered(call):
    return Unlocking() if call.unlocking else NotAnswering()


# What the Secret Service collection the keys are kept in was found to be (_state).
OPEN, LOCKED, NONE, UNKNOWN = "open", "locked", "none", "unknown"
DEFAULT_COLLECTION = "/org/freedesktop/secrets/aliases/default"
# keyring's backends that keep secrets in a Secret Service collection (KWallet's: the
# same wallet, which KDE's ksecretd serves as one)
_SECRET_SERVICE = ("keyring.backends.SecretService", "keyring.backends.libsecret",
                   "keyring.backends.kwallet")


def _collection_of(backend):
    """The Secret Service collection `backend` keeps secrets in (a chain of backends:
    the first of them that does), or None for one that keeps none there."""
    for one in getattr(backend, "backends", None) or [backend]:
        if type(one).__module__ in _SECRET_SERVICE:
            return getattr(one, "preferred_collection", None) or DEFAULT_COLLECTION
    return None


def _state(backend):
    """Whether the collection `backend` keeps secrets in is OPEN or LOCKED, or NONE when
    there is none (keyring would make one, asking for a password for it), found without
    unlocking it: its Locked property, which neither KDE Wallet nor GNOME Keyring raises
    a prompt for. UNKNOWN for a backend that keeps nothing in the Secret Service, or one
    that cannot be asked: its own call says why."""
    path = _collection_of(backend)
    if path is None:
        return UNKNOWN
    try:
        import secretstorage
        from secretstorage.exceptions import ItemNotFoundException
    except ImportError:
        return UNKNOWN
    try:
        bus = secretstorage.dbus_init()
    except Exception:  # noqa: BLE001 - no session bus: the backend's call says so
        return UNKNOWN
    try:
        return LOCKED if secretstorage.Collection(bus, path).is_locked() else OPEN
    except ItemNotFoundException:
        return NONE
    except Exception:  # noqa: BLE001 - not answering: the backend's call says so
        return UNKNOWN
    finally:
        bus.close()


_seen = [UNKNOWN]                   # what _state last found


def _may_ask(unlock, making=False):
    """On the keyring's thread, before a call that would unlock a locked keyring: what
    its collection was found to be. Raises Locked when it is locked (or, `making` an
    entry, not there yet: making one asks for a password too) and the call may not
    unlock it; marks the call as unlocking when it may."""
    state = _seen[0] = _state(_backend())
    if state == LOCKED or (state == NONE and making):
        if not unlock:
            raise Locked()
        with _lock:
            if _current is not None:
                _current.unlocking = True
    return state


def found_locked():
    """Whether the keyring was locked when last looked at, or asks for its password now
    (asks nothing)."""
    with _lock:
        if _current is not None and _current.unlocking:
            return True
    return _seen[0] == LOCKED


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


def _get(name, unlock=False):
    import keyring
    if _may_ask(unlock) == NONE:
        return None                         # nowhere anything is kept yet: none is made
    return keyring.get_password(SERVICE, name)


def _set(name, value, unlock=False):
    import keyring
    _may_ask(unlock, making=True)
    keyring.set_password(SERVICE, name, value)


def _delete(name, unlock=False):
    import keyring
    from keyring.errors import PasswordDeleteError
    if _may_ask(unlock) == NONE:
        return                              # nowhere anything is kept yet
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

    def locked(self):
        return found_locked()

    def get(self, name):
        try:
            return _call(_get, name, _users_own.get())
        except (NotAnswering, Locked):
            raise
        except Exception as e:
            raise KeychainError(f"Could not read the keyring: {e}") from e

    def set(self, name, value):
        problem = self.problem()
        if problem:
            raise _unanswered(_current or _Call(None, ())) if waiting() else KeychainError(problem)
        try:
            _call(_set, name, value, _users_own.get())
        except (NotAnswering, Locked):
            raise
        except Exception as e:
            raise KeychainError(f"Could not write to the keyring: {e}") from e

    def delete(self, name):
        try:
            _call(_delete, name, _users_own.get())
        except (NotAnswering, Locked):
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

    def locked(self):
        return False

    def get(self, name):
        return self.secrets.get(name)

    def set(self, name, value):
        self.secrets[name] = value

    def delete(self, name):
        self.secrets.pop(name, None)
