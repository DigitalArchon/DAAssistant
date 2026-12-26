"""Save to Notesnook (assistant/ui/notesaving.py), Ask Your Notes (ui/notes_windows.py)
and Settings > Notesnook (ui/notesnook_page.py), against a stand-in for Notesnook."""

import base64
import os
import tempfile
import threading
import types
import unittest
from unittest import mock

import tests.support as support

from assistant import gtkcompat  # noqa: F401  (pins GI versions)
from gi.repository import Gtk

from assistant import attachments, notesnook, prompts
from assistant.config import Config
from assistant.reference import notes
from assistant.ui import notesaving
from assistant.ui.chat import ChatWindow

KEY = support.StandInNotesnook.KEY
TALK = [{"role": "user", "content": "The whole prompt", "display": "How do **tents** work?"},
        {"role": "assistant", "content": "With poles.", "model": "m"}]


def saved(asked=None, **more):
    return {"id": "n1", "version": "1.a", "hasReplaced": bool((asked or {}).get("replaces")),
            "title": (asked or {}).get("title", "T"), "notebooks": ["AI"], **more}


class Client:
    """The models: a plan, a check and an answer, and what each was sent."""

    def __init__(self):
        self.calls = []
        self.plan = {"queries": ["boiler receipt"]}
        self.check = {"enough": True}
        self.answer = 'You paid "£1,240 on 3 May 2019" [1].'

    def complete(self, model, messages, system=None, **kwargs):
        kind = "check" if system == prompts.NOTES_CHECK else "plan"
        self.calls.append({"kind": kind, "content": messages[-1]["content"], **kwargs})
        import json
        return json.dumps(getattr(self, kind))

    def stream(self, model, messages, image_base64=None, cancel=None, on_delta=None,
               web_search=None, system=None, **kwargs):
        self.calls.append({"kind": "answer", "messages": list(messages), "system": system,
                           "web": web_search, **kwargs})
        return self.answer


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Config(os.path.join(folder.name, "c.json"))
        self.config.api_key = "test"
        self.config.notesnook_enabled, self.config.notesnook_key = True, KEY
        self.client, self.told = Client(), []
        self.app = types.SimpleNamespace(
            config=self.config, client=self.client,
            notify=lambda words, urgency="low": self.told.append(words))

    def window(self, conversation=TALK, **kwargs):
        window = ChatWindow(self.app, "Ask a question", [dict(t) for t in conversation],
                            **kwargs)
        self.addCleanup(window.destroy)
        return window

    def until(self, condition):
        self.assertTrue(support.pump(condition, 10))

    def save(self, window):
        window.notes.button.clicked()
        self.until(lambda: not window.notes.busy)
        return window.status.get_text()


