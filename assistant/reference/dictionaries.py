"""The user's dictionaries: found in a folder, indexed once, looked up together.

GoldenDict keeps an index file per dictionary; this keeps one SQLite database for all of
them, in ~/.cache/da-assistant. Each dictionary's rows are rebuilt only when one of its
files changes size or modification time, so the first lookup after pointing the app at
a folder is the slow one - about a second per hundred megabytes - and every lookup after
that is an indexed query.

Keys are folded the way GoldenDict folds them: case and diacritics do not matter, and
neither do punctuation and spacing, so "Cafe" finds "café", "email" finds "e-mail", and
"don’t", copied from a web page with its typographic apostrophe, finds "don't". The
marks that make another letter of the one they are on do matter: ガラス is not カラス,
nor мой мои.

A word no dictionary has is looked for as it may have been meant: an inflection by its
stem ("studies", study), and a misspelling by the headwords spelt or said nearly as it
is ("recieve", receive) - see spelling.py. Each headword is filed with its sound for
that.
"""

import os
import re
import sqlite3
import struct
import threading
import time
import unicodedata
import zlib
from contextlib import contextmanager

from .. import disk, errors, paths
from . import markup, spelling
from .dictzip import DictzipError
from .dsl import DSL, inside, spellings
from .files import is_file
from .stardict import StarDict

CACHE_DIR = paths.CACHE_DIR
INDEX_FILE = "dictionaries.sqlite"
# What a dictionary's own files make go wrong in indexing them, as they will again
# until they change: filed with them in the index, and not tried again before. Anything
# else - a disk full, a file that cannot be read just now - is remembered only until
# the app starts again.
THE_FILES_FAULT = (ValueError, LookupError, EOFError, OverflowError, struct.error,
                   zlib.error, DictzipError)
# Part of every dictionary's signature, so raised whenever the index is made
# differently - 3: keys without punctuation or spacing (fold); 4: with the marks that
# make another letter; 5: each headword with its sound (spelling.sound) - and each
# dictionary is then indexed again, once, at its next lookup. Raised too when a reader
# learns to read what it could not, so that the dictionaries filed as failed are tried
# again.
SCHEMA = 5

# Entries shown per dictionary for one word. A homograph-rich word ("set", "run") has a
# dozen in some dictionaries; past this many they are rarely the one wanted.
MAX_ENTRIES = 12
MAX_SUGGESTIONS = 24
# Spellings offered for a word no dictionary has: the nearest, best first.
MAX_SPELLINGS = 8
# The stems of a misspelt inflection looked for too ("recieved", by "recieve"), and how
# much farther what they find is than what the word itself finds.
SPELLING_STEMS = 3
STEM_PENALTY = 0.25
# The most host parameters one query is given: a word's variants are hundreds.
VARIANTS_PER_QUERY = 500
# The most keys one sound lookup brings back. Its sounds are those near the word's own,
# and a short one - one or two consonants - is the sound of thousands of keys.
SOUND_ROWS = 5000
# The most rows one key is read from in one dictionary, to choose those entries from: a
# real one files a few dozen under a key at most, a made one a million, each looked up.
MAX_ROWS = 100 * MAX_ENTRIES
# How long ago a folder must have changed for what was found in it to be kept (see
# Library._discover): a change within a moment of the last may leave it with the same
# modification time - kept to a tick of the clock, and on a FAT drive to two seconds.
SETTLED_NS = 2 * 10 ** 9
# How long a dictionary that could not be opened or indexed for a reason not its files'
# - a share gone for a moment, a disk full - is left before it is tried again. It was
# left for the rest of the run.
RETRY_SECONDS = 60
# How long a lookup waits for the dictionaries opened (a moment's work, unless the
# share they are on has gone), and for an index another window's lookup is building -
# which takes a quarter of a minute for 2 GB of dictionaries - before it says so. A
# lookup stopped (Stop, Escape) stops waiting at once.
READERS_SECONDS = disk.SHARE_SECONDS
INDEX_SECONDS = 300


class Stopped(Exception):
    """The lookup was stopped: nothing it found is wanted."""


class Busy(OSError):
    """The dictionaries are held by a lookup that has not finished."""


@contextmanager
def _holding(lock, cancel=None, seconds=READERS_SECONDS, busy="The dictionaries"):
    """`lock`, waited for `seconds` at most, and not at all once `cancel` is set (Stopped):
    no lookup waits behind another for good - one stuck reading a share that has gone
    held the lock that every lookup and every window's bar of dictionaries took."""
    deadline = time.monotonic() + seconds
    while not lock.acquire(timeout=0.25):
        if cancel is not None and cancel.is_set():
            raise Stopped()
        if time.monotonic() >= deadline:
            raise Busy(f"{busy} did not answer in {seconds:g} seconds: a lookup before "
                       f"this one has not finished")
    try:
        yield
    finally:
        lock.release()

# What text copied from a web page or a PDF has where a dictionary has the plain
# character: typographic apostrophes, quotation marks and dashes.
_TYPOGRAPHY = str.maketrans({**dict.fromkeys("’‘ʼ′´`", "'"),
                             **dict.fromkeys("“”„‟«»", '"'),
                             **dict.fromkeys("‐‑‒–—−", "-")})
