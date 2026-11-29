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


class Late(Exception):
    """The work did not answer in its time; what it does later is let go of."""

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


def run(work, done, failed=None, seconds=SHARE_SECONDS, what="", name="da-assistant"):
    """work() on a thread of its own; then, on the main loop, done(its result), or
    failed(the exception it raised) - Late(seconds) when it has not answered in
    `seconds` (None: no limit, for work the user can stop instead). Only one of them
    is called, once, and nothing after a Job.cancel(). `failed` None: a failure is
    passed over (late included)."""
    job = Job()

    def hand(callback, value):
        if job._finish() and callback is not None:
            callback(value)
        return False

    def thread():
        try:
            result = work()
        except BaseException as e:  # handed to the main loop, whatever it is
            GLib.idle_add(hand, failed, e)
        else:
            GLib.idle_add(hand, done, result)

    if seconds is not None:
        def too_late():
            job._timer = None
            hand(failed, Late(seconds, what))
            return False
        job._timer = GLib.timeout_add(int(seconds * 1000), too_late)
    threading.Thread(target=thread, daemon=True, name=name).start()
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
        except BaseException as e:  # handed back to the caller
            failure.append(e)
        finally:
            finished.set()

    threading.Thread(target=thread, daemon=True, name="da-assistant-wait").start()
    if not finished.wait(seconds):
        raise Late(seconds, what)
    if failure:
        raise failure[0]
    return result[0]