class Saving(Case):
    def test_one_click_saves_it_all(self):
        self.config.notesnook_notebook = "nb2"
        there = support.StandInNotesnook(self, save_note=saved)
        window = self.window()
        self.assertTrue(window.notes.button.get_visible())
        self.assertEqual(self.save(window), "Saved to Notesnook, in AI")
        _tool, asked = there.asked[-1]
        self.assertEqual(asked, {
            "title": "Ask a question: How do tents work?", "markdown": window._markdown(),
            "tags": ["da-assistant"], "sync": True, "notebook": "nb2"})
        self.assertIn("With poles.", asked["markdown"])
        self.assertFalse(window.stop_button.get_visible())

    def test_again_it_goes_into_the_same_note(self):
        there = support.StandInNotesnook(self, save_note=saved)
        window = self.window()
        self.save(window)
        self.assertEqual(self.save(window), "Saved to Notesnook: the note is up to date")
        self.assertEqual(there.asked[-1][1]["replaces"], {"id": "n1", "version": "1.a"})

    def test_a_note_the_user_changed_is_left_and_the_user_told(self):
        there = support.StandInNotesnook(self, save_note=saved)
        window = self.window()
        self.save(window)
        there.answers["save_note"] = saved(id="n2", version="2.b")
        self.assertIn("as a new note", self.save(window))
        there.answers["save_note"] = saved
        self.save(window)
        self.assertEqual(there.asked[-1][1]["replaces"], {"id": "n2", "version": "2.b"})

    def test_what_was_saved_is_no_part_of_what_a_model_is_sent(self):
        from assistant.ui.chat import history_for
        support.StandInNotesnook(self, save_note=saved)
        window = self.window()
        self.save(window)
        self.assertNotIn("n1", repr(history_for(window.conversation)))

    def test_pictures_go_where_they_belong(self):
        there = support.StandInNotesnook(self, save_note=saved)
        image = {"kind": "image", "id": 1, "name": "our [old] tent.png", "mime": "image/png",
                 "base64": "QUJD", "label": "our tent.png, 4 KB"}
        text = {"kind": "text", "id": 2, "name": "log.txt", "text": "a line",
                "label": "log.txt, 1 line"}
        with mock.patch.object(attachments, "describe", lambda a: a["label"]):
            turn = attachments.compose("What is this?", [text, image])
        window = self.window([turn], screenshot=PNG)
        self.save(window)
        asked = there.asked[-1][1]
        self.assertEqual(asked["markdown"], (
            "## Screenshot\n\n![Screenshot](picture-1)\n\n## You\n\nWhat is this?\n\n"
            "- 📎 log.txt, 1 line\n\n![our old tent.png](picture-2)"))
        self.assertEqual(asked["pictures"], [
            {"name": "picture-1", "mime": "image/png",
             "data": base64.b64encode(PNG).decode()},
            {"name": "picture-2", "mime": "image/png", "data": "QUJD"}])
        # What Copy and Save as Markdown write stays as it was.
        self.assertIn("- 📎 our tent.png, 4 KB", window._markdown())

    def test_not_signed_in_it_is_saved_without_them_and_the_user_told(self):
        there = support.StandInNotesnook(self, save_note=saved)
        there.answers["connection"] = {**there.answers["connection"], "isSignedIn": False}
        window = self.window(screenshot=PNG)
        self.assertIn("without its pictures", self.save(window))
        self.assertNotIn("pictures", there.asked[-1][1])
        self.assertNotIn("picture-1", there.asked[-1][1]["markdown"])

    def test_off_there_is_no_button_and_switched_on_it_comes(self):
        self.config.notesnook_enabled = False
        window = self.window()
        self.assertFalse(window.notes.button.get_visible())
        self.config.notesnook_enabled = True
        window.settings_changed()
        self.assertTrue(window.notes.button.get_visible())

    def test_nothing_to_save_no_key_and_an_answer_on_its_way(self):
        there = support.StandInNotesnook(self, save_note=saved)
        window = self.window([])
        self.assertEqual(self.save(window), "There is nothing to save yet")
        window = self.window()
        self.config.notesnook_key = ""
        self.assertEqual(self.save(window), notesaving.NO_KEY)
        self.config.notesnook_key = KEY
        window._cancel = threading.Event()
        self.assertIn("Wait for the answer", self.save(window))
        window._cancel = None
        self.assertEqual(there.asked, [])

    def test_a_refusal_and_a_notesnook_that_is_closed_are_said(self):
        window = self.window()
        self.assertRegex(self.save(window), "^Not saved to Notesnook: Notesnook isn't running")

        def refuse(_asked):
            raise ValueError("The notebook to save to isn't there.")
        support.StandInNotesnook(self, save_note=refuse)
        self.assertEqual(self.save(window),
                         "Not saved to Notesnook: The notebook to save to isn't there.")
        self.assertFalse(window.hint.get_visible())     # so that there is room for it
        window.notes.forget()
        self.assertTrue(window.hint.get_visible())
        self.assertFalse(window.notes.open_button.get_visible())

    def may(self, there, **more):
        there.answers["connection"] = {**there.answers["connection"], **more}

    def test_with_several_notebooks_it_asks_once_which(self):
        there = support.StandInNotesnook(self, save_note=saved)
        self.may(there, notebook=None)
        window = self.window()
        self.assertEqual(self.save(window), "Not saved yet: choose a notebook")
        self.assertEqual([tool for tool, _asked in there.asked], ["connection"])
        rows = window.notes.where.rows
        self.assertEqual([row.get_child().get_text() for row in rows.get_children()],
                         ["AI", "Work / Chats"])
        rows.emit("row-activated", rows.get_row_at_index(1))
        rows.emit("row-activated", rows.get_row_at_index(0))    # a second click
        self.until(lambda: not window.notes.busy)
        self.assertEqual(window.status.get_text(), "Saved to Notesnook, in AI")
        self.assertEqual(there.asked[-1][1]["notebook"], "nb2")
        self.assertEqual(Config(self.config.config_file).notesnook_notebook, "nb2")
        there.asked.clear()
        self.save(self.window())                                # and not again
        self.assertEqual([tool for tool, _asked in there.asked], ["connection", "save_note"])

    def test_the_notebook_chosen_is_gone_so_it_asks_again(self):
        there = support.StandInNotesnook(self, save_note=saved)
        self.config.notesnook_notebook = "nb9"
        self.assertEqual(self.save(self.window()), "Not saved yet: choose a notebook")
        self.may(there, canSaveAnywhere=True)
        self.assertEqual(self.save(self.window()), "Not saved yet: choose a notebook")
        self.assertNotIn("save_note", [tool for tool, _asked in there.asked])

    def test_with_no_notebook_to_save_to_it_says_how_to_allow_one(self):
        there = support.StandInNotesnook(self, save_note=saved)
        self.may(there, notebook=None, notebooks=[], profile="My AI tools")
        window = self.window()
        self.assertEqual(self.save(window), "Not saved")
        self.assertIn("AI access for “My AI tools” to “Can read and change”",
                      window.notes.where.words.get_text())
        self.may(there, profile=None)                           # an earlier Notesnook
        self.save(window)
        self.assertIn("its AI access to “Can read", window.notes.where.words.get_text())
        self.may(there, canSaveAnywhere=True)
        self.assertIn("Saved to Notesnook", self.save(window))
        self.assertNotIn("notebook", there.asked[-1][1])

    def test_closed_before_it_could_ask_where_the_user_is_told(self):
        there = support.StandInNotesnook(self, save_note=saved)
        self.may(there, notebook=None)
        window = self.window()
        keeper = window.notes
        keeper.save()
        window.destroy()
        self.until(lambda: not keeper.busy)
        self.until(lambda: self.told)
        self.assertIn("choose a notebook for it in Settings > Notesnook", self.told[0])

    def test_stop_gives_the_window_back_at_once(self):
        there = support.StandInNotesnook(self, save_note=saved)
        there.silent.set()
        window = self.window()
        window.notes.save()
        self.assertTrue(window.stop_button.get_visible())
        self.assertEqual(window.status.get_text(), "Asking Notesnook…")
        window.stop_button.clicked()
        self.assertFalse(window.notes.busy)
        self.assertFalse(window.stop_button.get_visible())
        self.assertEqual(window.status.get_text(), "Stopped")
        there.silent.clear()
        self.assertEqual(self.save(window), "Saved to Notesnook, in AI")

    def test_stopped_while_it_saves_the_note_may_be_there(self):
        slow = threading.Event()
        self.addCleanup(slow.set)
        support.StandInNotesnook(self, save_note=lambda a: slow.wait(10) and saved(a))
        window = self.window()
        window.notes.save()
        self.until(lambda: window.status.get_text() == "Saving to Notesnook…")
        window._stop()
        self.assertIn("may have been saved all the same", window.status.get_text())

    def test_closed_while_it_saves_the_user_hears_of_a_failure(self):
        there = support.StandInNotesnook(self)
        there.not_ready = 1
        window = self.window()
        keeper = window.notes
        keeper.save()
        window.destroy()
        self.until(lambda: not keeper.busy)
        self.assertRegex(self.told[0], "^Not saved to Notesnook")

    def test_a_question_asked_meanwhile_keeps_its_status_line_and_its_stop(self):
        slow = threading.Event()
        support.StandInNotesnook(self, save_note=lambda a: slow.wait(10) and saved(a))
        window = self.window()
        window.notes.save()
        self.until(lambda: window.status.get_text() == "Saving to Notesnook…")
        window._cancel = threading.Event()              # an answer on its way
        window.status.set_text("Thinking…")
        slow.set()
        self.until(lambda: not window.notes.busy)
        self.assertEqual(window.status.get_text(), "Thinking…")
        window._finish_stream()
        self.assertFalse(window.stop_button.get_visible())
        self.assertTrue(window.notes.open_button.get_visible())

    def test_the_note_is_opened_from_the_window(self):
        there = support.StandInNotesnook(self, save_note=saved, open_note={"id": "n1"})
        window = self.window()
        self.assertFalse(window.notes.open_button.get_visible())
        self.save(window)
        window.notes.open_button.clicked()
        self.until(lambda: not window.notes.busy)
        self.assertEqual(there.asked[-1], ("open_note", {"id": "n1"}))
        self.assertIn("Opened in Notesnook", window.status.get_text())
        window._clear()
        self.assertFalse(window.notes.open_button.get_visible())

    def test_after_clear_a_new_conversation_is_a_new_note_and_undo_brings_the_old(self):
        there = support.StandInNotesnook(self, save_note=saved)
        window = self.window()
        self.save(window)
        window._clear()
        window._undo_clear()
        self.save(window)
        self.assertIn("replaces", there.asked[-1][1])
        window._clear()
        window._append_turn({"role": "user", "content": "Other"})
        self.save(window)
        self.assertNotIn("replaces", there.asked[-1][1])

    def test_what_it_is_called(self):
        for turns, title in (
                ([{"role": "user", "content": "x " * 100}], "W: " + "x " * 39 + "x…"),
                ([{"role": "user", "content": "\n\n## Why?\nmore"}], "W: Why?"),
                ([{"role": "user", "content": "text", "display": "_Reading…_",
                   "plain_display": "*Translate* this"}], "W: Translate this"),
                ([{"role": "lookup", "heading": "Look up: tent", "content": ""}],
                 "W: Look up: tent"),
                ([], "W")):
            self.assertEqual(notesaving.title_for("W", turns), title)