# Letters that are not a letter and an accent, so NFKD leaves them whole, which readers
# and other dictionaries write as plain letters - "encyclopaedia" for "encyclopædia",
# "Lodz" for "Łódź". Lower case only: they are spelt out after case folding.
_LETTERS = {"æ": "ae", "œ": "oe", "ø": "o", "ł": "l", "đ": "d", "ħ": "h", "ı": "i",
            "þ": "th", "ð": "d"}
# What a key leaves out besides accents: punctuation, spacing, and the invisible
# formatting characters - a soft hyphen, a zero-width space - that copied text carries.
_IGNORED = {"Pc", "Pd", "Ps", "Pe", "Pi", "Pf", "Po", "Zs", "Zl", "Zp", "Cc", "Cf"}
# Typography that Unicode does not count as punctuation: the modifier letter
# apostrophe, the grave accent typed for one, the minus sign typed for a hyphen.
_IGNORED_TOO = set("ʼ`−")
# Marks that make another letter of the one they are on, so that a word is another
# word without them, though NFKD takes them off as it takes off an accent: the kana
# voicing marks - ガラス, glass, is not カラス, crow, nor ばか はか - and the breve on
# a Cyrillic letter - мой, my, is not мои, my in the plural; nor is Belarusian ў у.
# They stay in a key; every other mark goes, the breve on a Latin letter with them.
_VOICING = "\u3099\u309a"
_BREVE = "\u0306"
_KEPT_MARKS = set(_VOICING + _BREVE)
_LATIN_BREVE = re.compile(f"(?<![\u0400-\u052f]){_BREVE}")
# The iota subscript. A mark, but one that casefold() makes a letter of: ᾳ was "αι".
_YPOGEGRAMMENI = "\u0345"


class _MarkTable(dict):
    """str.translate's table taking every mark off but _KEPT_MARKS."""

    def __missing__(self, code):
        char = chr(code)
        value = None if unicodedata.combining(char) and char not in _KEPT_MARKS else code
        self[code] = value
        return value


_MARKS = _MarkTable()


class _KeyTable(dict):
    """str.translate's table for fold, filled in as characters are first met - Unicode
    has a million of them, and a key is made of every headword in every dictionary.
    One of _LETTERS becomes its plain letters; an accent, a punctuation mark, a space
    or a formatting character goes; anything else - the letters and digits of every
    script, the marks _bare() leaves on, and symbols, which GoldenDict keeps too ("C++")
    - stays as it is."""

    def __missing__(self, code):
        char = chr(code)
        if char in _LETTERS:
            value = _LETTERS[char]
        elif char in _KEPT_MARKS:
            value = code
        elif (char in _IGNORED_TOO or unicodedata.combining(char)
              or unicodedata.category(char) in _IGNORED):
            value = None
        else:
            value = code
        self[code] = value
        return value


_KEY = _KeyTable()


def _bare(text):
    """`text` decomposed (NFKD), without the iota subscript, and with a breve only on a
    Cyrillic letter: where it has one at all, every other mark is taken off first, so
    that each breve follows the letter it is on. What is left of the marks to go goes
    later, with the punctuation (see _KEY). All in str methods and one regular
    expression: a key is made of every headword in every dictionary."""
    text = unicodedata.normalize("NFKD", text).replace(_YPOGEGRAMMENI, "")
    if _BREVE in text:
        text = _LATIN_BREVE.sub("", text.translate(_MARKS))
    return text


def plain(word):
    """`word` with case, accents, typography and spacing evened out, and nothing else:
    "Don’t  Stop" is "don't stop". What a lookup says it found, what tells a word's own
    entries from those it only folds to, and the key of a headword that is nothing but
    punctuation."""
    text = _bare((word or "").translate(_TYPOGRAPHY)).casefold()
    text = "".join(_LETTERS.get(c, c) for c in text
                   if c in _KEPT_MARKS or not unicodedata.combining(c))
    return unicodedata.normalize("NFC", " ".join(text.split()))


def fold(word):
    """The index key for a headword or a query, as GoldenDict makes one: case and
    accents do not matter, and neither do punctuation and spacing.

    So "e-mail" finds "email", and text copied from a web page or a PDF finds what the
    dictionary spells plainly - "don’t" and "o’clock", with their typographic
    apostrophes, find "don't" and "o'clock". The letters NFKD leaves whole are spelt
    out ("encyclopædia" is "encyclopaedia", "Łódź" is "lodz"); letters and digits are
    kept in every script, and so are the marks that make another letter (_KEPT_MARKS),
    composed again with theirs: "ガ", not "カ" and a mark. A headword of punctuation
    alone ("!", "…") would have no key at all that way, and keeps its plain() one.
    """
    text = unicodedata.normalize("NFC", _bare(word or "").casefold().translate(_KEY))
    return text or plain(word)


