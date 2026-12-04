"""Spelling suggestions: the words a misspelt one was most likely meant to be.

Shared by Look up word, whose words are the dictionaries' headwords, and Search
Encyclopedia, whose words are those of its titles, headings and article openings. Each
keeps its words in SQLite as keys - folded as dictionaries.fold() folds them - and with
each key its sound(). Nothing reads through every word: a word's suggestions are found
with two kinds of indexed lookup, and only those found are compared with it.

- Every key one slip away from it: a letter left out, added, changed, or two swapped
  (variants). That finds "recieve", "accomodate" and "seperate".
- Every key that sounds alike, or nearly (sound, sound_variants): its consonants as
  they are said, without its vowels and doubled letters. That finds what is spelt as it
  sounds - "fonetik" (phonetic), "sycology" (psychology), "nolij" (knowledge) - which is
  two, three or four slips away.

What was found is then ranked by distance(): an edit distance that charges less for the
slips people make when they cannot spell a word than for ones they make typing it -
one vowel for another, a letter doubled or not, "ie" for "ei" - and less still for a
word that sounds the same.
"""

import math
import re

# Vowels, which a sound leaves out, in the scripts it knows: Latin, Cyrillic and Greek.
_LATIN_VOWELS = "aeiouy"
_CYRILLIC_VOWELS = "аеиоуыэюяєіїё"
_GREEK_VOWELS = "αεηιουω"
VOWELS = frozenset(_LATIN_VOWELS + _CYRILLIC_VOWELS + _GREEK_VOWELS)

# The letters a variant may put in, by script: a key is folded, so without accents.
_LATIN = "abcdefghijklmnopqrstuvwxyz"
_CYRILLIC = "абвгдежзийклмнопрстуфхцчшщъыьэюяєіґўђјљњћџ"
_GREEK = "αβγδεζηθικλμνξοπρστυφχψω"
_ALPHABETS = [(re.compile(f"[{letters}]"), letters)
              for letters in (_LATIN, _CYRILLIC, _GREEK)]

# A sound: the rules, in order, that turn a folded key into what it sounds like - to an
# English ear, which is the one that misspells most. Written as regular expressions over
# many keys at once, a line each (sounds()): every headword in every dictionary has one,
# made as it is indexed. Upper-case letters are a sound's own marks - a key is
# case-folded, so has none: A for a vowel a word begins with, H for an initial h, X for
# "sh".
_DOUBLED = re.compile(r"(.)\1+")                    # a doubled letter is one
# How a word begins, in one pass: each rule a pass over every key of the batch, and
# these are only ever at the start of one, just after its line break.
_STARTS = {"kn": "n", "gn": "n", "pn": "n", "mn": "n",    # knight, gnome, pneumonia
           "ps": "s", "pt": "t", "wr": "r", "wh": "w",    # psychology, write, which
           "x": "s", "gh": "g", "h": "H"}                 # xylophone, ghost
_START = re.compile("\n(kn|gn|pn|mn|ps|pt|wr|wh|x|gh|h|[aeiou"
                    + _CYRILLIC_VOWELS + _GREEK_VOWELS + "])")
_SOUND_RULES = [(re.compile(pattern), repl) for pattern, repl in (
    (r"mb(?=\n)", "m"),                             # thumb
    (r"rh", "r"),                                   # rhythm
    (r"tch", "ch"),                                 # match
    (r"dg(?=[eiy])", "j"),                          # judge
    (r"[stc]i(?=[aou])", "X"),                      # nation, mission, special
    (r"sh", "X"),
    (r"ch", "k"),                                   # school, chemistry - and church
    (r"ph", "f"),
    (r"gh", ""),                                    # night, though
    (r"c(?=[eiy])", "s"),                           # city, and science, once sc is s
    (r"g(?=[eiy])", "j"),                           # gem, giant
    (r"w(?![aeiou])", ""),                          # know, awful
    # Here rather than in _SOUND_LETTERS: str.translate is slow to put two for one.
    (r"x", "ks"),
)]
# Then what is left, letter by letter: vowels out, with the h and y that are silent or
# a vowel, and the letters said alike made one - c, k and q, s and z.
_SOUND_LETTERS = str.maketrans(
    {**dict.fromkeys(_LATIN_VOWELS + _CYRILLIC_VOWELS + _GREEK_VOWELS + "hyьъ"),
     "c": "k", "q": "k", "z": "s", "v": "f", "d": "t",
     # Russian is spelt as it was once said: a voiced consonant is said voiceless at
     # the end of a word and before another, and spelt either way by one unsure.
     "б": "п", "в": "ф", "г": "к", "д": "т", "ж": "ш", "з": "с"})