RECEIPT = {"id": "n7", "title": "House papers", "notebooks": ["Home"], "tags": [],
           "dateEdited": 1_790_000_000_000,
           "markdown": "# Bills\n\n## Boiler\n\nBoiler receipt: **£1,240** on 3 May 2019.\n"}


class Asking(Case):
    def ask(self, question="When did I buy the boiler?", turns=3, **kwargs):
        from assistant.ui.notes_windows import AskNotesWindow
        window = AskNotesWindow(self.app, question=question, **kwargs)
        self.addCleanup(window.destroy)
        window._send()
        self.until(lambda: window._cancel is None and len(window.conversation) >= turns)
        return window

    def test_planned_searched_checked_answered_and_its_quotes_checked(self):
        there = support.StandInNotesnook(
            self, find_notes={"notes": [RECEIPT], "total": 1}, open_note={"id": "n7"})
        window = self.ask()
        self.assertEqual([c["kind"] for c in self.client.calls], ["plan", "check", "answer"])
        looked_for = dict(there.asked)["find_notes"]
        self.assertEqual(looked_for["queries"],
                         ["boiler receipt", "boiler OR receipt", "buy OR boiler"])
        self.assertEqual(looked_for["exceptTags"], ["local-only"])
        answer = self.client.calls[2]
        self.assertIn("Boiler receipt: £1,240 on 3 May 2019.", answer["system"])
        self.assertIn("House papers", answer["system"])
        self.assertFalse(answer["web"])
        _question, said, sources = window.conversation
        self.assertEqual([check["ok"] for check in said["checks"]], [True])
        self.assertIn("House papers", sources["html"])
        self.assertIn("note in Home, edited", sources["html"])
        self.assertNotIn("Encyclopedia", sources["html"] + window._markdown())
        self.assertIn("Click a note", sources["html"])
        self.assertNotIn("Click a note", window._markdown())    # nothing to click there
        # A citation opens the note.
        window._follow_encyclopedia("enc://cite/1/1")
        self.until(lambda: not window.notes.busy)
        self.assertEqual(there.asked[-1], ("open_note", {"id": "n7"}))

    def test_a_citation_in_other_brackets_opens_the_note_too(self):
        there = support.StandInNotesnook(self, find_notes={"notes": [RECEIPT], "total": 1})
        self.client.answer = 'You paid "£1,240 on 3 May 2019"【1†L1】.'
        window = self.ask()
        said = window.conversation[1]
        self.assertIn("(enc://cite/1/1)", said["display"])
        self.assertTrue(said["content"].endswith("[1]."))
        self.assertEqual([check["cited"] for check in said["checks"]], [[1]])
        window._follow_encyclopedia("enc://cite/1/1")
        self.until(lambda: not window.notes.busy)
        self.assertEqual(there.asked[-1], ("open_note", {"id": "n7"}))

    def test_a_quotation_that_is_not_in_the_notes_is_marked(self):
        support.StandInNotesnook(self, find_notes={"notes": [RECEIPT], "total": 1})
        self.client.answer = 'It says "the boiler was free of charge" [1].'
        window = self.ask()
        self.assertEqual([c["ok"] for c in window.conversation[1]["checks"]], [False])
        self.assertIn("⚠", window._markdown())

    def test_searched_again_when_the_first_search_was_not_enough(self):
        rounds = []

        def find(asked):
            rounds.append(asked["queries"])
            return {"notes": [RECEIPT] if len(rounds) > 1 else [], "total": 0}
        support.StandInNotesnook(self, find_notes=find)
        self.client.check = {"enough": False, "queries": ["heating bill"]}
        self.ask()
        self.assertEqual(rounds[1][0], "heating bill")
        self.assertIn("£1,240", self.client.calls[-1]["system"])

    def test_nothing_found_the_model_is_told_so(self):
        support.StandInNotesnook(self, find_notes={"notes": [], "total": 0})
        self.client.answer = "Your notes don't say."
        self.ask(turns=2)
        self.assertIn(prompts.ASK_NOTES_NOTHING, self.client.calls[-1]["system"])

    def test_no_notes_to_read_or_no_notesnook_and_no_model_is_asked(self):
        window = self.ask(turns=2)
        self.assertIn("isn't running", window.conversation[-1]["content"])
        there = support.StandInNotesnook(self)
        there.answers["connection"] = {"notes": 0, "isSignedIn": True}
        window = self.ask(turns=2)
        self.assertIn("none of your notes", window.conversation[-1]["content"])
        self.assertEqual(self.client.calls, [])

    def test_stop_while_notesnook_is_locked(self):
        support.StandInNotesnook(self).not_ready = 10 ** 6
        from assistant.ui.notes_windows import AskNotesWindow
        window = AskNotesWindow(self.app, question="When?")
        self.addCleanup(window.destroy)
        window._send()
        self.until(lambda: "unlock it" in window.status.get_text())
        window._stop()
        self.assertIsNone(window._cancel)
        self.assertEqual(window.status.get_text(), "Stopped")
        self.assertEqual(self.client.calls, [])

    def test_a_conversation_saved_from_here_is_no_diary(self):
        support.StandInNotesnook(self, find_notes={"notes": [
            {**RECEIPT, "tags": [notes.OWN_TAG]}], "total": 1})
        self.ask()
        self.assertIn("a saved conversation with an AI", self.client.calls[-1]["system"])