def stems(word):
    """Likely dictionary forms of an inflected English word, most likely first, spelt
    as plain() spells them - fold each for its key.

    Not a morphological analyser - GoldenDict uses Hunspell for that - but it turns the
    common inflections back into a headword: runs, running, ran is beyond it, but
    "studies", "stopped" and "biggest" are not.
    """
    w = plain(word)
    out = []

    def add(candidate):
        if len(candidate) >= 2 and candidate != w and candidate not in out:
            out.append(candidate)

    if w.endswith("'s"):
        add(w[:-2])
    for suffix, replacements in (
            ("ies", ("y",)), ("ied", ("y",)), ("ier", ("y",)), ("iest", ("y",)),
            ("ing", ("", "e")), ("ed", ("", "e")), ("es", ("", "e")), ("s", ("",)),
            ("er", ("", "e")), ("est", ("", "e")), ("ly", ("",))):
        if w.endswith(suffix) and len(w) > len(suffix) + 1:
            base = w[:-len(suffix)]
            for replacement in replacements:
                add(base + replacement)
            # stopped -> stop, biggest -> big
            if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "aeiouls":
                add(base[:-1])
    return out


def discover(folder, folders=None):
    """Every dictionary under `folder`, as unopened (kind, path) pairs.

    Abbreviation lists - the *_abrv files Lingvo dictionaries ship beside themselves -
    are left out: GoldenDict uses them for tooltips, and as dictionaries of their own
    they answer every lookup of "n" or "adj" with a line of nothing. So is a file that
    is a link to one outside the folder: a dictionary is downloaded, and an X.DSL
    unpacked from one as a link to a file of the user's would be read as a dictionary,
    its lines as headwords, and given to the model with the next question. (Folders in
    it that are links are not looked in at all, as os.walk() has it.) Nor is anything
    that is not a file of its own: a pipe named X.dsl, opened to be read, waited for a
    writer for ever, on the main loop (see files.py).

    The folders of pictures and sounds beside a dictionary are not looked in: a
    StarDict's res, beside its .ifo, and a DSL's X.dsl.files, as GoldenDict names it.
    They can hold tens of thousands of files, and no dictionary.

    `folders`, a dict, is given every folder looked in and its modification time, as
    it was before it was looked in, for Library to tell when to look again.
    """
    found = []
    if folders is not None:
        folders[folder] = _mtime(folder)
    if not folder or not os.path.isdir(folder):
        return found
    for root, dirs, files in os.walk(folder):
        if dirs:
            names = {name.lower() for name in files}
            dirs[:] = sorted(name for name in dirs if not _resources(name, names))
        if folders is not None:
            for name in dirs:
                folders[os.path.join(root, name)] = _mtime(os.path.join(root, name))
        for name in sorted(files):
            lower = name.lower()
            stem = lower.split(".")[0]
            if stem.endswith("_abrv"):
                continue
            path = os.path.join(root, name)
            if lower.endswith(".ifo"):
                kind = "stardict"
            elif lower.endswith((".dsl", ".dsl.dz")):
                kind = "dsl"
            else:
                continue
            if is_file(path) and inside(path, folder):
                found.append((kind, path))
    return found


def _resources(name, beside):
    """Whether the folder `name`, beside the files named `beside` (in lower case),
    holds a dictionary's pictures and sounds: res beside a StarDict's .ifo, or
    X.dsl.files (X.dsl.dz.files) beside X.dsl or X.dsl.dz."""
    lower = name.lower()
    if lower == "res":
        return any(file.endswith(".ifo") for file in beside)
    if lower.endswith(".files"):
        owner = lower[:-len(".files")]
        return owner.endswith((".dsl", ".dsl.dz")) and bool(
            {owner, owner + ".dz"} & beside)
    return False


def _mtime(path):
    """A folder's modification time - which changes as a file in it comes, goes or is
    renamed - or None for one that is not there."""
    try:
        return os.stat(path).st_mtime_ns
    except (OSError, ValueError):
        return None


def open_dictionary(kind, path):
    return StarDict(path) if kind == "stardict" else DSL(path)


def signature(dictionary):
    return _signature(dictionary.files())


def _signature(files):
    """What a dictionary's files are known by, to its index and to the reader kept
    open for it: their names, sizes and modification times."""
    parts = []
    for path in files:
        try:
            st = os.stat(path)
        except OSError:
            continue
        parts.append(f"{os.path.basename(path)}:{st.st_size}:{int(st.st_mtime)}")
    return f"{SCHEMA}|" + "|".join(parts)


def _insert(db, batch):
    """File `batch` - (dictionary, key, headword, offset, size) rows - in the index,
    each with the sound of its key: made for the whole batch at once (spelling.sounds),
    as the dictionary is indexed."""
    codes = spelling.sounds([row[1] for row in batch])
    db.executemany("INSERT INTO headwords (dictionary, key, headword, offset, size, "
                   "sound) VALUES (?, ?, ?, ?, ?, ?)",
                   [(*row, code) for row, code in zip(batch, codes)])