# The marks a sound is written in, by script, for sound_variants().
_SOUND_ALPHABETS = [(re.compile("[a-zAHX]"), "bfgjklmnprstwAHX"),
                    (re.compile(f"[{_CYRILLIC}]"), "клмнпрстфхцчшщйґўђјљњћџ"),
                    (re.compile(f"[{_GREEK}]"), "βγδζθκλμνξπρστφχψ")]

# Edit costs (distance). A letter in or out, or one for another, costs 1 - less for the
# slips of someone who cannot spell the word.
VOWEL_FOR_VOWEL = 0.5           # seperate, definately; and two swapped: recieve, gaurd
DOUBLED = 0.5                   # accomodate, tommorow: the second of a pair in or out
VOWEL_IN_OR_OUT = 0.75          # definitly, familar
SILENT = 0.5                    # rythm, gost, wether: h in or out
LIKE_FOR_LIKE = 0.75            # c for k or s, s for z, g for j, f for v
SWAPPED = 0.75                  # two letters swapped, not both vowels
SPELT_ALIKE = 0.5               # letters written for others that say the same: see below
_ALIKE = {frozenset(pair) for pair in ("ck", "cs", "sz", "kq", "gj", "fv")}
# Letters that are written for one another, and say the same: f for ph, n for kn, sh
# for ti. One slip, and half a one at that, however many letters.
_SPELT_ALIKE = [("ph", "f"), ("gh", "f"), ("ck", "k"), ("ck", "c"), ("ch", "k"),
                ("ch", "c"), ("sh", "ch"), ("sh", "ti"), ("sh", "ci"), ("sc", "s"),
                ("sc", "c"), ("kn", "n"), ("gn", "n"), ("wr", "r"), ("wh", "w"),
                ("ps", "s"), ("mb", "m"), ("qu", "kw"), ("x", "ks"), ("x", "cks"),
                ("dg", "j"), ("gh", "g")]
_GROUPS = {}
for _x, _y in _SPELT_ALIKE + [(y, x) for x, y in _SPELT_ALIKE]:
    _GROUPS.setdefault((_x[-1], _y[-1]), []).append((_x, _y))
# Taken off the distance of a word that sounds the same.
SOUNDS_ALIKE = 0.5
# Taken off the distance of a word as common as a word can be - in every dictionary
# looked in, say - and a part of it off one less common (ranked).
COMMON = 0.25
# Added to the distance of a name - a word written with a capital - when what was typed
# was not: "nashun" is more likely to be "nation" than "Nashua".
A_NAME = 0.25
# How much nearer than the next suggestion the nearest must be to be taken as the word
# meant (clear) - or, as near, how many times commoner. And how long a word must be for
# that: a short one has too many neighbours to tell which was meant.
MARGIN = 0.25
COMMONER = 10
SHORTEST_CLEAR = 5
# How much farther than the nearest a suggestion may be to be offered beside it: one
# slip. "gaurd" offers guard and gourd, not "hard" too.
OFFERED_WITHIN = 1.0
# The longest key respelt: past the longest words, as some are, of 30 to 45 letters.
LONGEST = 40
_DIGIT = re.compile(r"\d")


def sound(key):
    """What the folded `key` sounds like. A script whose vowels are not known here -
    Hebrew, Arabic, the kana - keeps its letters, each doubled one made one."""
    return sounds([key])[0]