class WhichModels(unittest.TestCase):
    """Ask Your Notes is private even with Privacy Mode off, unless the settings say."""

    def start(self, **settings):
        from assistant import app as app_module
        config = Config(os.path.join(tempfile.gettempdir(), "da-none.json"))
        for key, value in {"api_key": "k", "notesnook_key": KEY, **settings}.items():
            setattr(config, key, value)
        started, opened, told = [], [], []

        def session(given, uses, wait, kept=None):
            started.append(given)
            return "a private session"
        app = types.SimpleNamespace(
            config=config, notify=lambda words, urgency="low": told.append(words),
            show_settings=lambda: opened.append("settings"),
            _answer_role=lambda: "text", _from_clipboard=lambda pick: None,
            _start_privacy=lambda uses: "as Privacy Mode says")
        app._start_notes_privacy = types.MethodType(
            app_module.Assistant._start_notes_privacy, app)
        with mock.patch.object(app_module.privacy_module.PrivacySession, "start", session), \
                mock.patch("assistant.ui.notes_windows.AskNotesWindow",
                           lambda _app, privacy, question: opened.append(privacy)):
            app_module.Assistant.ask_notes(app)
        self.assertFalse(config.privacy_mode and not settings.get("privacy_mode"))
        return started, opened, told

    def test_private_with_privacy_mode_off(self):
        started, opened, _told = self.start()
        self.assertEqual(opened, ["a private session"])
        self.assertTrue(started[0].privacy_mode)

    def test_any_model_when_the_settings_allow_it(self):
        self.assertEqual(self.start(notes_any_model=True)[:2], ([], ["as Privacy Mode says"]))

    def test_privacy_mode_on_is_as_everywhere(self):
        self.assertEqual(self.start(privacy_mode=True, notes_any_model=True)[1],
                         ["as Privacy Mode says"])

    def test_no_key_yet(self):
        _started, opened, told = self.start(notesnook_key="")
        self.assertEqual(opened, ["settings"])
        self.assertIn("Settings > Notesnook", told[0])