class Library:
    """Lookups across every enabled dictionary in a folder.

    Two locks, so that nothing a window asks for on the main loop waits while an index
    is built. One guards the dictionaries opened - opening one reads its header, a
    moment's work - and the other the index: building it, which takes a quarter of a
    minute for 2 GB of dictionaries, and the lookups in it. Under one lock for both, a
    Look up window opened while another window's first lookup was indexing froze the
    whole app, as it listed its dictionaries' buttons on the main loop.
    """

    def __init__(self, config, cache_dir=CACHE_DIR):
        self.config = config
        self.cache_dir = cache_dir
        self._readers_lock = threading.Lock()       # self._opened
        self._index_lock = threading.RLock()        # the index, and lookups in it
        self._unusable = []     # names of the dictionaries switched on but not usable
        self._db = None
        # path -> (the dictionary object, or the error opening it; the signature of
        # its files when it was opened)
        self._opened = {}
        # path -> (the signature of its files, what was wrong indexing them, whether
        # nothing of them could be): what the index knows, for listing() to say
        # without waiting for it. Set and read whole, so without a lock.
        self._problems = {}
        self._tidied = False            # of dictionaries no longer there, this run
        # What discover() found when last asked: (the folder, every folder it looked in
        # and its modification time then, what it found). Set and read whole.
        self._found = None
        # path -> (the signature of its files when it was opened, what it says of
        # itself): about() for listing(), which every lookup asks for again. Forgotten
        # whenever the folder is looked in again.
        self._abouts = {}
        # path -> time.monotonic() it could not be opened, for a reason not its files'
        # (an OSError): tried again RETRY_SECONDS on (_open).
        self._failed_at = {}

    # ---- the index --------------------------------------------------------

    def _connection(self):
        if self._db is None:
            paths.own_folder(self.cache_dir)
            db = sqlite3.connect(os.path.join(self.cache_dir, INDEX_FILE),
                                 check_same_thread=False)
            try:
                db.executescript("""
                    PRAGMA journal_mode = WAL;
                    CREATE TABLE IF NOT EXISTS dictionaries (
                        id INTEGER PRIMARY KEY, path TEXT UNIQUE, signature TEXT,
                        name TEXT, headwords INTEGER, problem TEXT);
                    CREATE TABLE IF NOT EXISTS headwords (
                        dictionary INTEGER, key TEXT, headword TEXT,
                        offset INTEGER, size INTEGER, sound TEXT);
                    CREATE INDEX IF NOT EXISTS headwords_key
                        ON headwords (key, dictionary);
                """)
                # An index made before problems were kept has no column for them, and
                # one made before sounds were, none for those: its dictionaries are
                # indexed again (SCHEMA), each at its next lookup.
                if "problem" not in {column[1] for column in
                                     db.execute("PRAGMA table_info(dictionaries)")}:
                    db.execute("ALTER TABLE dictionaries ADD COLUMN problem TEXT")
                if "sound" not in {column[1] for column in
                                   db.execute("PRAGMA table_info(headwords)")}:
                    db.execute("ALTER TABLE headwords ADD COLUMN sound TEXT")
                db.execute("CREATE INDEX IF NOT EXISTS headwords_sound "
                           "ON headwords (sound)")
            except sqlite3.Error:
                db.close()
                raise
            self._db = db
        return self._db

    def _set_aside(self, error):
        """Move an index that cannot be read out of the way, and begin a new one.

        It is only a cache, of what the dictionaries' own files hold. One that was not
        a database at all, or a malformed one, was never rebuilt: every lookup said
        "No dictionaries found - see Settings > Reference", with the dictionaries
        listed there all the while. It is kept beside the new one, as
        dictionaries.sqlite.broken, should anyone want to see what became of it."""
        if self._db is not None:
            try:
                self._db.close()
            except sqlite3.Error:
                pass
            self._db = None
        path = os.path.join(self.cache_dir, INDEX_FILE)
        for stale in (path + "-wal", path + "-shm"):
            try:
                os.unlink(stale)
            except OSError:
                pass
        try:
            os.replace(path, path + ".broken")
        except OSError:
            pass                        # then the next open says why, as it did
        self._problems.clear()
        line = (f"[dictionaries] the index {path} could not be read ({error}): set aside "
                f"as {INDEX_FILE}.broken, and made again")
        print(line)
        errors.record(line)

    def _forget_gone(self, db):
        """Delete what the index has of dictionaries no longer there - removed, or
        renamed, which made them new ones - once a run: nothing else ever did, and
        their headwords stayed in it for good. Not while the dictionaries folder is
        not there itself, on a drive not mounted, say: that says nothing of what is
        in it."""
        if self._tidied or not os.path.isdir(self.folder()):
            return
        self._tidied = True
        gone = [ident for ident, path in db.execute("SELECT id, path FROM dictionaries")
                if not os.path.exists(path)]
        if gone:
            marks = ",".join("?" * len(gone))
            with db:
                db.execute(f"DELETE FROM headwords WHERE dictionary IN ({marks})", gone)
                db.execute(f"DELETE FROM dictionaries WHERE id IN ({marks})", gone)

    def folder(self):
        return os.path.expanduser(getattr(self.config, "dictionaries_dir", "") or "")

    def answers(self):
        """Raise disk.ShareGone if the dictionaries folder is on a network share that does
        not answer in disk.SHARE_SECONDS - asked by a process that can be ended, before
        anything here looks there, so that a share that has gone holds no thread of the
        app's (and no lock with it) for good."""
        disk.answers(self.folder())

    def _discover(self):
        """discover(), but looked in again only once Settings names another folder, or
        once something in it has come, gone or been renamed: once one of the folders
        looked in is no longer as it was. Every lookup looked through the whole folder
        twice - once on the main loop, as the window's bar was brought up to date after
        it - and its folders of pictures and sounds too, tens of thousands of files.
        What a dictionary's own files hold, changed in place, _open() sees."""
        folder = self.folder()
        known = self._found
        if known is not None and known[0] == folder and all(
                _mtime(path) == mtime for path, mtime in known[1].items()):
            return known[2]
        folders, started = {}, time.time_ns()
        found = discover(folder, folders)
        settled = all(mtime is None or mtime < started - SETTLED_NS
                      for mtime in folders.values())
        self._found = (folder, folders, found) if settled else None
        self._abouts = {}
        return found

    def _all(self, cancel=None):
        """Every dictionary in the folder that opens, in the user's order - the ones
        Settings has placed, as placed, then the rest by name - as (dictionary, the
        signature of its files when it was opened)."""
        self.answers()
        found = []
        for kind, path in self._discover():
            dictionary, opened_as = self._open(kind, path, cancel)
            if not isinstance(dictionary, Exception):
                found.append((dictionary, opened_as))
        order = {path: i for i, path in
                 enumerate(getattr(self.config, "dictionaries_order", None) or [])}
        return sorted(found, key=lambda pair: (order.get(pair[0].path, len(order)),
                                               pair[0].name.casefold()))

    def available(self):
        """[(path, name)] of every dictionary in the folder, enabled or not, in order -
        what Settings lists. Opening one reads its header only."""
        return [(d.path, d.name) for d, _opened_as in self._all()]

    def listing(self):
        """[(path, name, icon path or None, about)] of the enabled dictionaries, in
        order - the dictionary window's bar, which shows `about` on hover: what the
        dictionary says of itself, and what went wrong indexing it, if anything did.

        Asked on the main loop, after every lookup: nothing is read again that has not
        changed (see _discover)."""
        out = []
        enabled = self._enabled()
        abouts = self._abouts               # as _discover() left it
        for d, opened_as in enabled:
            said = abouts.get(d.path)
            if said is None or said[0] != opened_as:
                said = abouts[d.path] = (opened_as, d.about())
            about = said[1]
            known = self._problems.get(d.path)
            if known and known[0] == opened_as:
                note = ("Not indexed: " if known[2] else "Indexed in part: ") + known[1]
                about = f"{about}\n\n{note}" if about else note
            out.append((d.path, d.name, d.icon, about))
        return out

    def _open(self, kind, path, cancel=None):
        """(the dictionary at `path`, or the error opening it; the signature of its
        files when it was opened).

        Opened once and kept - until its files change. What a reader read as it
        opened, it keeps: a .dz's table of chunks, a StarDict's sametypesequence,
        .syn and name, a DSL's encoding and name. A file replaced while the app ran -
        a newer edition copied over it - went on being read through what was read of
        the old one: its entries garbled, zlib errors, the old name. So a reader whose
        files are no longer as they were when it opened them is opened again. A file
        that would not open is tried again once it changes, or once a file appears or
        goes beside it - a StarDict's missing .dict, say - or, for a reason not its
        files' (an OSError: a share gone for a moment), RETRY_SECONDS on.
        """
        with _holding(self._readers_lock, cancel, busy="The dictionaries folder"):
            cached = self._opened.get(path)
            if cached is not None:
                dictionary, opened_as = cached
                if isinstance(dictionary, Exception):
                    now = _signature([path, os.path.dirname(path)])
                    failed_at = self._failed_at.get(path)
                    if failed_at is not None and \
                            time.monotonic() - failed_at >= RETRY_SECONDS:
                        now = None          # not the files' fault: tried again
                else:
                    now = signature(dictionary)
                if now == opened_as:
                    return cached
            try:
                dictionary = open_dictionary(kind, path)
                opened_as = signature(dictionary)
            except Exception as e:      # a broken file must not stop the others
                dictionary, opened_as = e, _signature([path, os.path.dirname(path)])
            if isinstance(dictionary, OSError):
                self._failed_at[path] = time.monotonic()
            else:
                self._failed_at.pop(path, None)
            self._opened[path] = (dictionary, opened_as)
            return dictionary, opened_as

    def enabled(self):
        return [d for d, _opened_as in self._enabled()]

    def _enabled(self, cancel=None):
        """The enabled dictionaries, as _all() gives them."""
        disabled = set(getattr(self.config, "dictionaries_disabled", None) or [])
        return [(d, opened_as) for d, opened_as in self._all(cancel)
                if d.path not in disabled]

    def _ensure(self, dictionary, sig, status=None, position=None, cancel=None):
        """The dictionary's id in the index, building its rows if they are stale - or
        None if they could not be built from its files as they are.

        `sig` is the signature its files had when it was opened: its rows are read
        through what it read then, so they are filed under that. Should its files
        change even as it is indexed, the next lookup opens it again (see _open), finds
        its rows filed under a signature not its own, and builds them again.

        What went wrong is filed with them: what a reader left out of a dictionary it
        could read only in part (its `problems`), or why nothing of it could be read.
        A dictionary whose files are at fault is not tried again until they change -
        it was rebuilt from scratch at every lookup, each time "(once only)"."""
        db = self._connection()
        row = db.execute("SELECT id, signature, headwords, problem FROM dictionaries "
                         "WHERE path = ?", (dictionary.path,)).fetchone()
        if row and row[1] == sig:
            ident, _sig, count, problem = row
            failed = problem is not None and not count
            if problem is not None:
                self._problems[dictionary.path] = (sig, problem, failed)
            return None if failed else ident
        known = self._problems.get(dictionary.path)
        if known and known[0] == sig and known[2] and (
                len(known) < 4 or time.monotonic() - known[3] < RETRY_SECONDS):
            return None                 # failed just now, for a reason not its files'
        if status:
            status(f"Indexing {dictionary.name}{position or ''}… (once only)")
        try:
            with db:
                if row:
                    db.execute("DELETE FROM headwords WHERE dictionary = ?", (row[0],))
                    db.execute("DELETE FROM dictionaries WHERE id = ?", (row[0],))
                cursor = db.execute(
                    "INSERT INTO dictionaries (path, signature, name, headwords) "
                    "VALUES (?, '', ?, 0)", (dictionary.path, dictionary.name))
                ident = cursor.lastrowid
                count = 0
                batch = []
                for headword, offset, size in dictionary.headwords():
                    for spelling in (spellings(headword) if dictionary.kind == "dsl"
                                     else [headword]):
                        batch.append((ident, fold(spelling), spelling, offset, size))
                    if len(batch) >= 20000:
                        if cancel is not None and cancel.is_set():
                            raise Stopped()     # the index as it was: rolled back
                        _insert(db, batch)
                        count += len(batch)
                        batch = []
                _insert(db, batch)
                count += len(batch)
                problem = "; ".join(getattr(dictionary, "problems", None) or ()) or None
                # Written last: an index cut short by a crash has no signature, and is
                # rebuilt rather than trusted.
                db.execute("UPDATE dictionaries SET signature = ?, headwords = ?, "
                           "problem = ? WHERE id = ?", (sig, count, problem, ident))
        except THE_FILES_FAULT as e:
            reason = str(e) or type(e).__name__
            with db:                    # filed as failed, for these files
                db.execute("DELETE FROM headwords WHERE dictionary IN "
                           "(SELECT id FROM dictionaries WHERE path = ?)",
                           (dictionary.path,))
                db.execute("DELETE FROM dictionaries WHERE path = ?", (dictionary.path,))
                db.execute("INSERT INTO dictionaries (path, signature, name, headwords, "
                           "problem) VALUES (?, ?, ?, 0, ?)",
                           (dictionary.path, sig, dictionary.name, reason))
            self._problem(dictionary, sig, reason, failed=True)
            return None
        if problem is not None:
            self._problem(dictionary, sig, problem, failed=False)
        else:
            self._problems.pop(dictionary.path, None)
        return ident

    def _problem(self, dictionary, sig, what, failed):
        """Remember what went wrong indexing `dictionary`, and say so in the error log -
        the window's bar says so too, on its button. When, for a failure not its files'
        to be tried again RETRY_SECONDS on (_ensure)."""
        self._problems[dictionary.path] = (sig, what, failed, time.monotonic())
        line = (f"[dictionaries] {dictionary.path}: "
                f"{'not indexed' if failed else 'indexed in part'}: {what}")
        print(line)
        errors.record(line)

    def prepare(self, status=None, cancel=None):
        """Index whatever needs it; [(dictionary, id)] of everything usable. An index
        that cannot be read raises, for look_up() to begin a new one; a lookup stopped
        (`cancel`) raises Stopped."""
        with _holding(self._index_lock, cancel, INDEX_SECONDS, "The dictionaries' index"):
            self._forget_gone(self._connection())
            dictionaries = self._enabled(cancel)
            ready = []
            for number, (dictionary, opened_as) in enumerate(dictionaries, 1):
                if cancel is not None and cancel.is_set():
                    raise Stopped()
                try:
                    ident = self._ensure(dictionary, opened_as, status,
                                         f" ({number} of {len(dictionaries)})", cancel)
                except Stopped:
                    raise
                except Exception as e:
                    if _unreadable(e):
                        raise
                    # Not the files' fault - the disk full, the file not readable just
                    # now: remembered until the app starts again, or the files change.
                    self._problem(dictionary, opened_as, f"{type(e).__name__}: {e}",
                                  failed=True)
                    continue
                if ident is not None:
                    ready.append((dictionary, ident))
            usable = {id(dictionary) for dictionary, _ident in ready}
            self._unusable = [dictionary.name for dictionary, _opened in dictionaries
                              if id(dictionary) not in usable]
            return ready

    # ---- lookups ----------------------------------------------------------

    def _entries(self, ident, keys, word=None):
        """One dictionary's entries filed under `keys`, in its own order - except that,
        given the `word` looked up, those headed by that very word, as plain() spells
        it, come first. A key leaves out punctuation and spacing, so "well" is filed
        with "we'll", and "resign" with "re-sign": GoldenDict too shows a word's own
        entries before the ones it only folds to."""
        marks = ",".join("?" * len(keys))
        rows = self._connection().execute(
            f"SELECT headword, offset, size FROM headwords "
            f"WHERE dictionary = ? AND key IN ({marks}) ORDER BY rowid LIMIT ?",
            (ident, *keys, MAX_ROWS)).fetchall()
        if word is not None:
            wanted = plain(word)
            rows.sort(key=lambda row: plain(row[0]) != wanted)     # stable
        seen, out = set(), []
        for headword, offset, size in rows:
            if (offset, size) in seen:
                continue                # one entry under two spellings
            seen.add((offset, size))
            out.append((headword, offset, size))
        return out[:MAX_ENTRIES]

    def _gather(self, ready, keys, word=None):
        """Each dictionary's entries filed under `keys`, rendered - as many as fit in
        markup.MAX_HTML of HTML, the most one entry may make: twelve entries of that
        each, all shown on the page, would hold up the window that shows them.

        An entry with nothing to show - no text and no picture: an article only of
        sounds, or of a kind of field not shown - is left out, and a dictionary with
        only those is not one the word was found in."""
        results = []
        for dictionary, ident in ready:
            entries, made = [], 0
            for headword, offset, size in self._entries(ident, keys, word):
                if made > markup.MAX_HTML:
                    break
                try:
                    html, text = dictionary.render(headword,
                                                   dictionary.read(offset, size))
                except Exception as e:
                    print(f"[dictionaries] {dictionary.name}, {headword!r}: {e}")
                    continue
                if not text.strip() and "<img" not in html:
                    continue
                made += len(html)
                entries.append({"headword": headword, "html": html, "text": text})
            if entries:
                results.append({"dictionary": dictionary.name, "path": dictionary.path,
                                "entries": entries})
        return results

    def suggestions(self, ready, word, limit=MAX_SUGGESTIONS):
        """Headwords that start with what was typed, for when nothing matched it."""
        key = fold(word)
        if not key or not ready:
            return []
        ids = [ident for _d, ident in ready]
        marks = ",".join("?" * len(ids))
        rows = self._connection().execute(
            f"SELECT DISTINCT key, headword FROM headwords "
            f"WHERE key >= ? AND key < ? AND dictionary IN ({marks}) "
            f"ORDER BY key LIMIT ?", (key, key + "\U0010ffff", *ids, limit * 4)).fetchall()
        out, keys = [], set()
        for k, headword in rows:
            if k not in keys:
                keys.add(k)
                out.append(headword)
            if len(out) >= limit:
                break
        return out

    def spellings(self, ready, word, limit=MAX_SPELLINGS):
        """[spelling.Suggestion] of the headwords `word` may be a misspelling of,
        nearest first, as many as are offered (spelling.offered): of the word itself,
        and of its stems - "recieved" finds "receive" whether or not a dictionary has
        "received"."""
        key = fold(word)
        if not ready or not spelling.most(key):
            return []
        ids = [ident for _d, ident in ready]
        # A word in every dictionary is as common as a word can be, here.
        lists = [spelling.ranked(key, self._near(ids, key), word, commonest=len(ids))]
        for stem in stems(word)[:SPELLING_STEMS]:
            stem_key = fold(stem)
            if spelling.most(stem_key):
                lists.append(spelling.ranked(stem_key, self._near(ids, stem_key), stem,
                                             penalty=STEM_PENALTY, commonest=len(ids)))
        return spelling.offered(spelling.merged(*lists))[:limit]

    def _near(self, ids, key):
        """{key: (headword, how many of the dictionaries `ids` have it)} of the keys
        near the folded `key`: one slip from it (spelling.variants), or sounding nearly
        as it does (spelling.sound_variants) - each looked up by its index."""
        db = self._connection()
        marks = ",".join("?" * len(ids))
        found = {}
        near = sorted(spelling.variants(key))
        for start in range(0, len(near), VARIANTS_PER_QUERY):
            chunk = near[start:start + VARIANTS_PER_QUERY]
            found.update((k, (headword, count)) for k, headword, count in db.execute(
                f"SELECT key, MAX(headword), COUNT(DISTINCT dictionary) FROM headwords "
                f"WHERE key IN ({','.join('?' * len(chunk))}) "
                f"AND dictionary IN ({marks}) GROUP BY key", (*chunk, *ids)))
        codes = sorted(spelling.sound_variants(spelling.sound(key)))
        shortest, longest = spelling.lengths(key)
        for start in range(0, len(codes), VARIANTS_PER_QUERY):
            chunk = codes[start:start + VARIANTS_PER_QUERY]
            for k, headword, count in db.execute(
                    f"SELECT key, MAX(headword), COUNT(DISTINCT dictionary) "
                    f"FROM headwords WHERE sound IN ({','.join('?' * len(chunk))}) "
                    f"AND dictionary IN ({marks}) AND length(key) BETWEEN ? AND ? "
                    f"GROUP BY key LIMIT ?",
                    (*chunk, *ids, shortest, longest, SOUND_ROWS)):
                found.setdefault(k, (headword, count))
        return found

    def look_up(self, word, status=None, cancel=None):
        """Everything the enabled dictionaries say about `word`.

        {"word", "found": the form that matched (the word itself, a stem of it, or the
         spelling it was clearly meant to be),
         "results": [{"dictionary", "entries": [{"headword", "html", "text"}]}],
         "spellings": [headword...] it may have been meant to be, nearest first, when
         nothing matched it - but for the one shown, if one was,
         "suggestions": [headword...] beginning as it does, when nothing matched}

        `cancel`, a threading.Event: once set, the lookup stops where it is - between one
        batch of an index and the next, or waiting for another lookup - and raises
        Stopped. A folder on a network share that does not answer raises
        disk.ShareGone, before anything here waits on it.
        """
        word = " ".join((word or "").split())
        self.answers()
        with _holding(self._index_lock, cancel, INDEX_SECONDS, "The dictionaries' index"):
            try:
                return self._look_up(word, status, cancel)
            except sqlite3.DatabaseError as e:
                if not _unreadable(e):
                    raise
                self._set_aside(e)
            return self._look_up(word, status, cancel)

    def _look_up(self, word, status, cancel=None):
        ready = self.prepare(status, cancel)
        if cancel is not None and cancel.is_set():
            raise Stopped()
        if status:
            status(f"Looking up “{word}”…")
        results = self._gather(ready, [fold(word)], word)
        found = word
        if not results:
            for stem in stems(word):
                results = self._gather(ready, [fold(stem)], stem)
                if results:
                    found = stem
                    break
        spellings = []
        if not results:
            if cancel is not None and cancel.is_set():
                raise Stopped()
            # Misspelt, perhaps: the spelling clearly meant is shown, as a stem is, and
            # the others near it offered. With none clearly meant, all are offered.
            near = self.spellings(ready, word)
            meant = spelling.clear(near, fold(word))
            if meant is not None:
                results = self._gather(ready, [meant.key], meant.word)
                if results:
                    found = meant.word
            spellings = [s.word for s in near
                         if not results or s.key != meant.key]
        suggestions = [] if results else [
            s for s in self.suggestions(ready, word) if s not in spellings]
        # Those that could not be indexed, by name: with none other to search, "No
        # dictionaries found" was all the window said of one it had just tried.
        return {"word": word, "found": found, "results": results,
                "spellings": spellings, "suggestions": suggestions,
                "dictionaries": len(ready), "unusable": list(self._unusable)}


