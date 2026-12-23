"""The 2015 encyclopedia DVD, from the user's own copy.

The DVD's articles are gzip-compressed HTML pages in AxionDB tables (see axion.py),
three encyclopedias of them: the main one (EB, 103,092 articles),
the Student encyclopedia (EBI, 18,934) and the Elementary one (EBK, 3,874). Pictures
are referred to by number - an article's thumbnail and the full picture share it - and
lie back to back in IMAGE_DATA. Videos, sounds and Flash animations are ordinary files
in MEDIA1-4_DATA, reached through "assemblies": the page the DVD showed for a picture,
a table or a film, with its caption and credit. Pictures' and films' assemblies are
numbered separately, and some numbers are used by both.

The DVD's own search index is Lucene's, readable only from Java. So the content is
imported once into a database of our own (import_dvd): every article's compressed
page as it was, split into sections for a full-text index, plus the tables that turn a
picture's number into its bytes and a film's name into its file. Pictures and films are
not copied; they are read from the DVD folder when shown.

A section is what follows one heading in an article, up to the next. The import and
every later reading split articles with the same function, sections_of, so a section's
row number in the index always points at the same text.

A search for a word the index has never seen is taken for a misspelling, and put right
where it clearly was one (find): against the words of every title, heading and article
opening, gathered once a run - the index itself keeps only the stems of its words.
"""

import bisect
import functools
import glob
import html as html_module
import os
import pathlib
import re
import sqlite3
import threading
import time
import unicodedata
from collections import Counter

from .. import atomic, disk, paths
from . import spelling
from .axion import AxionError, Table, unpack  # noqa: F401  (AxionError: for callers)
from .axion import MAX_VALUE
from .dictionaries import fold
from .files import open_file

DATA_DIR = os.path.join(os.environ.get("XDG_DATA_HOME") or
                        os.path.expanduser("~/.local/share"), "da-assistant")
DATABASE = "encyclopedia.sqlite"
# Raised whenever what the import stores, or how it splits articles, changes: an older
# database is then reported as needing a new import rather than read wrongly.
SCHEMA = 1


def research_context(passages):
    """Research passages as the model is given them: numbered, for citing."""
    blocks = []
    for number, passage in enumerate(passages, 1):
        blocks.append(f'[{number}] "{passage["title"]}" ({passage["library_name"]}), '
                      f'section "{passage["heading"]}":\n{passage["text"]}')
    return "\n\n".join(blocks)


def read_json(text):
    """The first JSON object in a model's reply, or {} - models wrap it in prose and
    code fences however they are asked. Nested past 200 levels it is no object
    (safejson)."""
    from .. import safejson
    text = text or ""
    start = text.find("{")
    while start != -1:
        depth = 0
        for end in range(start, len(text)):
            if text[end] == "{":
                depth += 1
            elif text[end] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        found = safejson.loads(text[start:end + 1])
                    except ValueError:
                        break
                    return found if isinstance(found, dict) else {}
        start = text.find("{", start + 1)
    return {}


# A quotation and the citations after it. Answers are written in the user's language,
# so in its quotation marks: “English”, "straight", „German“ (or „Polish”), «French»,
# with spaces inside or without, »German«, ”Swedish” and »Swedish», ‘British’, and
# 「Japanese」 and 『Japanese』, which Traditional Chinese uses too. Each opening mark is
# closed only by its own closing mark, so a quotation that quotes inside itself in marks
# of another kind is read whole - cut at the inner closing mark, only its first half
# was checked, and its citations were lost. Pairs too short to be quotations are read
# too, so that their closing marks are not taken for the opening of another: the ” that
# closes “English” opens no Swedish quotation. A ’ is an apostrophe as often as it is a
# closing mark, so ‘British’ is closed by the first ’ that has citations after it, or
# failing that, the first that no letter follows: "the emperor’s" is one word. (One
# with a plural's apostrophe in it and no citation - ‘the soldiers’ pay’ - is cut short
# there, and checked if what is left is long enough.)
_QUOTED = re.compile(
    r'(?:“([^”\n]*)”|"([^"\n]*)"|„([^“”\n]*)[“”]|«([^»\n]*)»|»([^«»\n]*)«|»([^«»\n]*)»'
    r'|”([^”\n]*)”|‘((?:[^‘’\n]|’(?!\s*\[\d))*)’(?=\s*\[\d)|‘((?:[^‘’\n]|’(?=\w))*)’(?!\w)'
    r'|「([^」\n]*)」|『([^』\n]*)』)'
    r'((?:\s*\[\d+(?:\s*[,–-]\s*\d+)*\])*)')
# Words left out of a quotation: "…" or "...", spaced (". . .") or not, bare or in
# square or round brackets.
_ELLIPSIS = re.compile(r"\s*(?:[\[(]\s*(?:…|\.(?:\s*\.){2})\s*[\])]|…|\.(?:\s*\.){2})\s*")
# Quotation marks of every kind are left out when quotations are compared, so that
# “was known as ‘the Iron Duke’” is word for word in 'was known as "the Iron Duke"';
# every dash is a hyphen, whatever the spaces around it ("Europe — and" is
# "Europe—and").
_QUOTE_MARKS = "\"'“”‘’„‚‟‛«»‹›"
_DASHES = "‐‑‒–—―−"
_PLAIN = str.maketrans({**dict.fromkeys(_QUOTE_MARKS, " "),
                        **dict.fromkeys(_DASHES, "-")})
_SPACED_DASH = re.compile(r" ?- ?")
# Where an answer that is not Strict puts what is not from the encyclopedia, or not from
# the user's notes (see prompts.ask_encyclopedia_rules and ask_notes_rules): a line of
# its own - a Markdown heading, in bold, or plain - beginning with these words.
_OWN_KNOWLEDGE = re.compile(r"^([ \t>#*_]*)not from (?:the encyclopa?edia|(?:your|my|the)"
                            r" notes)\b[^\n]{0,40}$",
                            re.I | re.M)
# What can end that section: a Markdown heading (its level), a line all in bold, or a
# rule across the page.
_HEADING_LINE = re.compile(r"^[ \t>]*(?:(#{1,6})[ \t]+\S[^\n]*|(\*\*|__)[^\n]+\2[ \t]*:?"
                           r"|-{3,}|\*{3,}|_{3,})[ \t]*$", re.M)


def _own_sections(answer):
    """[(start, end)] of `answer` under the heading "Not from the encyclopedia": from
    it to the next heading as high or higher, or after one in bold or plain, to the
    next heading of any kind; to the end when none follows."""
    out = []
    for own in _OWN_KNOWLEDGE.finditer(answer):
        level, end = own.group(1).count("#"), len(answer)
        for heading in _HEADING_LINE.finditer(answer, own.end()):
            if not level or not heading.group(1) or len(heading.group(1)) <= level:
                end = heading.start()
                break
        out.append((own.start(), end))
    return out


def _plain(text):
    """Text as quotations are compared: case, quote marks, dashes and spacing aside."""
    text = unicodedata.normalize("NFKC", text or "").casefold().translate(_PLAIN)
    return _SPACED_DASH.sub("-", " ".join(text.split()))


def _mark(char):
    """Whether `char` belongs to the character before it - an accent, a vowel sign, a
    Hangul vowel or final consonant - and is normalized together with it."""
    return (unicodedata.combining(char) or unicodedata.category(char)[0] == "M"
            or "\u1160" <= char <= "\u11ff" or "\ud7b0" <= char <= "\ud7ff")


def _mapped(text):
    """_plain(text), and for each of its characters the stretch of `text` it came from:
    (plain, starts, ends). What is found in the plain text can then be pointed at, and
    what is either side of it looked at, in the text as it is written."""
    chars, starts, ends = [], [], []
    i, n = 0, len(text)
    while i < n:
        j = i + 1
        while j < n and _mark(text[j]):
            j += 1
        piece = text[i:j]
        if not piece.isascii():
            piece = unicodedata.normalize("NFKC", piece)
        for char in piece.casefold().translate(_PLAIN):
            if char.isspace():
                if not chars or chars[-1] in " -":
                    continue                # leading, doubled, or beside a dash
                char = " "
            elif char == "-" and chars and chars[-1] == " ":
                chars.pop()
                starts.pop()
                ends.pop()
            chars.append(char)
            starts.append(i)
            ends.append(j)
        i = j
    if chars and chars[-1] == " ":
        chars.pop()
        starts.pop()
        ends.pop()
    return "".join(chars), starts, ends


# What holds one word together between its letters: a hyphen or an apostrophe -
# "non-violent", "emperor's" - and between digits, a number's separators and dashes:
# "125,000", "3.14", "1914–18". A sign is part of the number it comes before: "40 °C"
# is not "−40 °C", nor "12" "±12" - unless a word comes before it, as in "war—1914".
_WORD_JOINS = "-‐‑'’"
_NUMBER_JOINS = ",.:/-" + _DASHES
_SIGNS = "+-±" + _DASHES