class Page(Case):
    def page(self):
        from assistant.ui.dialogs import SettingsDialog
        from assistant.ui.notesnook_page import NotesnookPage
        page = NotesnookPage(self.config, SettingsDialog._combo, SettingsDialog._label)
        window = Gtk.OffscreenWindow()
        window.add(page)
        window.show_all()
        self.addCleanup(window.destroy)
        return page

    def test_test_connection_says_what_may_be_done_and_lists_the_notebooks(self):
        support.StandInNotesnook(self)
        self.config.notesnook_key = ""
        page = self.page()
        self.assertEqual(page.status.get_text(), "")        # nothing asked with no key
        page.key.set_text(f"  {KEY} ")
        page.test.clicked()
        self.until(lambda: page.test.get_sensitive())
        self.assertEqual(page.status.get_text(),
                         "OK — this app can read 2 notes and save to 2 notebooks.")
        page.notebook.set_active_id("nb2")
        self.assertEqual(page.values(), {
            "notesnook_enabled": True, "notesnook_key": KEY, "notesnook_notebook": "nb2",
            "notes_strict": True, "notes_any_model": False})

    def test_what_happens_with_no_notebook_chosen_is_said(self):
        there = support.StandInNotesnook(self)
        usual = there.answers["connection"]
        page = self.page()
        for may, words in (
                ({}, "None chosen here: AI, as set in Notesnook"),
                ({"notebook": None}, "None chosen here: asked for when you save"),
                ({"notebook": None, "canSaveAnywhere": True},
                 "None chosen here: in no notebook")):
            there.answers["connection"] = {**usual, **may}
            page.test.clicked()
            self.until(lambda: page.test.get_sensitive())
            self.assertEqual(page.notebook.get_active_text(), words)
        there.answers["connection"] = {**usual, "notebook": None, "notebooks": [],
                                       "profile": "DA Assistant"}
        page.test.clicked()
        self.until(lambda: page.test.get_sensitive())
        self.assertIn("save nowhere yet. In Notesnook, right-click the notebook to save to "
                      "and set its AI access for “DA Assistant”", page.status.get_text())

    def test_opened_with_a_key_the_notebooks_come_by_themselves(self):
        support.StandInNotesnook(self)
        self.config.notesnook_notebook = "nb2"
        page = self.page()
        self.until(lambda: page.status.get_text())
        self.assertEqual(page.notebook.get_active_text(), "Work / Chats")

    def test_closed_nothing_is_said_until_asked_and_the_choice_stays(self):
        self.config.notesnook_notebook = "nb2"
        page = self.page()
        self.until(lambda: page.test.get_sensitive())
        self.assertEqual(page.status.get_text(), "")
        self.assertEqual(page.values()["notesnook_notebook"], "nb2")
        page.test.clicked()
        self.until(lambda: page.test.get_sensitive())
        self.assertIn("Failed — Notesnook isn't running", page.status.get_text())

    def test_a_notebook_no_longer_to_be_saved_to_is_said_to_be(self):
        support.StandInNotesnook(self)
        self.config.notesnook_notebook = "nb9"
        page = self.page()
        self.until(lambda: page.status.get_text())
        self.assertIn("no longer", page.notebook.get_active_text())
        self.assertEqual(page.values()["notesnook_notebook"], "nb9")

    def test_off_nothing_is_asked(self):
        there = support.StandInNotesnook(self)
        self.config.notesnook_enabled = False
        page = self.page()
        self.assertFalse(page.section.get_sensitive())
        support.pump(lambda: False, 0.2)
        self.assertEqual(there.asked, [])

    def test_closed_while_it_asks(self):
        support.StandInNotesnook(self).silent.set()
        page = self.page()
        job = page._job
        page.destroy()
        self.assertTrue(job.over)


def _png():
    import io

    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (8, 8), "teal").save(out, "PNG")
    return out.getvalue()


PNG = _png()

if __name__ == "__main__":
    unittest.main()
