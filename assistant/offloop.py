"""Work that may wait - on a network share, a keyring, a program - done off the main
loop, its answer handed back to it, and given up on once it has taken too long.

The main loop is what keeps every window of the app's answering: anything that can wait
there for something outside the app freezes all of them. So such work runs on a thread
of its own, and the main loop is told how it went. One that has not answered in its
time is let go of: the window is told it took too long (a share that has not answered
in ten seconds is taken to be gone, disk.SHARE_SECONDS), and whatever the thread brings
back later is not used. The thread itself cannot be ended - one waiting on a share that
has gone waits until the share comes back - so it is a daemon, which never keeps the
app from quitting.
"""

import threading

from gi.repository import GLib

from .disk import SHARE_SECONDS


class Late(TimeoutError):
    """The work did not answer in its time; what it does later is let go of.

    A TimeoutError, and so an OSError: what it says is what happened, and errors.describe
    says it as it is. As a plain Exception it was said as "something went wrong inside
    the app (Late); the details are in errors.log" - a share that had gone, said as the
    app's own fault, and pointed at a log that held nothing of it (seen live: the Look up
    window's bar, Settings' list of dictionaries, an encyclopedia article)."""

    def __init__(self, seconds, what=""):
        super().__init__((f"{what} " if what else "")
                         + f"did not answer in {seconds:g} seconds")
        self.seconds = seconds


class Job:
    """One piece of work under way (run): over once its answer, its failure or its
    lateness has been handed to the main loop, or it was let go of (cancel)."""

    def __init__(self):
        self._lock = threading.Lock()
        self.over = False
        self._timer = None
        self.ready = threading.Event()      # the work has come back

    def _finish(self):
        """True for the one caller that gets to say how it ended."""
        with self._lock:
            if self.over:
                return False
            self.over = True
        if self._timer is not None:
            GLib.source_remove(self._timer)
            self._timer = None
        return True

    def cancel(self):
        """Let it go: nothing more is said of it, whatever it brings."""
        with self._lock:
            self.over = True
        if self._timer is not None:
            GLib.source_remove(self._timer)
            self._timer = None


def run(work, done, failed=None, seconds=SHARE_SECONDS, what="", name="da-assistant",
        wait=0):
    """work() on a thread of its own; then, on the main loop, done(its result), or
    failed(the exception it raised) - Late(seconds) when it has not answered in
    `seconds` (None: no limit, for work the user can stop instead). Only one of them
    is called, once, and nothing after a Job.cancel(). `failed` None: a failure is
    passed over (late included).

    `wait`: seconds the caller - the main loop - waits for the work at most, a moment,
    before going on: work back by then is handed over at once, before run() returns, so
    that what is quick (a page from a local disk) is shown as it always was, and only
    what is not is shown once it comes."""
    job = Job()
    outcome = {}

    def hand():
        if not job._finish():
            return False
        if "error" in outcome:
            if failed is not None:
                failed(outcome["error"])
        else:
            done(outcome["result"])
        return False

    def thread():
        try:
            outcome["result"] = work()
        except BaseException as e:  # noqa: BLE001 - handed to the main loop, whatever it is
            outcome["error"] = e
        job.ready.set()
        GLib.idle_add(hand)

    if seconds is not None:
        def too_late():
            job._timer = None
            if job._finish() and failed is not None:
                failed(Late(seconds, what))
            return False
        job._timer = GLib.timeout_add(int(seconds * 1000), too_late)
    threading.Thread(target=thread, daemon=True, name=name).start()
    if wait and job.ready.wait(wait):
        hand()
    return job


def wait(work, seconds, what=""):
    """work() on a thread of its own, waited for `seconds` at most from the calling
    thread (never the main loop): what it returns or raises, or Late. For a worker that
    must not itself be stuck where the work may be."""
    finished = threading.Event()
    result, failure = [], []

    def thread():
        try:
            result.append(work())
        except BaseException as e:  # noqa: BLE001 - handed back to the caller
            failure.append(e)
        finally:
            finished.set()

    threading.Thread(target=thread, daemon=True, name="da-assistant-wait").start()
    if not finished.wait(seconds):
        raise Late(seconds, what)
    if failure:
        raise failure[0]
    return result[0]