def sounds(keys):
    """sound() of each of `keys`, in one pass of each rule over all of them. Keys hold
    no line breaks (fold drops them), so they are lines, each between two breaks."""
    text = _DOUBLED.sub(r"\1", "\n" + "\n".join(keys) + "\n")
    text = _START.sub(lambda m: "\n" + _STARTS.get(m.group(1), "A"), text)
    for pattern, repl in _SOUND_RULES:
        text = pattern.sub(repl, text)
    return _DOUBLED.sub(r"\1", text.translate(_SOUND_LETTERS)).split("\n")[1:-1]


def _alphabet(text, alphabets):
    """The letters of the scripts `text` is written in, for variants: those a variant
    may put in. A script without one - kana, ideographs - lends the letters of `text`
    itself, so that a letter doubled, or one left out of a pair, is still found."""
    letters = set()
    for pattern, alphabet in alphabets:
        if pattern.search(text):
            letters.update(alphabet)
    letters.update(char for char in text if not any(
        pattern.match(char) for pattern, _ in alphabets))
    return sorted(letters)


def _edits(text, alphabet):
    """Every string one edit from `text`: a letter left out, put in, changed, or two
    side by side swapped. Not `text` itself."""
    splits = [(text[:i], text[i:]) for i in range(len(text) + 1)]
    out = {a + b[1:] for a, b in splits if b}
    out.update(a + b[1] + b[0] + b[2:] for a, b in splits if len(b) > 1)
    out.update(a + c + b[1:] for a, b in splits if b for c in alphabet)
    out.update(a + c + b for a, b in splits for c in alphabet)
    out.discard(text)
    out.discard("")
    return out


def variants(key):
    """Every key one slip from the folded `key` - five hundred or so for a word of ten
    letters, each looked up by an index. None for a key longer than LONGEST."""
    if len(key) > LONGEST:
        return set()
    return _edits(key, _alphabet(key, _ALPHABETS))


def sound_variants(code):
    """`code`, a sound, and every sound one edit from it: what sounds nearly alike.
    None for a sound longer than LONGEST."""
    if not code or len(code) > LONGEST:
        return set()
    out = _edits(code, _alphabet(code, _SOUND_ALPHABETS))
    out.add(code)
    return out


def most(key):
    """The farthest a suggestion may be from the folded `key`: one slip for a short
    word, two for a longer one, three for one of a dozen letters or more.

    None at all - 0 - for one or two letters, which a slip makes another word of; for
    one with a digit in it, since a number with a digit wrong is another number, not a
    misspelling; and for more than LONGEST letters, which no word has, and whose
    variants would be hundreds of thousands, each as long."""
    length = len(key)
    if length <= 2 or length > LONGEST or _DIGIT.search(key):
        return 0.0
    if length <= 4:
        return 1.0
    if length <= 11:
        return 2.0
    return 3.0


def lengths(key):
    """(shortest, longest) a key may be to be suggested for `key`: a letter longer or
    shorter for each slip allowed, and one more for a doubled letter's half a slip."""
    reach = int(most(key)) + 1
    return max(1, len(key) - reach), len(key) + reach


def _in_or_out(text, i):
    """What putting in, or leaving out, text[i] costs: the second letter of a pair, a
    vowel, an h, all less than another letter."""
    char = text[i]
    if i and text[i - 1] == char:
        return DOUBLED
    if char in VOWELS:
        return VOWEL_IN_OR_OUT
    if char == "h":
        return SILENT
    return 1.0


def _for(a, b):
    """What one letter for another costs."""
    if a == b:
        return 0.0
    if a in VOWELS and b in VOWELS:
        return VOWEL_FOR_VOWEL
    if frozenset((a, b)) in _ALIKE:
        return LIKE_FOR_LIKE
    return 1.0


