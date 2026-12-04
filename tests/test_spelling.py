"""Spelling suggestions (assistant/reference/spelling.py): what a misspelt word was
probably meant to be, for Look up word and Search Encyclopedia. The words here are
ordinary words, misspelt as people misspell them; no dictionary's text is used."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (the suite's own cache, before the app is imported)

from assistant.reference import spelling  # noqa: E402
from assistant.reference.dictionaries import fold  # noqa: E402
from assistant.reference.spelling import (Suggestion, clear, distance, merged,  # noqa: E402
                                          ranked, sound, sound_variants, sounds,
                                          variants)


class Sounds(unittest.TestCase):
    def test_a_word_spelt_as_it_sounds_sounds_as_the_word(self):
        for typed, meant in (("fonetik", "phonetic"), ("sycology", "psychology"),
                             ("nashun", "nation"), ("nuckle", "knuckle"),
                             ("rythm", "rhythm"), ("sizzors", "scissors"),
                             ("kemistry", "chemistry"), ("rite", "write"),
                             ("thum", "thumb"), ("nolij", "knowledge"),
                             ("bocks", "box")):
            self.assertEqual(sound(typed), sound(meant), (typed, meant))

    def test_words_said_otherwise_sound_otherwise(self):
        for one, other in (("cat", "dog"), ("receive", "relieve"), ("weird", "wield"),
                           ("bat", "pat"), ("nation", "nasal")):
            self.assertNotEqual(sound(one), sound(other), (one, other))

    def test_a_word_beginning_with_a_vowel_keeps_that_it_does(self):
        self.assertNotEqual(sound("arm"), sound("rm"))
        self.assertEqual(sound("arm"), sound("orm"))

    def test_russian_voicing_is_said_alike_and_the_short_i_kept(self):
        self.assertEqual(sound(fold("зуб")), sound(fold("зуп")))
        self.assertEqual(sound(fold("Ёж")), sound(fold("еш")))
        self.assertNotEqual(sound(fold("мой")), sound(fold("мои")))

    def test_a_script_without_known_vowels_keeps_its_letters(self):
        self.assertEqual(sound("ガラス"), "ガラス")
        self.assertNotEqual(sound(fold("ガラス")), sound(fold("カラス")))
        self.assertEqual(sound("ガララス"), "ガラス")        # a doubled letter is one

    def test_many_at_once_are_each_as_one_alone(self):
        keys = ["knight", "xylophone", "thumb", "h", "a", "", "c++", "ガラス", "мой",
                "ψυχή", "mb", "ghost", "box"]
        self.assertEqual(sounds(keys), [sound(key) for key in keys])
        self.assertEqual(len(sounds(keys)), len(keys))


class Variants(unittest.TestCase):
    def test_every_slip_is_there(self):
        near = variants("recieve")
        for slip in ("receive",         # swapped
                     "recive",          # left out
                     "reciieve",        # put in
                     "relieve"):        # changed
            self.assertIn(slip, near)
        self.assertNotIn("recieve", near)

    def test_letters_of_the_words_own_script(self):
        self.assertIn("кот", variants("кит"))
        self.assertNotIn("kит", variants("кит"))
        self.assertIn("ガララス", variants("ガラス"))    # its own letters, doubled

    def test_sounds_one_edit_away(self):
        self.assertIn(sound("psychology"), sound_variants(sound("psikology")))
        self.assertIn("fntk", sound_variants("fntk"))
        self.assertEqual(sound_variants(""), set())


class Distance(unittest.TestCase):
    def test_the_slips_of_one_who_cannot_spell_cost_less(self):
        self.assertEqual(distance("seperate", "separate"), spelling.VOWEL_FOR_VOWEL)
        self.assertEqual(distance("accomodate", "accommodate"), spelling.DOUBLED)
        self.assertEqual(distance("recieve", "receive"), spelling.VOWEL_FOR_VOWEL)
        self.assertEqual(distance("rythm", "rhythm"), spelling.SILENT)
        self.assertEqual(distance("fonetic", "phonetic"), spelling.SPELT_ALIKE)
        self.assertEqual(distance("cat", "cot"), spelling.VOWEL_FOR_VOWEL)
        self.assertEqual(distance("cat", "car"), 1.0)
        self.assertEqual(distance("abc", "abc"), 0.0)

    def test_both_letters_of_a_pair_out_are_not_both_cheap(self):
        self.assertEqual(distance("sizzors", "sirors"),
                         1.0 + spelling.DOUBLED)

    def test_it_is_the_same_either_way(self):
        for a, b in (("fonetik", "phonetic"), ("tommorow", "tomorrow"),
                     ("nashun", "nation"), ("ab", "ba"), ("", "abc")):
            self.assertEqual(distance(a, b), distance(b, a), (a, b))

    def test_it_stops_past_the_most_asked_for(self):
        self.assertGreater(distance("abcdefgh", "zyxwvuts", most=1.0), 1.0)


class Ranking(unittest.TestCase):
    def test_the_nearest_first_and_what_sounds_alike_nearer(self):
        found = {"receive": ("receive", 1), "relieve": ("relieve", 1),
                 "recital": ("recital", 1)}
        out = ranked("recieve", found, "recieve")
        self.assertEqual([s.word for s in out], ["receive", "relieve"])
        self.assertLess(out[0].score, out[1].score)

    def test_one_or_two_letters_have_no_suggestions(self):
        self.assertEqual(ranked("ab", {"ac": ("ac", 1)}), [])

    def test_nor_has_a_number_nor_what_is_longer_than_any_word(self):
        # A dictionary cut short after "word29" offered it for "word299"; and five
        # thousand x's made a quarter of a million variants, each as long.
        self.assertEqual(ranked("word299", {"word29": ("word29", 1)}), [])
        self.assertEqual(spelling.most("mp3"), 0)
        long = "x" * (spelling.LONGEST + 1)
        self.assertEqual(spelling.most(long), 0)
        self.assertEqual(variants(long), set())
        self.assertEqual(sound_variants(long), set())
        self.assertTrue(spelling.most("x" * spelling.LONGEST))

    def test_a_name_is_farther_from_a_word_typed_in_small_letters(self):
        found = {"nation": ("nation", 1), "nashua": ("Nashua", 1)}
        self.assertEqual(ranked("nashun", found, "nashun")[0].word, "nation")
        lower = ranked("comming", {"coming": ("coming", 1),
                                   "cumming": ("Cumming", 1)}, "comming")
        self.assertEqual([s.word for s in lower], ["coming", "Cumming"])
        self.assertGreater(lower[1].score, lower[0].score)

    def test_the_word_itself_is_not_a_suggestion(self):
        self.assertEqual(ranked("glorp", {"glorp": ("glorp", 1)}), [])

    def test_a_commoner_word_is_a_little_nearer(self):
        found = {"weird": ("weird", 9), "wired": ("wired", 1)}
        out = ranked("wierd", found, "wierd", commonest=9)
        self.assertEqual([s.word for s in out], ["weird", "wired"])
        self.assertAlmostEqual(out[1].score - out[0].score,
                               spelling.COMMON + distance("wierd", "wired")
                               - distance("wierd", "weird"))
        # As common as can be, and more, is the same.
        more = ranked("wierd", {"weird": ("weird", 90)}, "wierd", commonest=9)
        self.assertAlmostEqual(more[0].score, out[0].score)
        alone = ranked("wierd", found, "wierd")
        self.assertAlmostEqual(alone[0].score, out[0].score + spelling.COMMON)

    def test_a_stems_suggestions_are_a_little_farther(self):
        by_word = ranked("recieved", {"received": ("received", 1)}, "recieved")
        by_stem = ranked("recieve", {"receive": ("receive", 1)}, "recieve", penalty=0.25)
        both = merged(by_word, by_stem)
        self.assertEqual([s.word for s in both], ["received", "receive"])
        self.assertEqual(merged(by_stem, by_stem), by_stem)


class Offered(unittest.TestCase):
    def test_only_those_within_a_slip_of_the_nearest(self):
        near = [Suggestion("guard", "Guard", 1, 0.25), Suggestion("gourd", "Gourd", 1, 0.25),
                Suggestion("hard", "hard", 1, 1.75)]
        self.assertEqual(spelling.offered(near), near[:2])
        self.assertEqual(spelling.offered(near[2:]), near[2:])
        self.assertEqual(spelling.offered([]), [])


class Clear(unittest.TestCase):
    def test_the_nearest_is_meant_when_the_next_is_farther_by_the_margin(self):
        best = Suggestion("receive", "receive", 1, 0.0)
        self.assertIs(clear([best, Suggestion("relieve", "relieve", 1, 0.5)],
                            "recieve"), best)
        self.assertIsNone(clear([best, Suggestion("deceive", "deceive", 1, 0.1)],
                                "recieve"))
        self.assertIs(clear([best], "recieve"), best)
        self.assertIsNone(clear([], "recieve"))

    def test_or_when_as_near_but_much_commoner(self):
        common = Suggestion("weird", "weird", 10, 0.0)
        rare = Suggestion("wired", "wired", 1, 0.0)
        self.assertIs(clear([common, rare], "wierd"), common)
        self.assertIsNone(clear([Suggestion("weird", "weird", 2, 0.0), rare], "wierd"))

    def test_never_for_a_short_word(self):
        # "dout" was taken for "dot", and "enuf" for a star's name.
        only = Suggestion("dot", "dot", 1, 0.25)
        self.assertIsNone(clear([only], "dout"))


if __name__ == "__main__":
    unittest.main()
