"""Select a word anywhere the app shows text, right-click, and look it up - in the
dictionaries or the encyclopedia - in a window of its own (ui/lookups.py)."""

import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (the suite's own cache, before the app is imported)

from assistant import gtkcompat  # noqa: F401,E402
from gi.repository import GLib, Gtk  # noqa: E402

from assistant import webkitguard  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.ui import chat, lookups  # noqa: E402


class Configured(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.config = Config(os.path.join(self.dir, "c.json"))
        self.config.dictionaries_dir = self.dir
        self.config.encyclopedia_enabled = True


class WhatIsOffered(Configured):
    def test_both_where_both_are_there(self):
        kinds = [kind for _label, kind, _what in lookups.offers(self.config, " apple, ")]
        self.assertEqual(kinds, ["dictionary", "encyclopedia"])

    def test_only_what_there_is_to_look_in(self):
        self.config.encyclopedia_enabled = False
        self.assertEqual([k for _l, k, _w in lookups.offers(self.config, "apple")],
                         ["dictionary"])
        self.config.dictionaries_dir = ""
        self.assertEqual(lookups.offers(self.config, "apple"), [])

    def test_the_selection_is_tidied_to_a_word_or_phrase(self):
        [(label, _kind, what), _] = lookups.offers(self.config, "  “ice\n cream”. ")
        self.assertEqual(what, "ice cream")
        self.assertIn("“ice cream”", label)

    def test_a_paragraph_is_a_search_but_not_a_word(self):
        sentence = "the whole of the opening paragraph of a long article, and more besides"
        self.assertEqual([k for _l, k, _w in lookups.offers(self.config, sentence)],
                         ["encyclopedia"])
        self.assertEqual(lookups.offers(self.config, "word " * 40), [])
        self.assertEqual(lookups.offers(self.config, " ,. "), [])


class InAGtkTextView(Configured):
    def test_the_popup_offers_the_lookups_for_the_selection(self):
        seen = []
        view = Gtk.TextView()
        view.get_buffer().set_text("an apple a day")
        start = view.get_buffer().get_iter_at_offset(3)
        end = view.get_buffer().get_iter_at_offset(8)
        view.get_buffer().select_range(start, end)
        menu = Gtk.Menu()
        lookups.add_to_gtk_menu(menu, self.config, lookups.selected_text(view),
                                lambda kind, what: seen.append((kind, what)))
        labels = [item.get_label() for item in menu.get_children()
                  if isinstance(item, Gtk.MenuItem) and item.get_label()]
        self.assertEqual(len(labels), 2)
        menu.get_children()[1].activate()
        self.assertEqual(seen, [("dictionary", "apple")])

    def test_nothing_selected_adds_nothing(self):
        view = Gtk.TextView()
        view.get_buffer().set_text("an apple a day")
        menu = Gtk.Menu()
        lookups.add_to_gtk_menu(menu, self.config, lookups.selected_text(view),
                                lambda *_a: None)
        self.assertEqual(menu.get_children(), [])


class StubApp:
    def __init__(self, config):
        self.config = config
        self.looked_up = []

    def notify(self, *_args, **_kwargs):
        pass

    def look_up_selection(self, kind, what):
        self.looked_up.append((kind, what))


@unittest.skipUnless(chat.WebKit2 is not None, "needs WebKitGTK")
class InTheTranscript(Configured):
    def setUp(self):
        super().setUp()
        for patch in (mock.patch.object(webkitguard, "STATE_FILE",
                                        os.path.join(self.dir, "webkit-crash")),
                      mock.patch.object(webkitguard, "LOG_DIR", self.dir)):
            patch.start()
            self.addCleanup(patch.stop)

    def run_until(self, predicate, timeout=15):
        state = {"done": False}

        def poll():
            if predicate():
                state["done"] = True
                Gtk.main_quit()
                return False
            return True

        def expire():
            Gtk.main_quit()
            return False

        GLib.timeout_add(50, poll)
        source = GLib.timeout_add_seconds(timeout, expire)
        Gtk.main()
        if state["done"]:
            GLib.source_remove(source)
        return state["done"]

    def test_a_selection_in_an_answer_is_offered_and_opens_a_window(self):
        app = StubApp(self.config)
        window = chat.ChatWindow(app, "Ask anything", [
            {"role": "user", "content": "q", "display": "What is a quince?"},
            {"role": "assistant", "content": "A quince is a fruit.", "model": "m"}])
        self.addCleanup(window.destroy)
        window.show_all()
        self.assertTrue(self.run_until(lambda: window._loaded))
        window._js("var range = document.createRange();"
                   "var node = [...document.querySelectorAll('.bubble')].pop();"
                   "range.selectNodeContents(node.querySelector('p') || node);"
                   "window.getSelection().removeAllRanges();"
                   "window.getSelection().addRange(range);")
        self.assertTrue(self.run_until(lambda: "quince" in window._selection))

        webkit = chat.WebKit2
        menu = webkit.ContextMenu.new()
        menu.append(webkit.ContextMenuItem.new_from_stock_action(webkit.ContextMenuAction.COPY))
        hit = types.SimpleNamespace(context_is_link=lambda: False,
                                    context_is_selection=lambda: True)
        window.guard._on_context_menu(window.webview, menu, None, hit)
        ours = [item for item in menu.get_items()
                if item.get_stock_action() == webkit.ContextMenuAction.CUSTOM]
        self.assertEqual(len(ours), 2)
        ours[0].get_gaction().activate(None)
        self.assertEqual(app.looked_up, [("dictionary", "A quince is a fruit")])

    def test_a_long_selection_is_told_no_further_than_a_lookup_could_take(self):
        # Told at every change of a drag, a selection through a long article was posted
        # whole every time: megabytes, to be thrown away as too long.
        long_answer = " ".join(f"word{i}" for i in range(20000))
        window = chat.ChatWindow(StubApp(self.config), "Ask anything", [
            {"role": "user", "content": "q", "display": "Tell me everything."},
            {"role": "assistant", "content": long_answer, "model": "m"}])
        self.addCleanup(window.destroy)
        window.show_all()
        self.assertTrue(self.run_until(lambda: window._loaded))
        window._js("var range = document.createRange();"
                   "range.selectNodeContents(document.body);"
                   "window.getSelection().removeAllRanges();"
                   "window.getSelection().addRange(range);")
        self.assertTrue(self.run_until(lambda: "word0" in window._selection))
        self.assertLessEqual(len(window._selection), lookups.SELECTION_LIMIT)
        self.assertEqual(lookups.offers(self.config, window._selection), [])

    def test_right_clicking_where_nothing_is_selected_offers_no_lookup(self):
        window = chat.ChatWindow(StubApp(self.config), "Ask anything", [])
        self.addCleanup(window.destroy)
        window._selection = "stale"
        webkit = chat.WebKit2
        menu = webkit.ContextMenu.new()
        menu.append(webkit.ContextMenuItem.new_from_stock_action(webkit.ContextMenuAction.COPY))
        hit = types.SimpleNamespace(context_is_link=lambda: False,
                                    context_is_selection=lambda: False)
        window.guard._on_context_menu(window.webview, menu, None, hit)
        self.assertEqual(len(menu.get_items()), 1)


class TheAppOpensAWindowOfItsOwn(Configured):
    def app(self):
        from assistant.app import Assistant

        class Stub:
            look_up_selection = Assistant.look_up_selection
            look_up_word = Assistant.look_up_word
            search_encyclopedia = Assistant.search_encyclopedia
            ask_encyclopedia = Assistant.ask_encyclopedia
            _start_privacy = Assistant._start_privacy
            _from_clipboard = staticmethod(Assistant._from_clipboard)

            def __init__(stub):
                stub.config = self.config
                stub._reader = None
                stub.dictionaries = types.SimpleNamespace(look_up=None, listing=list,
                                                          answers=lambda: None)
                stub.encyclopedia = object()

            def _answer_role(stub):
                return "text"

            def _encyclopedia_ready(stub):
                return True

            def notify(stub, *_args, **_kwargs):
                pass
        return Stub()

    def test_a_word_opens_a_dictionary_window_on_it(self):
        opened = []
        with mock.patch.object(chat, "ChatWindow",
                               lambda *a, **k: opened.append(k)):
            self.app().look_up_selection("dictionary", "quince")
        self.assertEqual(opened[0]["lookup_word"], "quince")

    def test_a_phrase_opens_a_new_reader_searching_for_it(self):
        from assistant.ui import encyclopedia_windows
        made = []

        class Reader:
            def __init__(self, *_args, **kwargs):
                self._destroyed = False
                made.append(kwargs)

            def connect(self, signal, callback):
                if signal == "destroy":
                    self.close = lambda: callback(self)

        app = self.app()
        with mock.patch.object(encyclopedia_windows, "SearchEncyclopediaWindow", Reader), \
                self.clipboard(""):
            app.search_encyclopedia()
            first = app._reader
            app.look_up_selection("encyclopedia", "Thirty Years' War")
        self.assertEqual(made[-1]["query"], "Thirty Years' War")
        self.assertTrue(made[-1]["search_now"])
        self.assertIs(type(app._reader), Reader)
        self.assertEqual(len(made), 2, "a new window, not the kept one")
        second = app._reader
        first.close()
        self.assertIs(app._reader, second)
        second.close()
        self.assertIsNone(app._reader)

    def test_asked_again_the_kept_reader_is_given_the_clipboard(self):
        # It was only brought forward, the word copied since left out.
        offered = []

        class Reader:
            _destroyed = False

            def offer(self, query):
                offered.append(query)

        app = self.app()
        app._reader = Reader()
        with self.clipboard("Thirty Years' War"):
            app.search_encyclopedia()
        with self.clipboard("A sentence copied an hour ago, far longer than a title."):
            app.search_encyclopedia()
        self.assertEqual(offered, ["Thirty Years' War", None])

    def test_ask_encyclopedia_is_given_the_clipboard_only_when_it_holds_a_question(self):
        from assistant.ui import encyclopedia_windows
        for copied, wanted in (("Why did Rome fall?", "Why did Rome fall?"),
                               ("See https://example.com", None)):
            made = []
            with self.clipboard(copied), mock.patch.object(
                    encyclopedia_windows, "AskEncyclopediaWindow",
                    lambda *a, **k: made.append(k)):
                self.app().ask_encyclopedia()
            self.assertEqual(made[0]["question"], wanted, copied)

    def clipboard(self, text):
        from assistant import app as app_module
        return mock.patch.object(app_module.clipboard, "get_text",
                                 lambda: (text, "text"))

    def test_the_clipboard_is_looked_up_only_when_it_holds_one_word(self):
        for copied, wanted in (("quince", "quince"), ("“Quince.”", "Quince"),
                               ("two words", None), ("and/or", None)):
            opened = []
            with self.clipboard(copied), \
                    mock.patch.object(chat, "ChatWindow",
                                      lambda *a, **k: opened.append(k)):
                self.app().look_up_word()
            self.assertEqual(opened[0]["lookup_word"], wanted, copied)


class ClipboardFilters(unittest.TestCase):
    def test_links_addresses_and_assignments_are_left_on_the_clipboard(self):
        from assistant.app import a_question, few_words, one_word
        for pick in (one_word, few_words, a_question):
            for text in ("www.example.org", "example.com", "“sub-domain.example.org”",
                         "See www.example.org.", "john@example.org", "abc=123"):
                with self.subTest(pick=pick.__name__, text=text):
                    self.assertIsNone(pick(text))

    def test_an_internal_line_break_is_not_a_space(self):
        from assistant.app import a_question, few_words, one_word
        for pick in (one_word, few_words, a_question):
            for separator in ("\r\n", "\r", "\n", "\x85", "\u2028", "\u2029"):
                with self.subTest(pick=pick.__name__, separator=separator):
                    self.assertIsNone(pick("two" + separator + "lines"))


class OneWord(unittest.TestCase):
    """What Look up word takes from the clipboard unasked: a single word, or nothing."""

    def test_a_word_is_taken_its_punctuation_trimmed(self):
        from assistant.app import one_word
        for text, word in (("quince", "quince"), ("  quince\n", "quince"),
                           ("(quince),", "quince"), ("well-known", "well-known"),
                           ("don't", "don't"), ("café", "café"), ("MP3", "MP3"),
                           ("pneumonoultramicroscopicsilicovolcanoconiosis",
                            "pneumonoultramicroscopicsilicovolcanoconiosis")):
            self.assertEqual(one_word(text), word, text)

    def test_anything_else_is_left_on_the_clipboard(self):
        from assistant.app import one_word
        for text in ("", "   ", None, "two words", "tab\there", "line\nbreak",
                     "and/or", "C:\\Users", "https://example.com", "/home/user",
                     "12345", "...", "x" * 46):
            self.assertIsNone(one_word(text), repr(text))


class FewWords(unittest.TestCase):
    """What Search Encyclopedia takes from the clipboard unasked: a title or a name."""

    def test_a_short_phrase_is_taken(self):
        from assistant.app import few_words
        for text, phrase in (("Thirty Years' War", "Thirty Years' War"),
                             ("“Treaty of  Westphalia”", "Treaty of Westphalia"),
                             ("U.S.A. today", "U.S.A. today"),
                             ("St. Petersburg", "St. Petersburg"), ("1914", None),
                             ("one two three four five six", "one two three four five six")):
            self.assertEqual(few_words(text), phrase, text)

    def test_a_sentence_a_path_or_a_link_is_not(self):
        from assistant.app import few_words
        for text in ("one two three four five six seven", "two\nlines", "and/or",
                     "C:\\Users", "https://example.com", "x" * 46, "", None):
            self.assertIsNone(few_words(text), repr(text))


class AQuestion(unittest.TestCase):
    """What Ask Encyclopedia takes from the clipboard unasked: a question, not code,
    a path, a link or a paragraph. A question pasted by hand is not checked."""

    def test_a_question_is_taken(self):
        from assistant.app import a_question
        for text, question in (
                ("Why did the Thirty Years' War end?", "Why did the Thirty Years' War end?"),
                ("“Who was Louis XIV’s heir — and why?”", "Who was Louis XIV’s heir — and why?"),
                ("What did Cook (1728-1779) find; where…", "What did Cook (1728-1779) find; where…"),
                ("Où est née Marie Curie ?", "Où est née Marie Curie ?"),
                (" ".join(["word"] * 25), " ".join(["word"] * 25))):
            self.assertEqual(a_question(text), question, text)

    def test_questions_with_local_punctuation(self):
        from assistant.app import a_question
        for text in ("¿Quién fue Cervantes?", "من هو سقراط؟", "誰是孔子？",
                     "孔子是谁，他生活在哪个时代？", "What is 3.14?"):
            self.assertEqual(a_question(text), text)

    def test_anything_else_is_left_on_the_clipboard(self):
        from assistant.app import a_question
        for text in (" ".join(["word"] * 26), "Is x = y?", "What is user@example.com?",
                     "and/or?", "What is #42?", "Costs $5?", "<b>bold</b>", "f(x) {}",
                     "two\nlines", "12345?", "", None):
            self.assertIsNone(a_question(text), repr(text))


if __name__ == "__main__":
    unittest.main()