def distance(a, b, most=None):
    """The edit distance from `a` to `b`, both folded keys, by the costs above: the
    optimal string alignment distance - two letters swapped are one edit - with costs
    of its own, and letters spelt alike (_SPELT_ALIKE) one edit too. Past `most` it
    stops, and returns something more than `most`."""
    if a == b:
        return 0.0
    out_a = [_in_or_out(a, i) for i in range(len(a))]
    in_b = [_in_or_out(b, j) for j in range(len(b))]
    first = [0.0]
    for j in range(len(b)):
        first.append(first[-1] + in_b[j])
    rows = [first]
    for i in range(1, len(a) + 1):
        row, above = [rows[-1][0] + out_a[i - 1]], rows[-1]
        for j in range(1, len(b) + 1):
            x, y = a[i - 1], b[j - 1]
            cost = min(above[j] + out_a[i - 1],             # a's letter left out
                       row[j - 1] + in_b[j - 1],            # b's put in
                       above[j - 1] + _for(x, y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y and x != y:
                swapped = (VOWEL_FOR_VOWEL if x in VOWELS and y in VOWELS
                           else SWAPPED)
                cost = min(cost, rows[i - 2][j - 2] + swapped)
            for long, short in _GROUPS.get((x, y), ()):
                if a.endswith(long, 0, i) and b.endswith(short, 0, j):
                    cost = min(cost, rows[i - len(long)][j - len(short)] + SPELT_ALIKE)
            row.append(cost)
        if most is not None and min(row) > most:
            return min(row)
        rows.append(row)
    return rows[-1][-1]


class Suggestion:
    """A word suggested for `typed`: its key, how it is written (`word`), how common
    it is (`count`, the more the commoner), and how far it is (`score`)."""

    __slots__ = ("key", "word", "count", "score")

    def __init__(self, key, word, count, score):
        self.key, self.word, self.count, self.score = key, word, count, score

    def __repr__(self):
        return f"Suggestion({self.word!r}, {self.score:g}, {self.count})"


def ranked(key, found, typed=None, penalty=0.0, commonest=1):
    """Suggestions for the folded `key` among `found` - {key: (word, count)}, as the
    indexes gave them - nearest first, then commonest; those farther than most(key) are
    left out. `typed`, the word as typed: a name is farther from one typed without a
    capital (A_NAME). `penalty` is added to each score: for those found for a stem of
    the word typed, rather than the word.

    `commonest`: the count of the commonest a word can be - the number of dictionaries
    looked in, say. A word as common as that is nearer by COMMON than one with a count
    of 1, and one between, nearer by as much as its count's logarithm is of that's."""
    limit = most(key)
    if not limit:
        return []
    near = {}
    for other in found:
        if other != key:
            cost = distance(key, other, limit + SOUNDS_ALIKE)
            if cost <= limit + SOUNDS_ALIKE:
                near[other] = cost
    own = sound(key)
    lower = typed is not None and typed == typed.lower()
    scale = COMMON / math.log(commonest) if commonest > 1 else 0.0
    out = []
    # Their sounds made all at once: one a time, it was most of the time this took.
    for (other, cost), code in zip(near.items(), sounds(list(near))):
        word, count = found[other]
        if code == own:
            cost -= SOUNDS_ALIKE
        if lower and word[:1] != word[:1].lower():
            cost += A_NAME
        if cost <= limit:
            common = scale * math.log(min(max(count, 1), commonest))
            out.append(Suggestion(other, word, count, cost - common + penalty))
    out.sort(key=lambda s: (s.score, -s.count, s.key))
    return out


def merged(*lists):
    """Ranked lists of suggestions as one, each key at its best score."""
    best = {}
    for suggestions in lists:
        for s in suggestions:
            if s.key not in best or s.score < best[s.key].score:
                best[s.key] = s
    return sorted(best.values(), key=lambda s: (s.score, -s.count, s.key))


def offered(suggestions):
    """Of `suggestions` (ranked), those to offer: within OFFERED_WITHIN of the nearest."""
    if not suggestions:
        return []
    return [s for s in suggestions if s.score <= suggestions[0].score + OFFERED_WITHIN]


def clear(suggestions, key):
    """The suggestion that was clearly meant for the folded `key`, of `suggestions`
    (ranked), or None: the nearest, when the next is MARGIN farther - or as near but
    COMMONER times less common - and `key` is no shorter than SHORTEST_CLEAR."""
    if not suggestions or len(key) < SHORTEST_CLEAR:
        return None
    best = suggestions[0]
    if len(suggestions) == 1:
        return best
    second = suggestions[1]
    if second.score - best.score >= MARGIN or (
            best.count >= COMMONER * max(1, second.count)):
        return best
    return None
