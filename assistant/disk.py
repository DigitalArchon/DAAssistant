"""Whether a folder is on a network share, and whether it answers - asked so that nothing
waits on a share that has gone.

The user's own files - the dictionaries folder, the encyclopedia DVD's copy, a picture
to attach, the folder a chat is saved to - may be on a network share, and a share whose
server has gone does not say so: whatever looks at it waits, for good, and a thread that
waits there cannot be ended. A share that is there answers in a fraction of a second; one
that has not answered in SHARE_SECONDS is taken to be gone.

Which mount a path is on is read from /proc/self/mountinfo, which the kernel answers
itself: it never waits on a share. A path on a network share (SMB, NFS, or FUSE: gvfs,
sshfs, rclone, kio-fuse) is asked whether it is there by a Python of its own, which is
ended if it does not answer in time. The same rule as DA Media Browser's disk.py
(Nov 2026).
"""

import json
import os
import subprocess
import sys

from . import procs

# How long a network share is given to answer before it is taken to be gone.
SHARE_SECONDS = 10.0
# How long a remembered folder on a network share is given before a file chooser starts
# somewhere else: the chooser looks at its start folder as it opens, on the main loop.
START_SECONDS = 1.0

# Filesystems that reach over the network, or through a program (FUSE) that may: a look
# at them can wait. fuseblk is a local disk through FUSE (NTFS).
_REMOTE = {"cifs", "smb3", "smbfs", "nfs", "nfs4", "9p", "ceph", "glusterfs", "afs",
           "davfs", "ncpfs", "autofs", "fuse", "sshfs"}

# The question asked of a path on a share, in a process of its own. A stat - isdir,
# exists - and a folder's listing can be answered from the client's cache for a while
# once the server has gone (NFS's attribute cache, SMB's leases): a lookup a few seconds
# after a cut was told the folder answered, then waited in open() on a dictionary's
# file (seen live, CIFS). statvfs is never answered from the cache - NFS asks the server
# (FSSTAT), SMB too (QUERY_INFO) - and so waits while it has gone: it is asked as well,
# of the path or, where that is not there, of the folder it would be in. A refusal is an
# answer; only no answer at all is a share gone.
_ASK = """\
import json, os, sys
path = sys.argv[1]
found = [os.path.isdir(path), os.path.isdir(os.path.dirname(path)), os.path.exists(path)]
for where in (path, os.path.dirname(path)):
    try:
        os.statvfs(where)
        break
    except OSError:
        pass
print(json.dumps(found))
"""


class ShareGone(OSError):
    """A path on a network share did not answer in time."""

    def __init__(self, path, seconds=SHARE_SECONDS):
        super().__init__(f"{path} did not answer in {seconds:g} seconds: it is on a "
                         f"network share, which may have gone")
        self.path = path


def _unescape(field):
    # mountinfo writes a space, tab, newline and backslash as octal escapes.
    return (field.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n")
            .replace("\\134", "\\"))


def _mounts(text):
    """(mount point, filesystem type) for each line of a mountinfo."""
    found = []
    for line in text.splitlines():
        fields = line.split(" ")
        try:
            dash = fields.index("-")
        except ValueError:
            continue
        if len(fields) > dash + 1 and len(fields) > 4:
            found.append((_unescape(fields[4]), fields[dash + 1]))
    return found


def remote(path, mountinfo=None):
    """Whether `path` is on a network share (or a FUSE one): by the mount it is under,
    read from the kernel's table, never from the disk."""
    if not path:
        return False
    if mountinfo is None:
        try:
            with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
                mountinfo = f.read()
        except OSError:
            return False
    path = os.path.normpath(os.path.abspath(os.path.expanduser(str(path))))
    best, kind = "", ""
    for point, fstype in _mounts(mountinfo):
        if (path == point or path.startswith(point.rstrip("/") + "/")) \
                and len(point) >= len(best):
            best, kind = point, fstype
    family = kind.split(".", 1)[0]
    return kind != "fuseblk" and (kind in _REMOTE or family in _REMOTE)


def ask(path, timeout):
    """(whether `path` is a folder, whether its parent is, whether it is there at all),
    asked without waiting on the share in this process; None when it did not answer in
    `timeout` seconds."""
    try:
        done = procs.run([sys.executable, "-I", "-S", "-X", "utf8", "-c", _ASK,
                          str(path)], capture_output=True, text=True, timeout=timeout,
                         stdin=subprocess.DEVNULL, env={})
        is_dir, parent_is_dir, there = json.loads(done.stdout)
        return bool(is_dir), bool(parent_is_dir), bool(there)
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return None


def answers(path, timeout=SHARE_SECONDS):
    """Raise ShareGone if `path` is on a network share that does not answer in
    `timeout` seconds; a path on a local disk is not asked. Called before a worker
    reads there, so that a share that has gone costs it nothing it cannot get back
    from: the question is asked in a process that can be ended."""
    if path and remote(path) and ask(path, timeout) is None:
        raise ShareGone(path, timeout)


def start_folder(folder):
    """Where a file chooser that would start in `folder` starts. The chooser looks at its
    start folder as it opens, on the main loop: one on a share that has gone - a folder
    remembered from before - would freeze the app. So one on a network share is asked
    first (ask), and if it does not answer in START_SECONDS, or is not a folder, the
    chooser starts in the home folder instead; "" for one that is not given. A folder on
    a local disk is only looked at."""
    folder = os.path.expanduser(str(folder or ""))
    if not folder:
        return ""
    if not remote(folder):
        return folder if os.path.isdir(folder) else ""
    found = ask(folder, START_SECONDS)
    if found is None or not found[0]:
        return os.path.expanduser("~")
    return folder