def _unreadable(error):
    """Whether `error` says the index itself is broken - not a database, or a malformed
    one - rather than that it is busy or the disk is full."""
    return (isinstance(error, sqlite3.DatabaseError)
            and (getattr(error, "sqlite_errorname", None) or "").startswith(
                ("SQLITE_CORRUPT", "SQLITE_NOTADB")))


def shown(lookup, hidden=()):
    """`lookup` without the dictionaries in `hidden` (their paths): what a window that
    has switched them off shows, and gives the model."""
    if not hidden:
        return lookup
    return dict(lookup, results=[r for r in lookup["results"]
                                 if r.get("path") not in hidden])


def as_context(lookup, budget):
    """A lookup as text for the model, its dictionaries sharing `budget` characters."""
    from ..websearch import _cut, _share
    if not lookup["results"]:
        return ""
    blocks = []
    for result in lookup["results"]:
        text = "\n\n".join(entry["text"] for entry in result["entries"])
        blocks.append((result["dictionary"], text))
    shares = _share([len(text) for _name, text in blocks], budget)
    heading = f'Dictionary entries for "{lookup["word"]}"'
    if lookup["found"] != lookup["word"]:
        heading += f' (found under "{lookup["found"]}")'
    parts = [heading + ":"]
    for (name, text), share in zip(blocks, shares):
        cut = _cut(text, share)
        parts.append(f"## {name}\n{cut}" + (" […]" if len(cut) < len(text) else ""))
    return "\n\n".join(parts)


