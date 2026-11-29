"""Programs the app runs (gdbus, gsettings, hyprctl, the clipboard readers, the
screenshot tools), ended when they take too long - and not waited for after.

subprocess.run's timeout kills the program, then waits for it to go, with no limit. A
program waiting on something that has gone - a network share whose server is gone, a
D-Bus service stuck - may not end at once even when killed, so a "timeout of 5 seconds"
could become a wait for good, on the main loop. Here a program killed is given
END_SECONDS to go; one that has not gone by then is left to go when it can, its output
let go of, and the caller carries on. The same rule as DA Media Browser's procs.py
(Nov 2026).
"""

import subprocess
import threading

# How long a program killed is waited for before it is left to it.
END_SECONDS = 2.0


def end(proc, close=True):
    """Kill `proc`, and wait for it to go - END_SECONDS at most. Its pipes are closed,
    unless `close` is False: a pipe another thread is still reading cannot be closed
    until that read ends, which is what is not waited for."""
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(END_SECONDS)
    except subprocess.TimeoutExpired:
        pass        # Popen reaps it when it does go
    for stream in (proc.stdin, proc.stdout, proc.stderr) if close else ():
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def run(args, *, timeout, input=None, capture_output=False, stdin=None, stdout=None,
        stderr=None, text=False, env=None, check=False, started=None):
    """As subprocess.run, for the arguments the app uses: a program that takes longer
    than `timeout` is ended (see `end`) and TimeoutExpired raised. `started`, when
    given, is called with the Popen as soon as it runs - for a caller that may want to
    end it sooner (a capture let go of)."""
    if capture_output:
        stdout = stderr = subprocess.PIPE
    if input is not None:
        stdin = subprocess.PIPE
    proc = subprocess.Popen(args, stdin=stdin, stdout=stdout, stderr=stderr, text=text,
                            env=env)
    if started is not None:
        started(proc)
    try:
        out, err = _communicate(proc, input, timeout)
    except BaseException:
        end(proc)
        raise
    done = subprocess.CompletedProcess(args, proc.returncode, out, err)
    if check:
        done.check_returncode()
    return done


def _communicate(proc, input, timeout):
    """proc.communicate(input, timeout), and once the program has gone, its pipes read
    for END_SECONDS more at most: a program it started that kept them open (a daemon
    left behind) must not hold the caller until it too has gone."""
    try:
        return proc.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        if proc.poll() is None:
            raise
    # Gone, its pipes still open: what they had is not waited for any longer.
    try:
        return proc.communicate(timeout=END_SECONDS)
    except subprocess.TimeoutExpired as e:
        raise subprocess.TimeoutExpired(proc.args, timeout, e.output, e.stderr) from None


def kill_when(proc, cancel):
    """Kill `proc` as soon as `cancel` is set - not when the caller next reads its
    output: a program waiting on something that has gone prints nothing. Set the event
    returned once done with it."""
    finished = threading.Event()

    def watch():
        while not finished.wait(0.1):
            if cancel is not None and cancel.is_set():
                try:
                    proc.kill()
                except OSError:
                    pass
                return

    if cancel is not None:
        threading.Thread(target=watch, daemon=True, name="da-assistant-cancel").start()
    return finished