def _letter(char):
    """A letter or a digit, or a mark on one - or one of the characters that are not
    seen, such as a soft hyphen or a zero-width space or joiner: between two letters,
    they are one word to the reader."""
    category = unicodedata.category(char)
    return char.isalnum() or category[0] == "M" or category == "Cf"


def _joined(left, mark, right):
    if left.isdigit() and right.isdigit():
        return mark in _NUMBER_JOINS
    return mark in _WORD_JOINS and _letter(left) and _letter(right)


def _inside(text, i):
    """Whether a word of `text` goes on across position `i` - whether it falls between
    two of its letters, or beside what joins them, or between a number and its sign."""
    if i <= 0 or i >= len(text):
        return False
    before, after = text[i - 1], text[i]
    return ((_letter(before) and _letter(after))
            or (i > 1 and _joined(text[i - 2], before, after))
            or (i + 1 < len(text) and _joined(before, after, text[i + 1]))
            or (after.isdigit() and before in _SIGNS
                and not (i > 1 and _letter(text[i - 2]))))


# The fewest words the quotation can have between two ellipses that leave words out, or
# between one and either end.
PART_WORDS = 2
_COUNTED = re.compile(r"[^\W_]+")
# Chinese and Japanese leave no spaces between words, nor do Thai, Lao, Khmer and
# Myanmar, so there words are counted by their letters: two to a word in Chinese and
# Japanese, three in the others - about as many as a word of theirs has.
_UNSPACED = ((re.compile(r"[\u3005-\u3007\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf"
                         r"\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff]"),
              2),
             (re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff]"), 3))


def _word_count(text):
    """How many words `text` has, as a reader would count them: what stands between
    spaces with a letter or a digit in it - "wasn't", "well-known", "1914–18" and
    "U.S." are one word each, "…" and "—" none - and in a script with no spaces
    between its words, so many of its letters (_UNSPACED); never less than one between
    two spaces."""
    count = 0
    for chunk in text.split():
        words = 0
        for script, letters in _UNSPACED:
            words += sum(char.isalnum() for char in script.findall(chunk)) / letters
            chunk = script.sub(" ", chunk)
        words += sum(1 for piece in chunk.split() if _COUNTED.search(piece))
        if words:
            count += max(1, words)
    return count


# Where one sentence ends and the next begins: a full stop, a question or exclamation
# mark, then a space and a capital - or a line's end; and the Chinese and Japanese
# marks, which need neither. A full stop after an abbreviated title ends none: "Mr.
# Jones", "St. Louis". After anything else it ends one, an initial and "U.S." among
# them, as Unicode's sentence breaks (UAX #29) have it: "World War I. Jones" is two
# sentences. That can only make a quotation fail, where taking "I." for an initial let
# an ellipsis join the two.
_SENTENCE = re.compile(r"([.!?])[\"'”’»)\]]*\s+[\"'“‘«(\[]*(?=\w)"
                       r"|\n[\s\"'“‘«(\[]*|[。！？][\s\"'“‘«(\[]*")
_ABBREVIATIONS = set("""Mr Mrs Ms Dr St Mt Ft Jr Sr Gen Col Lt Capt Sgt Adm Gov Sen Rep
                     Pres Prof Rev Hon Inc Corp Co Ltd Bros No Vol vs""".split())
_CLOSERS = "\"'”’»)] \t"
# What says no. An ellipsis may leave none of it out: "Smith was … found guilty" is
# not what "Smith was not found guilty" says, though both its stretches are there. An
# omission may change nothing of what is said, as the style guides have it, and this is
# the change that the words alone show.
_NEGATION = re.compile(r"\b(?:not|no|never|neither|nor|none|nothing|nobody|nowhere|"
                       r"without|cannot|hardly|scarcely|barely)\b|n['’]t\b", re.I)
_OPENERS = "\"'“‘«([ \t\n"
_CLOSING = re.compile(f"[{re.escape(_CLOSERS)}]*")
# How long looking for one quotation in one passage may take, in places tried. One that
# is there is found in a handful; one whose parts are each in a great many places, none
# of which follow one another as they must, would be tried in every pair of them, on
# the main loop. Given up on, it is not found - marked, never passed - and so is one of
# more parts than a quotation has, each of which takes the search a step deeper.
FIND_STEPS = 20000
FIND_PARTS = 100


def _abbreviated(text, stop):
    """Whether the full stop at `stop` follows an abbreviated title."""
    start = stop
    while start and text[start - 1].isalpha():
        start -= 1
    return text[start:stop] in _ABBREVIATIONS


class _Passage:
    """A passage's text as quotations are looked for in it."""

    def __init__(self, text):
        self.text = text or ""
        self.plain, self._starts, self._ends = _mapped(self.text)
        self._stops = self._begins = None   # where sentences end and begin, once asked
        self._negations = None              # where the words that say no are, the same

    def find(self, quote):
        """Where `quote` is word for word in the passage: (start, end) of the passage's
        own words for it - from the first word quoted to the last, with any an ellipsis
        left out - or None. See check_quotes for what word for word is.

        An ellipsis in the passage's own text is word for word too, where a quotation
        has it: it leaves out nothing, so it splits no part of the quotation in two."""
        # Each part's words are counted as the quotation writes them: in the text
        # compared, "wasn't" is "wasn t", and "1914–18" "1914-18".
        parts, counts = [], []
        for written in _ELLIPSIS.split(quote or ""):
            part = _plain(written).strip(" .,;:!?'\"")
            if part:
                parts.append(part)
                counts.append(_word_count(written))
        if not parts or len(parts) > FIND_PARTS:
            return None
        plain, text, starts, steps = self.plain, self.text, self._starts, [FIND_STEPS]

        @functools.cache
        def end(index, at, words, omitted):
            """Where the quotation ends in the text, with part `index` at `at` in the
            plain text and each part after it found in turn, or None. `words`: how many
            it has had since an ellipsis last left words out, up to PART_WORDS - all
            that matters - and `omitted` whether one has.
            """
            span = self._span(at, at + len(parts[index]))
            if span is None:
                return None
            words = min(words + counts[index], PART_WORDS)
            if index + 1 == len(parts):
                return span[1] if words >= PART_WORDS or not omitted else None
            # The next part follows with nothing left out up to the passage's next word;
            # past that, only with this part long enough, and before its sentence ends
            # unless this part ends it (_reach). No place after those can do.
            word = _COUNTED.search(text, span[1])
            near = word.start() if word else len(text)
            far = max(near, self._reach(span[1]) if words >= PART_WORDS else near)
            following = plain.find(parts[index + 1], at + len(parts[index]))
            while following != -1 and starts[following] <= far:
                steps[0] -= 1
                if steps[0] < 0:
                    return None
                start = starts[following]
                if start <= near:
                    last = end(index + 1, following, words, omitted)
                elif self._joins(span[1], start) and not self._negated(span[1], start):
                    last = end(index + 1, following, 0, True)
                else:
                    last = None
                if last is not None:
                    return last
                following = plain.find(parts[index + 1], following + 1)
            return None

        at = plain.find(parts[0])
        while at != -1 and steps[0] > 0:
            steps[0] -= 1
            last = end(0, at, 0, False)
            if last is not None:
                return starts[at], last
            at = plain.find(parts[0], at + 1)
        return None

    def _span(self, start, stop):
        """Where plain[start:stop] is in the text, or None: when it begins or ends in a
        word, or in the middle of a character - "1" is half of "½", which is "1⁄2"."""
        starts = self._starts
        if (start and starts[start] == starts[start - 1]) or \
                (stop < len(starts) and starts[stop] == starts[stop - 1]):
            return None
        span = starts[start], self._ends[stop - 1]
        if _inside(self.text, span[0]) or _inside(self.text, span[1]):
            return None
        return span

    def _joins(self, end, start):
        """Whether an ellipsis can stand for the text between `end` and `start`: words of
        one sentence, or whole sentences, but not the end of one with the start of the
        next - that joins what was said of one thing to another.

        Between one sentence's last word and the next one's first are the marks that
        close the one and open the other, and the text compared keeps the brackets
        among them: a part ending after ".)" still ends its sentence, and one beginning
        at "(" still begins the next."""
        stop, ends = self._sentence_end(end)
        if stop is None or stop >= start:
            return True                     # no sentence ends between them
        if not ends:
            return False
        stops, begins = self._sentences()
        last = bisect.bisect_left(stops, start) - 1     # the last to end before `start`
        return start <= begins[last] and not self.text[start:begins[last]].strip(_OPENERS)

    def _negated(self, start, stop):
        """Whether a word that says no (_NEGATION) is in text[start:stop] - found in the
        passage once, since the text between two places tried can be most of it."""
        if self._negations is None:
            self._negations = [m.start() for m in _NEGATION.finditer(self.text)]
        at = bisect.bisect_left(self._negations, start)
        return at < len(self._negations) and self._negations[at] < stop

    def _reach(self, end):
        """How far past `end`, where a part of a quotation ends, the next can begin with
        words left out between them (_joins): before this sentence ends - or anywhere,
        if this part ends it, or none ends after it."""
        stop, ends = self._sentence_end(end)
        return len(self.text) if stop is None or ends else stop

    def _sentence_end(self, end):
        """Where the sentence that `end` is in ends - its full stop, or None if no
        sentence ends after `end` - and whether `end` is at that end: nothing but the
        marks that close it between them, or `end` among those after the stop."""
        stops, begins = self._sentences()
        first = bisect.bisect_right(begins, end)
        if first == len(stops):
            return None, True
        return stops[first], _CLOSING.match(self.text, end).end() >= stops[first]

    def _sentences(self):
        """Where the passage's sentences end, at their full stops, and the next begin,
        at their first words: ([stop], [begin]), worked out when first asked for."""
        if self._stops is None:
            text = self.text
            breaks = [(m.start(), m.end()) for m in _SENTENCE.finditer(text)
                      if not m.group(1) or (text[m.end()].isupper() and not (
                          m.group(1) == "." and _abbreviated(text, m.start())))]
            self._stops = [stop for stop, _begin in breaks]
            self._begins = [begin for _stop, begin in breaks]
        return self._stops, self._begins


def _contains(text, quote):
    """Whether `quote` is word for word in `text` (see check_quotes)."""
    return _Passage(text).find(quote) is not None


# A quotation not word for word in its passage is shown where the passage comes closest
# to it - when some stretch of the passage has at least this share of its words. Not one
# of more than NEAREST_WORDS words: comparing the order of its words with a stretch's
# takes as long as the two lengths multiplied, on the main loop - ten seconds for one of
# 4,000, as an answer stuck repeating a phrase can write.
NEAREST_SHARE = 0.5
NEAREST_WORDS = 200


# A word, as nearest() counts them: what lies between spaces and dashes, so that
# "Europe—and" is the same two words as "Europe — and".
_WORD = re.compile(rf"[^\s{_DASHES}-]+")


def _words(text):
    """[(word as quotations are compared, start, end)] of `text`."""
    out = []
    for match in _WORD.finditer(text or ""):
        word = _plain(match.group()).strip(".,;:!?'\"()[]-")
        if word:
            out.append((word, match.start(), match.end()))
    return out


def nearest(passage, quote):
    """The words of `passage`, as it has them, that come closest to `quote`, and the
    share of the quotation's words they hold - (None, 0.0) for none with NEAREST_SHARE,
    or for a quotation of more than NEAREST_WORDS words.

    What a model gets wrong in a quotation is mostly a word changed, added or left out,
    or two sentences run together, so the stretch of the passage the length of the
    quotation, with room for a few words more, that has the most of its words is where
    it was quoting from. Words like "the" and "they" count for little: every stretch has
    some. Of stretches with as many of its words, the one with most of them in the
    quotation's order: "the pope crowned the emperor" and "the emperor crowned himself
    before the pope" have the same words, and only one is what was quoted.
    """
    span, share = _nearest(passage, quote)
    return (passage[span[0]:span[1]] if span else None), share


def _nearest(passage, quote):
    """nearest(), as ((start, end) of those words in `passage`, share)."""
    wanted = [w for part in _ELLIPSIS.split(quote or "") for w, _s, _e in _words(part)]
    if not wanted or len(wanted) > NEAREST_WORDS:
        return None, 0.0
    need = Counter(wanted)

    def weight(word):
        return 1 if word in STOPWORDS else 10
    total = sum(weight(w) for w in wanted)
    words = _words(passage)
    # Room for words left out, and where an ellipsis says so, for many.
    width = len(wanted) + 3 + len(wanted) // 3
    if _ELLIPSIS.search(quote):
        width += 3 * len(wanted)
    have, score, firsts, best_score = Counter(), 0, [], 0
    for i, (word, _s, _e) in enumerate(words):
        if have[word] < need[word]:
            score += weight(word)
        have[word] += 1
        if i >= width:
            gone = words[i - width][0]
            have[gone] -= 1
            if have[gone] < need[gone]:
                score -= weight(gone)
        if score > best_score:
            firsts, best_score = [max(0, i - width + 1)], score
        elif score == best_score and firsts:
            firsts.append(max(0, i - width + 1))
    if not firsts or best_score < NEAREST_SHARE * total:
        return None, 0.0
    # Each such stretch, less the words at either end it would hold as many without;
    # then the first with the most of the quotation in its order, worked out once for
    # each run of words: where a passage says one thing over and over, thousands of
    # stretches are the same words, and each was compared anew.
    stretches, orders = {}, {}
    for first in dict.fromkeys(firsts):
        low, high = first, min(first + width, len(words))
        have = Counter(word for word, _s, _e in words[low:high])
        while high > low and have[words[high - 1][0]] > need[words[high - 1][0]]:
            have[words[high - 1][0]] -= 1
            high -= 1
        while high > low and have[words[low][0]] > need[words[low][0]]:
            have[words[low][0]] -= 1
            low += 1
        key = (words[low][1], words[high - 1][2])
        if key not in stretches:
            run = tuple(word for word, _s, _e in words[low:high])
            if run not in orders:
                orders[run] = _in_order(run, wanted, weight)
            stretches[key] = orders[run]
    start, end = max(stretches, key=stretches.get)
    while start < end and passage[start] in ".,;:!?":
        start += 1
    while end > start and passage[end - 1] in ".,;:!?":
        end -= 1
    return (start, end), best_score / total


def _in_order(words, wanted, weight):
    """How much of `wanted` `words` have in its order: the weight of the longest run of
    its words, not necessarily together, that both have in that order."""
    previous = [0] * (len(wanted) + 1)
    for word in words:
        current = [0]
        for j, other in enumerate(wanted):
            current.append(previous[j] + weight(word) if word == other
                           else max(previous[j + 1], current[j]))
        previous = current
    return previous[-1]


def check_quotes(answer, passages, question=None, strict=True):
    """Every quotation in `answer`, checked against the passages it was given.

    [{quote, cited: [numbers after it], found: the passage it is in or None, span,
    ok, start, end: where its citations end in `answer`, near}]. span: [start, end]
    of the words it was found in, in passage `found`'s text, or None. ok: word for
    word in a passage it cites - or, citing none, in any. near, for one not ok: where
    to see it - {passage, text: the passage's own words, span: where they are in its
    text} - where it was found, or else came closest (see nearest), the passages it
    cites first; None if none came close.

    Word for word is the same words in the same order - case, spacing, quotation marks
    and dashes aside - where an ellipsis marks words left out, each stretch between
    ellipses beginning and ending where a word of the passage does: "legal in Ireland"
    is not in "illegal in Ireland", nor "of 12" in "of 125,000", nor "violent protest"
    in "non-violent protest", nor "40 °C" in "−40 °C". An ellipsis can leave out words
    of one sentence, or whole sentences, but not the end of one sentence with the start
    of the next, and at least PART_WORDS words, as written (_word_count), stand between
    it and the next ellipsis, or either end: a word on its own is found almost
    anywhere, and words joined across sentences say what the passage does not - "Smith
    was … found guilty" is not word for word in "Smith was not guilty. Jones was found
    guilty", though each part of it is there.

    Not everything in quotation marks is quoted from the passages, and what is not is
    left alone - not checked, not marked, not counted among the quotations checked: a
    word or two (_word_count), which is a term; a passage's title or section heading,
    or part of one, which the model is shown in quotation marks (research_context)
    and names the passage by; and with nothing cited after it, the user's own
    `question`, or words of it, quoted back, and unless `strict`, what is under the
    heading "Not from the encyclopedia" (_own_sections), where an answer that is not
    Strict says what it adds of its own. Either, cited, is said to be the passage's,
    and is checked. A Strict answer is to have nothing of its own, so nothing in it is
    set apart: a heading of that kind in it is not taken at its word.
    """
    answer = answer or ""
    names = [_Passage(name) for passage in passages
             for name in (passage.get("title"), passage.get("heading")) if name]
    texts = [_Passage(passage["text"]) for passage in passages]
    own = [] if strict else _own_sections(answer)
    out = []
    for match in _QUOTED.finditer(answer):
        *quoted, citations = match.groups()
        if not citations and any(start <= match.start() < end for start, end in own):
            continue
        quote = next(part for part in quoted if part is not None).strip()
        if (_word_count(quote) < 3 or any(name.find(quote) for name in names)
                or (question and not citations and _contains(question, quote))):
            continue
        numbers = cited(citations, len(passages))
        found = span = None
        for n in numbers + [n for n in range(1, len(passages) + 1) if n not in numbers]:
            span = texts[n - 1].find(quote)
            if span:
                found = n
                break
        ok = found is not None and (not numbers or found in numbers)
        out.append({"quote": quote, "cited": numbers, "found": found,
                    "span": list(span) if span else None, "ok": ok,
                    "start": match.start(), "end": match.end(),
                    "near": None if ok else _near(quote, numbers, found, span, passages)})
    return out


def _near(quote, numbers, found, span, passages):
    """check_quotes' `near` for a quotation that is not where it says: the words it was
    found in, under another number - those, not the stretch nearest() would choose,
    which can be another sentence with the same words - or else where the passages it
    cites, then the rest, come closest to it."""
    if found:
        return {"passage": found, "text": passages[found - 1]["text"][span[0]:span[1]],
                "span": list(span)}
    best, best_share = None, 0.0
    for n in numbers + [n for n in range(1, len(passages) + 1) if n not in numbers]:
        text = passages[n - 1]["text"]
        where, share = _nearest(text, quote)
        if share > best_share:
            best = {"passage": n, "text": text[where[0]:where[1]], "span": list(where)}
            best_share = share
    return best


def plain_citations(answer):
    """`answer` with its citations in the brackets asked for: some models, gpt-oss
    above all, write 【2】 or 【2†L10-L12】 whatever they are told."""
    return re.sub(r"【\s*(\d+(?:\s*[,–-]\s*\d+)*)\s*(?:†[^】\n]{0,80})?】", r"[\1]",
                  answer or "")


def cited(answer, most=99):
    """The passage numbers an answer cites - [2], [1, 3], [4-6] - in order, once each,
    of 1 to `most`: the passages there are, past which a number means nothing. A range
    stops there - "[1-20000000]" was twenty million numbers made on the main loop, each
    looked for among the others - and a number too long to be one is none."""
    out, seen = [], set()
    for group in re.findall(r"\[(\d+(?:\s*[,–-]\s*\d+)*)\]", answer or ""):
        numbers = [int(n) if len(n) <= len(str(most)) else most + 1
                   for n in re.findall(r"\d+", group)]
        if re.search(r"[–-]", group) and len(numbers) == 2 and numbers[0] < numbers[1]:
            numbers = range(numbers[0], min(numbers[1], most) + 1)
        for n in numbers:
            if 1 <= n <= most and n not in seen:
                seen.add(n)
                out.append(n)
    return out

LIBRARIES = [
    ("EB", "Encyclopedia"),
    ("EBI", "Student Encyclopedia"),
    ("EBK", "Elementary Encyclopedia"),
]
LIBRARY_NAMES = dict(LIBRARIES)

# What of one article goes with a question about it. Most articles fit whole; the
# longest ("Europe, history of") is 1.6 MB of HTML, and for those the sections that
# best match the question are chosen.
ARTICLE_CONTEXT_CHARS = 40000
SUMMARY_CHARS = 320

# Index weights for bm25: an article whose title matches beats one whose section
# heading does, which beats one that merely mentions the words.
WEIGHTS = (10.0, 4.0, 1.0)

# Research: the passages found for one question - sections from anywhere in the three
# encyclopedias - and how much of them goes to the model. A few from each of several
# articles answer more than many from one.
RESEARCH_PASSAGES = 10
RESEARCH_PER_ARTICLE = 3
RESEARCH_CHARS = 24000
# Sections that list rather than answer: a film article's credits, an article's reading
# list. They match a question's words as well as any other, and answer none of it.
NOT_ANSWERS = ("additional reading", "cast", "production notes", "academy award")

# Who an Ask Encyclopedia answer is for: which encyclopedia is preferred, then which
# next, each weighing EDITION_WEIGHTS in the ranking - the others still count, for
# what the preferred one does not cover.
AUDIENCES = {
    "adult": ("EB", "EBI", "EBK"),
    "student": ("EBI", "EB", "EBK"),
    "young": ("EBK", "EBI", "EB"),
}
AUDIENCE_NAMES = {"adult": "General reader", "student": "Student",
                  "young": "Young reader"}
EDITION_WEIGHTS = (1.0, 0.4, 0.2)


class EncyclopediaError(Exception):
    pass


# ---- reading an article's HTML ---------------------------------------------

_TITLE = re.compile(r"<title>(.*?)</title>", re.S | re.I)
_BODY_ENDS = ('<div id="cite"', 'id="articleTop"', 'id="sidebarTitleBar"')
# A picture inside the text: its thumbnail and captions, which interrupt the sentence
# around them. Pictures are shown by the viewer; the text does without them.
_ASSEMBLY = re.compile(r'<div class="assembly">.*?</ul>\s*</div>', re.S)
_HEADING = re.compile(r"<h([1-6])\b[^>]*>(.*?)</h\1\s*>", re.S | re.I)
_BLOCK = re.compile(r"</?(?:p|div|br|li|tr|h[1-6]|ul|ol|table|blockquote|dd|dt|center)"
                    r"\b[^>]*>", re.I)
_CELL = re.compile(r"</t[dh]\s*>", re.I)
_TAG = re.compile(r"<[^>]*>")
_UNFINISHED = re.compile(r"<[^>]*$")
_BINARY = re.compile(r"binaryId=(\d+)")
_MEDIA = re.compile(r"file://MEDIA/([\w.-]+)", re.I)


def title_of(page):
    found = _TITLE.search(page)
    return " ".join(html_module.unescape(found.group(1)).split()) if found else ""


def body_of(page):
    """The article itself: what lies between the page furniture above and the
    citation box below."""
    start = page.find('id="articleBody"')
    if start == -1:
        return ""
    start = page.find(">", start) + 1
    ends = [i for i in (page.find(marker, start) for marker in _BODY_ENDS) if i != -1]
    # The end markers fall after the "back to top" link has begun, leaving
    # `<a onclick="scrollToTop()" ... title="back to top"` cut off, which no parser
    # closes: as text it ended every article, and as HTML it swallowed what followed.
    return _UNFINISHED.sub("", page[start:min(ends) if ends else len(page)])


def text_of(fragment):
    text = _CELL.sub(" \t ", fragment)
    text = _BLOCK.sub("\n", text)
    text = html_module.unescape(_TAG.sub("", text))
    lines = (" ".join(line.split()) for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


# A section's contributors: links the DVD set side by side with nothing between them,
# which as text read "Blake EhrlichJohn Foot".
_AUTHORS = re.compile(r'(?:<a\b[^>]*class="authcr"[^>]*>.*?</a>\s*)+', re.S)
_AUTHOR = re.compile(r'<a\b[^>]*class="authcr"[^>]*>(.*?)</a>', re.S)


def byline(names, most=None):
    """"By A", "By A and B", "By A, B and C"; "" for nobody. Given `most`, a longer
    list ends "and 20 others" - an article on Western painting credits 23 people."""
    if not names:
        return ""
    if len(names) == 1:
        return f"By {names[0]}"
    if most and len(names) > most + 1:
        return f"By {', '.join(names[:most])} and {len(names) - most} others"
    return f"By {', '.join(names[:-1])} and {names[-1]}"


def with_bylines(fragment, wrap):
    """`fragment` with each run of contributor links replaced by wrap(names)."""
    def replace(match):
        names = [name for name in (text_of(n) for n in _AUTHOR.findall(match.group(0)))
                 if name]
        return wrap(names) if names else ""
    return _AUTHORS.sub(replace, fragment)


_CITE = re.compile(r'<div id="cite">.*?</ul>', re.S)
# What the DVD's own browser filled in - the product's name and the year - and the
# punctuation that went with it. Left unfilled rather than guessed.
_CITE_GAPS = (
    (re.compile(r"\s+"), " "),
    (re.compile(r"<(u|i)>\s*__CITATION_PRODUCT_NAME__\s*\.?\s*</\1>\s*\.?"), ""),
    (re.compile(r"__CITATION_PRODUCT_NAME__\s*\."), ""),
    (re.compile(r",\s*__CITATION_YEAR__"), ""),
    (re.compile(r"\(\s*__CITATION_YEAR__\s*\)\s*\.?"), ""),
    (re.compile(r"__CITATION_\w+__"), ""),
    (re.compile(r"\s+(?=[.,])"), ""),
)


def citation_of(page):
    """The page's own "To cite this page" box, as HTML, its gaps closed; "" if none."""
    found = _CITE.search(page or "")
    if not found:
        return ""
    fragment = found.group(0) + "</div>"
    for pattern, replacement in _CITE_GAPS:
        fragment = pattern.sub(replacement, fragment)
    return fragment


def contributors_of(page):
    """Everyone credited anywhere in an article, in the order first credited."""
    names = (text_of(n) for n in _AUTHOR.findall(body_of(page)))
    return list(dict.fromkeys(name for name in names if name))


# What sections_of calls the text before an article's first heading, which has none.
LEAD = "Introduction"


def sections_of(page):
    """[(heading, text)] of an article, in order, the empty ones left out. Each
    section's contributors end it as a line of their own: "By A and B"."""
    body = _ASSEMBLY.sub(" ", body_of(page))
    body = with_bylines(body, lambda names: f"<p>{html_module.escape(byline(names))}</p>")
    parts, heading, last = [], LEAD, 0
    for match in _HEADING.finditer(body):
        parts.append((heading, body[last:match.start()]))
        heading = text_of(match.group(2)) or heading
        last = match.end()
    parts.append((heading, body[last:]))
    out = []
    for heading, fragment in parts:
        text = text_of(fragment)
        if text:
            out.append((heading, text))
    return out


_PICTURE = re.compile(r"AssemblyIdentifier\?assemblyId=(\d+).*?binaryId=(\d+)", re.S)
_FILM = re.compile(r"MultimediaAssemblyIdentifier\?assemblyId=(\d+)")
_CAPTION = re.compile(r'<li class="thumbcap">(.*?)</li>', re.S)


def section_media(page):
    """[(pictures, films)] for each of sections_of(page)'s sections: the pictures
    shown in it, as [(assembly, picture, caption)], and the films it links to, as
    [assembly]. [] if the article cannot be split the same way twice."""
    body = body_of(page)
    parts, last = [], 0
    for match in _HEADING.finditer(body):
        parts.append(body[last:match.start()])
        last = match.end()
    parts.append(body[last:])
    out = []
    for fragment in parts:
        if not text_of(_ASSEMBLY.sub(" ", fragment)):
            continue                    # sections_of leaves the empty ones out too
        pictures = []
        for block in _ASSEMBLY.finditer(fragment):
            found = _PICTURE.search(block.group(0))
            if found and "MultimediaAssemblyIdentifier" not in found.group(0):
                caption = _CAPTION.search(block.group(0))
                pictures.append((int(found.group(1)), int(found.group(2)),
                                 text_of(caption.group(1)) if caption else ""))
        films = list(dict.fromkeys(int(i) for i in _FILM.findall(fragment)))
        out.append((pictures, films))
    return out if len(out) == len(sections_of(page)) else []


def summary_of(sections, limit=SUMMARY_CHARS):
    """The opening of an article, cut at a sentence where one ends in time."""
    if not sections:
        return ""
    text = " ".join(sections[0][1].split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    stop = cut.rfind(". ")
    if stop > limit // 2:
        return cut[:stop + 1]
    return cut.rsplit(" ", 1)[0] + "…"


# ---- search queries --------------------------------------------------------

STOPWORDS = set("""
a about above after again against all am an and any are as at be because been before
being below between both but by can could did do does doing down during each few for
from further had has have having he her here hers him his how i if in into is it its
itself me more most my no nor not of off on once only or other our out over own same she
should so some such than that the their them then there these they this those through
to too under until up very was we were what when where which while who whom why will
with would you your tell explain describe please know much many
""".split())


def query_terms(text):
    """The words of `text` worth searching for, lower-cased, in order, once each."""
    out = []
    for word in re.findall(r"\w+", (text or "").lower()):
        if (len(word) > 1 or word.isdigit()) and word not in STOPWORDS and word not in out:
            out.append(word)
    return out


def fts_query(terms, any_of=False):
    """An FTS5 query for `terms`: all of them, or with any_of, any."""
    quoted = ['"' + term.replace('"', '""') + '"' for term in terms]
    return (" OR " if any_of else " ").join(quoted)


# ---- spelling --------------------------------------------------------------

# A word, for spelling: letters only, as the index's tokenizer splits them - "don't" is
# "don" and "t", and "1066" is not one.
_SPELT = re.compile(r"[^\W\d_]+")
# What the words to spell by are gathered with: a third quicker over the forty
# megabytes of titles and openings, and what has a digit or an underscore in it is left
# out after, once for each way it is written.
_GATHERED = re.compile(r"\w+")
# Other spellings offered for a search, nearest first.
MAX_SPELLINGS = 6
# The rows of articles read at a time, for the words of their titles and openings: the
# database's lock, which every search takes, is let go of between them.
WORDS_BATCH = 5000
# The most keys one lookup in the words brings back (see dictionaries.SOUND_ROWS).
SOUND_ROWS = 5000
# As often as a word need be in the titles, headings and openings to be as common as
# can be, for spelling (spelling.ranked): a name in a hundred is no misspelling.
COMMONEST = 100


def spelling_key(word):
    """A word's key for spelling: as a dictionary's headword is folded (case, accents),
    so that the encyclopedia's words are compared as the dictionaries' are."""
    return fold(word)


# ---- the import ------------------------------------------------------------

def _create(db):
    db.executescript("""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE articles (
            id INTEGER PRIMARY KEY, library TEXT, title TEXT, summary TEXT,
            image INTEGER, first_section INTEGER, sections INTEGER, page BLOB);
        CREATE INDEX articles_title ON articles (title COLLATE NOCASE);
        CREATE TABLE sections (id INTEGER PRIMARY KEY, article INTEGER, heading TEXT);
        CREATE TABLE assemblies (
            id INTEGER, kind TEXT, title TEXT, caption TEXT, credit TEXT,
            image INTEGER, media TEXT, page BLOB, PRIMARY KEY (kind, id));
        CREATE TABLE images (id INTEGER PRIMARY KEY, offset INTEGER, length INTEGER);
        CREATE TABLE media (name TEXT PRIMARY KEY, path TEXT);
        CREATE VIRTUAL TABLE text USING fts5(
            title, heading, body, content='',
            tokenize='porter unicode61 remove_diacritics 2');
    """)


def _assembly_row(key, kind, value):
    page = unpack(value)
    body = body_of(page)
    image = _BINARY.search(body)
    media = _MEDIA.search(body)
    paragraphs = re.findall(r"<p\b[^>]*>(.*?)</p>", body, re.S | re.I)
    credits = re.findall(r"<i\b[^>]*>(.*?)</i>", body, re.S | re.I)
    caption = text_of(paragraphs[0]).replace("↵", " ") if paragraphs else ""
    return (key, kind, title_of(page), " ".join(caption.split()),
            text_of(credits[-1]) if credits else "",
            int(image.group(1)) if image else None,
            media.group(1) if media else None, value)


def _remove(paths_):
    """Remove each of `paths_`, whatever is or is not there."""
    for path in paths_:
        try:
            os.unlink(path)
        except OSError:
            pass


def import_dvd(dvd, dest=None, progress=None, cancel=None, building=None):
    """Build the database from the DVD folder `dvd`. Returns what it holds.

    `progress(fraction, message)` is called as it goes; `cancel`, a threading.Event,
    stops it - at the next article, the next caption, or within whatever the database
    is doing, the search index's last optimisation too, which takes a while of its
    own. The database is built beside its final name, and moved into place only when
    complete: an import stopped half way, or that fails, leaves the previous one in
    use, and what it had built is removed.
    """
    dest = dest or os.path.join(DATA_DIR, DATABASE)
    progress = progress or (lambda fraction, message: None)
    dvd = os.path.abspath(os.path.expanduser(dvd))
    paths.own_folder(os.path.dirname(dest))
    # A file of its own name to build in (atomic.temp_beside), unless given one: two
    # imports never share one, and sqlite takes the empty file for a new database.
    building = building or str(atomic.temp_beside(dest))

    def stopped():
        return cancel is not None and cancel.is_set()

    def go_on():
        if stopped():
            raise EncyclopediaError("Import cancelled")

    tables = {lib: Table(dvd, "ARTICLE_DATA", f"articledb/{lib}") for lib, _ in LIBRARIES}
    pictures = Table(dvd, "IMAGE_DATA", "imagedb/IMAGE")
    if pictures.lob_path() is None:
        raise EncyclopediaError("IMAGE_DATA must be a folder, as it is on the DVD, so "
                                "that pictures can be read from it directly")

    db = sqlite3.connect(building)
    try:
        # A statement running as the import is stopped is interrupted: it raises
        # OperationalError, which is said below to be the stop it is.
        db.set_progress_handler(stopped, 10000)
        db.executescript("PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;")
        _create(db)
        counts = {}

        progress(0.0, "Reading the picture index…")
        rows = pictures.rows()
        db.executemany("INSERT INTO images VALUES (?, ?, ?)", rows)
        counts["images"] = len(rows)
        go_on()

        # Escaped: a folder named "... [2015]" was a pattern, and matched no film.
        found = sorted(glob.glob(os.path.join(glob.escape(dvd), "MEDIA*_DATA",
                                              "multimedia", "*")))
        db.executemany("INSERT OR IGNORE INTO media VALUES (?, ?)",
                       [(os.path.basename(p), os.path.relpath(p, dvd)) for p in found])
        counts["media"] = len(found)

        progress(0.01, "Reading pictures' and films' captions…")
        for kind, name in (("image", "ASSEMBLY"), ("media", "MULTIMEDIAASSEMBLY")):
            table = Table(dvd, "INSTALL_DATA", f"installdb/{name}")
            batch = []
            for key, value in table.values():
                go_on()
                batch.append(_assembly_row(key, kind, value))
            db.executemany("INSERT INTO assemblies VALUES (?, ?, ?, ?, ?, ?, ?, ?)", batch)
            counts[name.lower()] = len(batch)

        go_on()
        planned = {lib: table.rows() for lib, table in tables.items()}
        total = sum(length for rows in planned.values() for _k, _o, length in rows) or 1
        done, section_id = 0, 0
        started = time.monotonic()
        for library, label in LIBRARIES:
            articles, sections, text = [], [], []
            count = 0
            for key, value in tables[library].values(planned[library]):
                go_on()
                page = unpack(value)
                title = title_of(page)
                parts = sections_of(page)
                image = _BINARY.search(body_of(page))
                articles.append((key, library, title, summary_of(parts),
                                 int(image.group(1)) if image else None,
                                 section_id + 1, len(parts), value))
                for heading, body in parts:
                    section_id += 1
                    sections.append((section_id, key, heading))
                    text.append((section_id, title, heading, body))
                count += 1
                done += len(value)
                if len(articles) >= 500:
                    _flush(db, articles, sections, text)
                    elapsed = time.monotonic() - started
                    left = elapsed * (total - done) / done
                    progress(0.02 + 0.93 * done / total,
                             f"{label}: {count:,} articles… about "
                             f"{max(1, round(left / 60))} min left")
            _flush(db, articles, sections, text)
            counts[library] = count

        progress(0.96, "Optimising the search index…")
        db.execute("INSERT INTO text (text) VALUES ('optimize')")
        meta = dict(counts, schema=SCHEMA, dvd=dvd,
                    imported=time.strftime("%Y-%m-%d %H:%M"))
        db.executemany("INSERT INTO meta VALUES (?, ?)",
                       [(k, str(v)) for k, v in meta.items()])
        db.commit()
        go_on()
    except BaseException as e:
        db.close()
        if os.path.exists(building):
            os.unlink(building)
        if stopped() and not isinstance(e, EncyclopediaError):
            raise EncyclopediaError("Import cancelled") from e
        raise
    db.close()
    atomic.replace(building, dest)          # flushed, in place, and its folder flushed
    progress(1.0, "Done")
    return meta


def _flush(db, articles, sections, text):
    db.executemany("INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?, ?)", articles)
    db.executemany("INSERT INTO sections VALUES (?, ?, ?)", sections)
    db.executemany("INSERT INTO text (rowid, title, heading, body) VALUES (?, ?, ?, ?)",
                   text)
    articles.clear()
    sections.clear()
    text.clear()


# ---- reading ---------------------------------------------------------------

def _sniff(data):
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    return "application/octet-stream"


class Encyclopedia:
    """The imported encyclopedia, and the DVD folder its pictures and films are in."""

    def __init__(self, config, data_dir=DATA_DIR):
        self.config = config
        self.path = os.path.join(data_dir, DATABASE)
        self._lock = threading.RLock()
        self._db = None
        self._meta = None
        self.importing = None       # (fraction, message) while an import runs
        # The import running: the event that stops it, and one set once it has ended
        # and cleaned up after itself (see stop_import).
        self._stop = None
        self._ended = threading.Event()
        # The files the import under way builds in (import_from), for stop_import to
        # remove: each a name of its own.
        self._partial = ()
        self._ended.set()
        # The words of the titles, headings and openings, for spelling (_words): an
        # in-memory database, made at the first search that needs it.
        self._words = None
        self._words_lock = threading.Lock()

    # ---- the database -----------------------------------------------------

    def _connection(self):
        with self._lock:
            if self._db is None:
                if not os.path.exists(self.path):
                    raise EncyclopediaError("The encyclopedia has not been imported yet "
                                            "- see Settings > Reference")
                # Percent-encoded: in a URI "#" begins a fragment, "?" the query and "%"
                # an escape, so a path with one in it named another file, or none.
                uri = pathlib.Path(os.path.abspath(self.path)).as_uri() + "?mode=ro"
                db = sqlite3.connect(uri, uri=True, check_same_thread=False)
                try:
                    meta = dict(db.execute("SELECT key, value FROM meta"))
                except BaseException:
                    db.close()                  # not left open behind the error
                    raise
                if meta.get("schema") != str(SCHEMA):
                    db.close()
                    raise EncyclopediaError("The encyclopedia import is from an older "
                                            "version of the app - import it again in "
                                            "Settings > Reference")
                self._db, self._meta = db, meta
            return self._db

    def close(self):
        """Let go of the database, so a new import can take its place - and of the
        words gathered from it."""
        with self._lock:
            if self._db is not None:
                self._db.close()
            self._db, self._meta = None, None
        with self._words_lock:
            if self._words is not None:
                self._words.close()
            self._words = None

    def status(self):
        """What has been imported, or None. Asked on the main loop (available, describe):
        once the database is open, without its lock, which a search in another window
        holds for as long as its query takes."""
        db, meta = self._db, self._meta
        if db is not None and meta is not None:
            return dict(meta)
        try:
            self._connection()
        except (EncyclopediaError, sqlite3.Error):
            return None
        return dict(self._meta)

    def available(self):
        return self.status() is not None

    def describe(self):
        """One line: what has been imported, and whether Ruffle can play the
        animations - for Settings and Diagnostics."""
        from . import ruffle
        status = self.status()
        if status is None:
            text = "not imported"
        else:
            articles = sum(int(status.get(k, 0)) for k, _name in LIBRARIES)
            text = (f"{articles:,} {'article' if articles == 1 else 'articles'}, imported "
                    f"{status.get('imported', '?')}")
        flash = ruffle.version()
        return text + (f"; Ruffle {flash}" if flash else "; Ruffle not installed")

    def _query(self, sql, args=()):
        with self._lock:
            return self._connection().execute(sql, args).fetchall()

    def dvd(self):
        """The DVD folder its pictures and films are read from: the one the import was
        made from, while it is there - and the one Settings names, once it is not.

        Settings' came first: an import made from another folder typed there, and
        Settings then cancelled, had its pictures and films looked for in the folder
        before. A copy of the DVD moved since, and Settings pointed at it, is found
        where it now is."""
        meta = self._meta if self._meta is not None else self.status()
        imported = (meta or {}).get("dvd", "")
        if imported and os.path.isdir(imported):
            return imported
        return os.path.expanduser(getattr(self.config, "encyclopedia_dir", "") or
                                  imported)

    def import_from(self, dvd, progress=None, cancel=None):
        """Import the DVD at `dvd`, replacing any earlier import once it is complete.
        `cancel`, a threading.Event, stops it; so does stop_import()."""
        self._stop = cancel = cancel or threading.Event()
        ended = self._ended = threading.Event()

        def ours():
            # Still the import under way: one let go of (stop_import) leaves the state
            # to the next, which may have begun meanwhile.
            return self._stop is cancel

        def report(fraction, message):
            if ours():
                self.importing = (fraction, message)
            if progress:
                progress(fraction, message)

        partial = ()
        try:
            report(0.0, "Starting…")
            # A copy on a share that has gone is found out before anything waits on it.
            disk.answers(dvd)
            paths.own_folder(os.path.dirname(self.path))
            # Built in a file of its own name, moved to another, and into place once the
            # old one is closed (atomic.py): never a fixed name two imports share.
            new = str(atomic.temp_beside(self.path))
            building = str(atomic.temp_beside(self.path))
            partial = self._partial = (building, new)
            try:
                meta = import_dvd(dvd, new, report, cancel, building=building)
                if cancel.is_set():
                    # Stopped, and let go of, while it was stuck on the DVD's copy: what
                    # it built since is not put in place.
                    raise EncyclopediaError("Import cancelled")
            except BaseException:
                _remove(partial)
                raise
            self.close()
            atomic.replace(new, self.path)
            return meta
        finally:
            if ours():
                self.importing = None
                self._stop = None
                self._partial = ()
            ended.set()

    def stop_import(self, wait=10):
        """Stop the import running, if one is, and wait as long as `wait` seconds for
        it to remove what it had built - for the app to quit. A thread left to run as
        the app quit was stopped in the middle, and left a database of gigabytes half
        built until the next import. One that has not stopped by then has its files
        removed all the same: it writes on to a file that is no longer there, and that
        goes with it as the app ends."""
        stop = self._stop
        if stop is None:
            return
        stop.set()
        if not self._ended.wait(wait):
            # Stuck - reading the DVD's copy on a share that has gone, say - and let go
            # of: its files go, and it is over as far as anything here is concerned, so
            # that the next import, or the app quitting, need not wait for it. Nothing
            # it builds later is put in place (import_from).
            self._remove_partial()
            if self._stop is stop:
                self.importing = None
                self._stop = None
                self._partial = ()

    def _remove_partial(self):
        """The files the import under way builds in, removed (stop_import)."""
        _remove(self._partial)

    # ---- articles ---------------------------------------------------------

    def article(self, ident):
        """{id, library, title, summary, image, first_section, sections, page}."""
        rows = self._query("SELECT id, library, title, summary, image, first_section, "
                           "sections, page FROM articles WHERE id = ?", (int(ident),))
        if not rows:
            return None
        keys = ("id", "library", "title", "summary", "image", "first_section",
                "sections", "page")
        article = dict(zip(keys, rows[0]))
        article["page"] = unpack(article["page"])
        article["library_name"] = LIBRARY_NAMES.get(article["library"], "Encyclopedia")
        return article

    def search(self, query, limit=10):
        """The articles that best answer `query`: [{id, library, title, summary,
        image}], an article titled exactly that first, then by how well its best
        section matches - every word worth searching for, and failing that, any."""
        terms, ways = query_terms(query), (False, True)
        if not terms:
            # Made only of words too common or too short to search for by themselves -
            # "The Who", "It" - it is searched for as it is: all of its words, since any
            # one of them alone is in nearly every section.
            terms, ways = list(dict.fromkeys(re.findall(r"\w+", query.lower()))), (False,)
        wanted = " ".join(query.split())
        ranked = []
        # Several articles can share a title - Rome is a city in Italy, Georgia and New
        # York - and the one wanted is nearly always the one with the most to say.
        for row in self._query("SELECT id FROM articles WHERE title = ? COLLATE NOCASE "
                               "ORDER BY length(page) DESC", (wanted,)):
            ranked.append(row[0])
        for any_of in ways:
            if not terms or len(ranked) >= limit:
                break
            # bm25() cannot be used in an aggregate: rank sections first, then
            # keep each article's best.
            rows = self._query(
                "SELECT sections.article, min(found.score) AS best FROM ("
                "  SELECT rowid, bm25(text, ?, ?, ?) AS score FROM text"
                "  WHERE text MATCH ? ORDER BY score LIMIT ?) AS found "
                "JOIN sections ON sections.id = found.rowid "
                "GROUP BY sections.article ORDER BY best LIMIT ?",
                (*WEIGHTS, fts_query(terms, any_of), limit * 20, limit * 3))
            for article, _score in rows:
                if article not in ranked:
                    ranked.append(article)
        out = []
        for ident in ranked[:limit]:
            row = self._query("SELECT id, library, title, summary, image FROM articles "
                              "WHERE id = ?", (ident,))[0]
            out.append(dict(zip(("id", "library", "title", "summary", "image"), row),
                            library_name=LIBRARY_NAMES.get(row[1], "Encyclopedia")))
        return out

    # ---- spelling -----------------------------------------------------------

    def find(self, query, limit=10, status=None):
        """search(), with a misspelt word put right: {"query": what was searched for -
        `query`, or `query` put right - "results": what search() found for it,
        "spellings": [other queries it may have been meant as, nearest first]}.

        A word worth searching for that nothing in the index has is taken for a
        misspelling, and put right when it is clearly one (spelling.clear). Otherwise
        `query` is searched for as it is, and what it may have been meant as offered.
        `status(message)` is told when the words to spell by are first gathered, which
        takes a few seconds, once a run."""
        query = " ".join((query or "").split())
        fixed, spellings = self._spelt(query, status)
        if fixed is not None:
            results = self.search(fixed, limit=limit)
            if results:
                return {"query": fixed, "results": results, "spellings": spellings}
            spellings = [fixed] + spellings
        return {"query": query, "results": self.search(query, limit=limit),
                "spellings": spellings}

    def _spelt(self, query, status=None):
        """(`query` with each misspelt word put right, or None if any is not clearly
        meant as another; [other queries it may have been meant as]) - (None, []) for
        one with no word the index has never seen."""
        worth = set(query_terms(query)) or {w.lower() for w in _SPELT.findall(query)}
        choices = []
        for match in _SPELT.finditer(query):
            word = match.group()
            if word.lower() not in worth or not spelling.most(spelling_key(word)) \
                    or self._known(word.lower()):
                continue
            if self._words is None and status:
                status("Gathering the encyclopedia's words, to check the spelling… "
                       "(once a run)")
            near = self.spellings(word)
            if near:
                choices.append((match, near, spelling.clear(near, spelling_key(word))))
        if not choices:
            return None, []

        def written(words):
            """`query` with each misspelt word as `words` has it."""
            out, last = [], 0
            for (match, _near, _meant), word in zip(choices, words):
                out.append(query[last:match.start()] + word)
                last = match.end()
            return "".join(out) + query[last:]

        best = [(meant or near[0]).word for _match, near, meant in choices]
        # The others offered: the first word not clearly meant - or, all of them clear,
        # the first with others near it - spelt each other way, the rest at their best.
        varied = next((i for i, (_m, _n, meant) in enumerate(choices) if meant is None),
                      0)
        others = []
        for suggestion in choices[varied][1]:
            words = list(best)
            words[varied] = suggestion.word
            others.append(written(words))
        clear_all = all(meant is not None for _m, _n, meant in choices)
        fixed = written(best) if clear_all else None
        others = [q for q in dict.fromkeys(others) if q != fixed][:MAX_SPELLINGS]
        return fixed, others

    def _known(self, word):
        """Whether anything in the index has `word` - or a word of its stem."""
        return bool(self._query("SELECT 1 FROM text WHERE text MATCH ? LIMIT 1",
                                (fts_query([word]),)))

    def spellings(self, word, limit=MAX_SPELLINGS):
        """[spelling.Suggestion] of the words of the titles, headings and openings that
        `word` may be a misspelling of, nearest first, as many as are offered."""
        key = spelling_key(word)
        if not spelling.most(key):
            return []
        with self._words_lock:
            db = self._words_db()
            found = {}
            near = sorted(spelling.variants(key))
            for start in range(0, len(near), 500):
                chunk = near[start:start + 500]
                found.update((k, (w, n)) for k, w, n in db.execute(
                    f"SELECT key, word, count FROM words "
                    f"WHERE key IN ({','.join('?' * len(chunk))})", chunk))
            codes = sorted(spelling.sound_variants(spelling.sound(key)))
            shortest, longest = spelling.lengths(key)
            for start in range(0, len(codes), 500):
                chunk = codes[start:start + 500]
                for k, w, n in db.execute(
                        f"SELECT key, word, count FROM words "
                        f"WHERE sound IN ({','.join('?' * len(chunk))}) "
                        f"AND length(key) BETWEEN ? AND ? LIMIT ?",
                        (*chunk, shortest, longest, SOUND_ROWS)):
                    found.setdefault(k, (w, n))
        return spelling.offered(spelling.ranked(key, found, word,
                                                commonest=COMMONEST))[:limit]

    def _words_db(self):
        """The words of every title, heading and opening, each by its key with how it
        is most often written, how often it is, and its sound - an in-memory database,
        made once a run, at the first search that needs it. Called with _words_lock.

        Not of the articles' whole text: that is in the index only as stems ("receiv"),
        which are no use to offer, and reading it again would take minutes. Titles and
        openings have the words searched for - names, places, things - and most of the
        common ones besides."""
        if self._words is not None:
            return self._words
        forms = Counter()
        last = 0
        while True:
            rows = self._query("SELECT id, title, summary FROM articles WHERE id > ? "
                               "ORDER BY id LIMIT ?", (last, WORDS_BATCH))
            if not rows:
                break
            # In one piece: a call each was most of the time this takes.
            forms.update(_GATHERED.findall("\n".join(
                f"{title or ''}\n{summary or ''}" for _ident, title, summary in rows)))
            last = rows[-1][0]
        for heading, count in self._query("SELECT heading, COUNT(*) FROM sections "
                                          "GROUP BY heading"):
            for word in _GATHERED.findall(heading or ""):
                forms[word] += count
        words = {}                      # key -> [count, most often written, its count]
        for form, count in forms.items():
            if not _SPELT.fullmatch(form):
                continue
            key = spelling_key(form)
            if len(key) < 2:
                continue
            entry = words.get(key)
            if entry is None:
                words[key] = [count, form, count]
            else:
                entry[0] += count
                if count > entry[2]:
                    entry[1], entry[2] = form, count
        keys = list(words)
        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.execute("CREATE TABLE words (key TEXT PRIMARY KEY, word TEXT, count INTEGER, "
                   "sound TEXT)")
        for start in range(0, len(keys), 20000):
            chunk = keys[start:start + 20000]
            db.executemany("INSERT INTO words VALUES (?, ?, ?, ?)",
                           [(key, words[key][1], words[key][0], code) for key, code
                            in zip(chunk, spelling.sounds(chunk))])
        db.execute("CREATE INDEX words_sound ON words (sound)")
        self._words = db
        return db

    def sections(self, article):
        return sections_of(article["page"])

    def gather(self, question, also=None, queries=(), titles=(), audience="adult",
               exclude=(), limit=RESEARCH_PASSAGES, budget=RESEARCH_CHARS):
        """The sections anywhere in the encyclopedia that best answer `question`.

        Several searches, their rankings fused: the question's own words; `queries`,
        the searches a model planned for it; and `titles`, the articles it expects to
        cover it, whose opening and best-matching section count as found. Given `also`,
        the question before, sections matching words of both are searched for first, so
        a follow-up like "and how did it end?" still finds its subject. Each search
        ranks by any of its words: bm25 already prefers sections with more of them, and
        rarer ones, and the title weighs most - requiring all of them favoured long
        sections that happen to use every word, six yearbook summaries of "London in
        194x" ahead of the Great Fire of London's own article.

        `audience` decides which encyclopedia is preferred (AUDIENCES); the others count
        for less, not nothing. At most RESEARCH_PER_ARTICLE sections from one article,
        none of `exclude` - (article, section) pairs already found.

        [{article, title, library, library_name, contributors, heading, section, text,
        pictures: [(assembly, picture, caption)], credits: {assembly: credit}, films:
        [{assembly, title, caption, credit, media, image}]}], best first, the texts
        sharing `budget` characters.
        """
        terms = query_terms(question)
        searches = []
        earlier = [t for t in query_terms(also) if t not in terms]
        if terms and earlier:
            searches.append(f"({fts_query(terms, any_of=True)}) AND "
                            f"({fts_query(earlier, any_of=True)})")
        if terms:
            searches.append(fts_query(terms, any_of=True))
        for query in queries:
            words = query_terms(query)
            if words:
                searches.append(fts_query(words, any_of=True))
        weights = dict(zip(AUDIENCES.get(audience, AUDIENCES["adult"]), EDITION_WEIGHTS))
        scores, about = {}, {}

        def score(key, rank, library, heading):
            if key in exclude or (heading or "").lower().startswith(NOT_ANSWERS):
                return
            scores[key] = scores.get(key, 0.0) + weights.get(library, 0.3) / (10 + rank)
            about[key] = library

        for search in searches:
            rows = self._query(
                "SELECT sections.article, found.id - articles.first_section, "
                "sections.heading, articles.library FROM ("
                "  SELECT rowid AS id, bm25(text, ?, ?, ?) AS score FROM text"
                "  WHERE text MATCH ? ORDER BY score LIMIT ?) AS found "
                "JOIN sections ON sections.id = found.id "
                "JOIN articles ON articles.id = sections.article ORDER BY found.score",
                (*WEIGHTS, search, limit * 6))
            for rank, (article, section, heading, library) in enumerate(rows):
                score((article, section), rank, library, heading)
        any_word = fts_query(terms + earlier, any_of=True) if terms + earlier else None
        for title in titles:
            for ident, library, first, count in self._query(
                    "SELECT id, library, first_section, sections FROM articles "
                    "WHERE title = ? COLLATE NOCASE ORDER BY length(page) DESC LIMIT 2",
                    (" ".join((title or "").split()),)):
                score((ident, 0), 0, library, "")
                if any_word and count > 1:
                    best = self._query(
                        "SELECT rowid FROM text WHERE text MATCH ? AND rowid BETWEEN ? "
                        "AND ? ORDER BY bm25(text, ?, ?, ?) LIMIT 1",
                        (any_word, first + 1, first + count - 1, *WEIGHTS))
                    if best:
                        heading = self._query("SELECT heading FROM sections WHERE id = ?",
                                              (best[0][0],))[0][0]
                        score((ident, best[0][0] - first), 1, library, heading)

        chosen, per_article = [], {}
        for key in sorted(scores, key=scores.get, reverse=True):
            if per_article.get(key[0], 0) >= RESEARCH_PER_ARTICLE:
                continue
            chosen.append(key)
            per_article[key[0]] = per_article.get(key[0], 0) + 1
            if len(chosen) >= limit:
                break
        return self._passages(chosen, budget)

    def _passages(self, chosen, budget):
        """The (article, section) pairs `chosen`, as passages sharing `budget`."""
        from ..websearch import _cut, _share
        passages, pages = [], {}
        for ident, section in chosen:
            if ident not in pages:
                article = self.article(ident)
                pages[ident] = (article, self.sections(article),
                                section_media(article["page"]))
            article, sections, media = pages[ident]
            if section >= len(sections):
                continue
            pictures, films = media[section] if media else ([], [])
            passages.append({
                "article": ident, "title": article["title"] or "(untitled)",
                "library": article["library"], "library_name": article["library_name"],
                "contributors": contributors_of(article["page"]),
                "heading": sections[section][0], "section": section,
                "text": sections[section][1], "pictures": pictures,
                "credits": {a: self.credit(a) for a, _picture, _caption in pictures},
                "films": [film for film in (self._film(a) for a in films) if film]})
        for passage, share in zip(passages, _share([len(p["text"]) for p in passages],
                                                   budget)):
            cut = _cut(passage["text"], share)
            passage["text"] = cut + (" […]" if len(cut) < len(passage["text"]) else "")
        return passages

    def _film(self, ident):
        film = self.assembly(ident, "media")
        if film is None or not film["media"]:
            return None
        return {"assembly": ident, "title": film["title"], "caption": film["caption"],
                "credit": film["credit"], "media": film["media"], "image": film["image"]}

    def context(self, ident, question=None, budget=ARTICLE_CONTEXT_CHARS):
        """An article as text for the model. Whole when it fits in `budget`; otherwise
        its introduction and the sections that best match `question`, in the order
        they come in the article, with the headings of the rest listed."""
        article = self.article(ident)
        if article is None:
            return ""
        sections = self.sections(article)
        heading = (f'Article "{article["title"]}" from the {article["library_name"]} '
                   f"(2015):")
        blocks = [f"## {name}\n{text}" for name, text in sections]
        if sum(len(b) + 2 for b in blocks) <= budget:
            return heading + "\n\n" + "\n\n".join(blocks)

        order = [0]
        terms = query_terms(question)
        if terms:
            first = article["first_section"]
            rows = self._query(
                "SELECT rowid FROM text WHERE text MATCH ? AND rowid BETWEEN ? AND ? "
                "ORDER BY bm25(text, ?, ?, ?)",
                (fts_query(terms, any_of=True), first, first + len(sections) - 1,
                 *WEIGHTS))
            order += [rowid - first for (rowid,) in rows]
        order += range(len(sections))
        chosen, used = set(), 0
        for index in order:
            if index in chosen or index >= len(blocks):
                continue
            if used + len(blocks[index]) > budget:
                if not chosen:
                    blocks[index] = blocks[index][:budget] + " […]"
                else:
                    continue
            chosen.add(index)
            used += len(blocks[index]) + 2
        kept = [blocks[i] for i in sorted(chosen)]
        left = [sections[i][0] for i in range(len(sections)) if i not in chosen]
        note = ("\n\n(Too long to give whole. Sections left out: "
                + "; ".join(left) + ")") if left else ""
        return heading + "\n\n" + "\n\n".join(kept) + note

    # ---- pictures, films, assemblies --------------------------------------

    def assembly(self, ident, kind="image"):
        """A picture or table's page (kind "image"), or a film's or animation's
        ("media"): the DVD numbers the two separately."""
        rows = self._query("SELECT id, kind, title, caption, credit, image, media, page "
                           "FROM assemblies WHERE kind = ? AND id = ?", (kind, int(ident)))
        if not rows:
            return None
        keys = ("id", "kind", "title", "caption", "credit", "image", "media", "page")
        assembly = dict(zip(keys, rows[0]))
        assembly["page"] = unpack(assembly["page"])
        return assembly

    def credit(self, ident, kind="image"):
        """Whom a picture or film is credited to, e.g. "© Bryan and Cherry Alexander";
        "" when the DVD names nobody."""
        rows = self._query("SELECT credit FROM assemblies WHERE kind = ? AND id = ?",
                           (kind, int(ident)))
        return (rows[0][0] or "") if rows else ""

    def image(self, ident):
        """(bytes, MIME type) of picture `ident`, read from the DVD folder - or None
        where its row does not lie within the file, or is longer than any picture is
        (MAX_VALUE). Each picture is asked for by the article's page, on the main
        loop: a row of length -1 read every gigabyte after it there."""
        rows = self._query("SELECT offset, length FROM images WHERE id = ?", (int(ident),))
        if not rows:
            return None
        offset, length = rows[0]
        path = os.path.join(self.dvd(), "IMAGE_DATA", "imagedb", "IMAGE", "lobs",
                            "CACHE_VALUE")
        try:
            with open_file(path) as f:
                size = os.fstat(f.fileno()).st_size
                if not (0 <= offset <= size and 0 <= length <= min(MAX_VALUE,
                                                                     size - offset)):
                    return None
                f.seek(offset)
                data = f.read(length)
        except (OSError, ValueError):       # ValueError: not a file (files.NotAFile)
            return None
        return data, _sniff(data)

    def has_picture(self, ident):
        """Whether picture `ident` has anything in it, by the import's index alone - the
        DVD folder, which may be on a share, is not read. The DVD keeps an entry for the
        preview of every film, sound and animation an article shows, and every one of
        them is empty: drawn as a picture, WebKit showed its broken-picture icon."""
        rows = self._query("SELECT length FROM images WHERE id = ?", (int(ident),))
        return bool(rows) and rows[0][0] > 0

    def media_path(self, name):
        """The file a film, sound or animation is in, or None."""
        rows = self._query("SELECT path FROM media WHERE name = ?", (name,))
        if not rows:
            return None
        path = os.path.join(self.dvd(), rows[0][0])
        return path if os.path.isfile(path) else None