def as_markdown(lookup):
    """A lookup as Markdown: what Copy and Save write, and what the plain-text view
    shows. Each dictionary's text, under its name.

    Everything in it that the dictionaries or the reader wrote is escaped, not only
    the entries: a dictionary is named by its own #NAME or bookname, and one named
    "[Oxford](https://…)" was a live link under a name of its choosing, in the
    plain-text view and in what Copy and Save wrote. Its suggestions are its
    headwords, and the word is what was typed or selected."""
    word, found = _markdown_escape(lookup["word"]), _markdown_escape(lookup["found"])
    spellings = ", ".join(_markdown_escape(s) for s in lookup.get("spellings") or ())
    if not lookup["results"]:
        lines = [f"_No entry for “{word}”._"]
        if spellings:
            lines.append(f"Did you mean: {spellings}")
        if lookup["suggestions"]:
            lines.append("Nearby: " + ", ".join(_markdown_escape(suggestion)
                                                for suggestion in lookup["suggestions"]))
        return "\n\n".join(lines)
    parts = []
    if lookup["found"] != lookup["word"]:
        parts.append(f"_No entry for “{word}”; showing “{found}”._")
    if spellings:
        parts.append(f"Or did you mean: {spellings}")
    for result in lookup["results"]:
        body = "\n\n".join(_markdown_escape(entry["text"]) for entry in result["entries"])
        parts.append(f"### {_markdown_escape(result['dictionary'])}\n\n{body}")
    return "\n\n".join(parts)


def _markdown_escape(text):
    out = []
    for char in text:
        if char in "\\`*_[]<>#|":
            out.append("\\")
        out.append(char)
    return "".join(out)
