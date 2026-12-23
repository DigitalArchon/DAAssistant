"""The user's notes as passages for Ask Your Notes: cut at their headings, as plain
text, and the ones that fit the question best chosen.

Notesnook finds the notes (assistant/notesnook.py); what follows happens here, on this
computer. The passages are shaped as the encyclopedia's are (encyclopedia.gather), so that the
same checks of an answer's quotations and citations are made on them.
"""

import re
import time

from .encyclopedia import query_terms

PASSAGES = 10               # of one round of searches
PER_NOTE = 3
CHARS = 24_000              # of all of them together, as Ask Encyclopedia sends
SECTION_CHARS = 3_000       # a longer one is cut where a paragraph ends
LONG_LINE = 1_000           # taken a piece at a time (plain)
START = "Start"             # what a note says before its first heading
# What notes saved from here are tagged (ui/notesaving.py), and so known by: a
# conversation with a model is not something the user wrote down.
OWN_TAG = "da-assistant"
# Tags of notes that are to stay on this computer, or with a local model: DA Toolkit's
# for cases it keeps so.
LEFT_OUT = ("local-only",)

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_WORD = re.compile(r"\w+")


def searches(question, planned=(), before=None):
    """What Notesnook is asked for: the searches a model planned, whose every word a note
    must have, then any of the words of all those, and any of the question's own. A
    follow-up brings the words of the question before it."""
    out = []
    for query in planned:
        words = _searchable(query)
        if words and " ".join(words) not in out:
            out.append(" ".join(words))
    out = out[:5]
    any_of = [_searchable(" ".join(out)), _searchable(question), _searchable(before)]
    for words in any_of:
        query = " OR ".join(words[:12])
        if words and query not in out:
            out.append(query)
    return out


def _searchable(text):
    """The words of `text` Notesnook can look for: it finds parts of words of three
    letters and more, and its own signs (OR, title:, quotes) mean something to it."""
    return [word for word in query_terms(text) if len(word) > 2 and word != "or"]


def passages(notes, queries, limit=PASSAGES, budget=CHARS, exclude=()):
    """The sections of `notes` (Notesnook.find's, best first) that fit `queries` best:
    [{article: the note's id, section, title, heading, text, library_name: what is said
    of the note, ...}], best first, `budget` characters in all."""
    terms = {}
    for query in queries:
        words = _searchable(query)
        for word in words:
            # a word of a search with few words says more than one of many
            terms[word] = max(terms.get(word, 0), 1 / len(words))
    found = []
    for rank, note in enumerate(notes):
        sections = sections_of(note.get("markdown") or "")
        title = (note.get("title") or "").lower()
        in_title = sum(weight for word, weight in terms.items() if word in title)
        for number, (heading, text) in enumerate(sections):
            if (note["id"], number) in exclude:
                continue
            fits = _fit(terms, heading, text) + in_title
            if fits or len(sections) == 1:
                found.append((fits / (8 + rank), note, number, heading, text))
    found.sort(key=lambda item: -item[0])

    chosen, of_note, left = [], {}, budget
    for _score, note, number, heading, text in found:
        if of_note.get(note["id"], 0) >= PER_NOTE or len(chosen) >= limit or left < 200:
            continue
        of_note[note["id"]] = of_note.get(note["id"], 0) + 1
        text = text[:left]
        left -= len(text)
        chosen.append({"article": note["id"], "section": number,
                       "title": note.get("title") or "Untitled", "heading": heading,
                       "text": text, "library": "", "library_name": about(note),
                       "pictures": [], "films": []})
    return chosen


def _fit(terms, heading, text):
    """How well a section fits: each word looked for that it has, more for one it has
    several times, and more still for one in its heading."""
    words = _WORD.findall(text.lower())
    heading = heading.lower()
    score = 0.0
    for term, weight in terms.items():
        count = sum(1 for word in words if term in word)
        score += weight * (min(count, 3) ** 0.5 + (1 if term in heading else 0))
    return score


def about(note):
    """Where a note is from, as the model and the list of sources say it."""
    parts = [f"note in {', '.join(note['notebooks'])}" if note.get("notebooks") else "note"]
    if OWN_TAG in (note.get("tags") or ()):
        parts = ["a saved conversation with an AI"]
    edited = note.get("dateEdited")
    if isinstance(edited, (int, float)) and edited > 0:
        day = time.localtime(edited / 1000)
        parts.append(f"edited {day.tm_mday} {time.strftime('%b %Y', day)}")
    return ", ".join(parts)


def sections_of(markdown):
    """[(heading, text)] of a note: cut at its headings, and where one is long, where a
    paragraph ends. The text is plain, so that what is quoted from it can be found."""
    sections, fence = [(START, [])], None
    for line in markdown.splitlines():
        mark = _FENCE.match(line)
        if fence:
            if mark and mark.group(1).startswith(fence) and line.strip(" `~") == "":
                fence = None
                continue
        elif mark:
            fence = mark.group(1)
            continue
        else:
            heading = _HEADING.match(line)
            if heading:
                sections.append((plain(heading.group(2)) or START, []))
                continue
            line = plain(line)
        sections[-1][1].append(line)
    out = []
    for heading, lines in sections:
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
        out += [(heading, part) for part in _parts(text)]
    return out


def _parts(text):
    while len(text) > SECTION_CHARS:
        cut = max(text.rfind("\n\n", 0, SECTION_CHARS), 0)
        if cut < SECTION_CHARS // 2:
            cut = max(text.rfind("\n", 0, SECTION_CHARS), text.rfind(" ", 0, SECTION_CHARS))
        if cut < SECTION_CHARS // 2:
            cut = SECTION_CHARS
        yield text[:cut].rstrip()
        text = text[cut:].lstrip()
    if text:
        yield text


_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
_PICTURE = re.compile(r"!\[([^\]\n]*)\]\([^)\n]*\)")
_LINK = re.compile(r"\[([^\]\n]*)\]\(<?([^)\s>]*)>?(?:\s+\"[^\"\n]*\")?\)")
_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
# Marks of emphasis: at the edge of a word, so that snake_case and 5 * 3 stay.
_EMPHASIS = re.compile(r"(?<![\w\\])(\*{1,3}|_{1,3}|~~)(?=\S)(.+?)(?<=[^\s\\])\1(?!\w)"
                       r"|(\*\*|~~)(?=\S)(.+?)(?<=\S)\3")
_ROW_OF_DASHES = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-*:?\s*\|?\s*$")


def plain(line):
    """A line of Markdown as it reads: what it says, without its marks. A link keeps its
    address, unless that is what it says."""
    if len(line) <= LONG_LINE:
        return _plain(line)
    # A page pasted as one line: a piece at a time, as the patterns above look ahead for
    # each mark's end, and in a line of 100,000 characters that takes minutes.
    out = []
    while line:
        cut = line.rfind(" ", 1, LONG_LINE) if len(line) > LONG_LINE else -1
        cut = LONG_LINE if cut < 0 else cut + 1
        piece, line = line[:cut], line[cut:]
        said = _plain(piece)
        out.append(said + " " if piece.endswith(" ") else said)
    return "".join(out).rstrip()


def _plain(line):
    if _ROW_OF_DASHES.match(line):
        return ""
    kept = []

    def keep(text):
        kept.append(text)
        return f"\x00{len(kept) - 1}\x00"

    def link(match):
        label, address = match.groups()
        if not address or address in label or label in address:
            return label or keep(address)
        return f"{label} ({keep(address)})"

    line = line.replace("\x00", "")
    line = _CODE.sub(lambda match: keep(match.group(2)), line)
    line = _ESCAPED.sub(lambda match: keep(match.group(1)), line)
    line = _PICTURE.sub(lambda match: f"[picture{': ' if match.group(1) else ''}"
                                      f"{match.group(1)}]", line)
    line = _LINK.sub(link, line)
    for _nested in range(3):
        line, changed = _EMPHASIS.subn(lambda m: m.group(2) or m.group(4), line)
        if not changed:
            break
    return re.sub(r"\x00(\d+)\x00", lambda match: kept[int(match.group(1))], line).rstrip()
