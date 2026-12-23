"""DA Notesnook Unofficial, saved to and asked from this app: the connection
(assistant/notesnook.py), the notes as passages (assistant/reference/notes.py), and what
is kept of it in the settings. The windows are in tests/test_notes_windows.py."""

import base64
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

import tests.support as support

from assistant import hotkeys, notesnook
from assistant.config import DEFAULTS, IN_KEYCHAIN, OWN_SECRETS, SECRETS, Config
from assistant.keychain import MemoryKeychain
from assistant.reference import notes


class Connection(unittest.TestCase):
    def setUp(self):
        self.store = notesnook.Notesnook(support.StandInNotesnook.KEY)

    def test_what_is_asked_and_what_comes_back(self):
        there = support.StandInNotesnook(
            self, find_notes={"notes": [], "total": 0}, open_note={"id": "n1"},
            save_note={"id": "n1", "version": "1.a", "hasReplaced": False,
                       "title": "T", "notebooks": ["AI"]})
        self.assertEqual(self.store.connection()["notes"], 2)
        self.store.find(["a b"], limit=3, characters=100, without_tags=["x"])
        saved = self.store.save("T", "text", notebook="nb1", tags=["da-assistant"],
                                replaces={"id": "n0", "version": "0.b", "more": 1})
        self.store.open("n1")
        self.assertEqual(saved["version"], "1.a")
        self.assertEqual(there.asked, [
            ("connection", {}),
            ("find_notes", {"queries": ["a b"], "limit": 3, "characters": 100,
                            "exceptTags": ["x"]}),
            ("save_note", {"title": "T", "markdown": "text", "tags": ["da-assistant"],
                           "sync": True, "notebook": "nb1",
                           "replaces": {"id": "n0", "version": "0.b"}}),
            ("open_note", {"id": "n1"})])

    def test_a_refusal_is_said_in_notesnooks_words(self):
        def refuse(_asked):
            raise ValueError("The notebook to save to isn't there.")
        support.StandInNotesnook(self, save_note=refuse)
        with self.assertRaisesRegex(notesnook.NotesError, "isn't there"):
            self.store.save("T", "text")

    def test_nothing_there(self):
        with self.assertRaises(notesnook.NotRunning):
            self.store.connection()

    def test_a_socket_left_by_a_notesnook_that_was_killed(self):
        import socket
        os.makedirs(os.path.dirname(support.NOTESNOOK_SOCKET), exist_ok=True)
        left = socket.socket(socket.AF_UNIX)
        left.bind(support.NOTESNOOK_SOCKET)
        left.close()
        self.addCleanup(os.unlink, support.NOTESNOOK_SOCKET)
        with self.assertRaises(notesnook.NotRunning):
            self.store.connection()

    def test_a_key_it_does_not_know_and_one_for_an_ai_tool(self):
        there = support.StandInNotesnook(self)
        with self.assertRaisesRegex(notesnook.WrongKey, "doesn't know this key"):
            notesnook.Notesnook("nn_other").connection()
        there.answers.clear()                       # an AI tool has none of these tools
        with self.assertRaisesRegex(notesnook.WrongKey, "one for an AI tool"):
            self.store.connection()

    def test_one_that_takes_the_question_and_says_nothing_is_not_waited_for(self):
        there = support.StandInNotesnook(self)
        there.silent.set()
        began = time.monotonic()
        with mock.patch.object(notesnook, "ANSWER_SECONDS", 0.3), \
                self.assertRaisesRegex(notesnook.NotesError, "did not answer in 0.3 seconds"):
            self.store.connection()
        self.assertLess(time.monotonic() - began, 3)

    def test_stop_ends_the_wait_at_once(self):
        there = support.StandInNotesnook(self)
        there.silent.set()
        cancel = threading.Event()
        threading.Timer(0.1, cancel.set).start()
        began = time.monotonic()
        with self.assertRaises(notesnook.Cancelled):
            self.store.connection(cancel)
        self.assertLess(time.monotonic() - began, 3)

    def test_locked_it_is_waited_for_and_the_user_told(self):
        there = support.StandInNotesnook(self)
        there.not_ready, said = 2, []
        self.assertEqual(self.store.ready(said.append)["notes"], 2)
        self.assertEqual(said, ["Waiting for Notesnook: unlock it if it asks…"])

    def test_locked_for_good(self):
        support.StandInNotesnook(self).not_ready = 10 ** 6
        with self.assertRaisesRegex(notesnook.NotReady, "locked"):
            self.store.ready(lambda _words: None, seconds=0.1)

    def test_closed_it_is_started_once_and_waited_for(self):
        started, said = [], []

        def start(env):
            started.append(env)
            threading.Timer(0.7, support.StandInNotesnook, (self,)).start()

        with mock.patch.object(notesnook, "start", start):
            self.assertEqual(self.store.ready(said.append, env={"A": "b"})["notes"], 2)
        self.assertEqual(started, [{"A": "b"}])
        self.assertEqual(said, ["Starting Notesnook…"])

    def test_closed_with_no_command_to_start_it(self):
        with self.assertRaises(notesnook.NotRunning):
            self.store.ready(lambda _words: None)

    def test_the_command_it_leaves_starts_it_apart_from_this_app(self):
        with tempfile.TemporaryDirectory() as folder:
            told = os.path.join(folder, "told")
            command = os.path.join(folder, "notesnook-da-mcp")
            with open(command, "w") as f:
                f.write(f'#!/bin/sh\necho "$1 $OF_THE_USER $(ps -o sid= $$)" > {told}.part\n'
                        f'mv {told}.part {told}\n')
            os.chmod(command, 0o700)
            with mock.patch.object(notesnook, "launcher", lambda: command):
                notesnook.start({"OF_THE_USER": "yes", "PATH": os.environ["PATH"]})
            self.assertTrue(support.pump(lambda: os.path.exists(told)))
            with open(told) as f:
                flag, mine, session = f.read().split()
        self.assertEqual((flag, mine), ("--open", "yes"))
        self.assertNotEqual(int(session), os.getsid(0))

    def test_only_a_socket_of_this_users_is_given_the_key(self):
        there = support.StandInNotesnook(self)
        with mock.patch.object(notesnook.os, "getuid", lambda: os.geteuid() + 1), \
                self.assertRaises(notesnook.NotRunning):
            self.store.connection()
        self.assertEqual(there.asked, [])

    def test_too_large_is_said_before_anything_is_sent(self):
        there = support.StandInNotesnook(self)
        picture = {"name": "picture-1", "mime": "image/png", "data": "A" * 400}
        with mock.patch.object(notesnook, "LARGEST_PICTURE", 200), \
                self.assertRaisesRegex(notesnook.NotesError, "picture-1 is larger"):
            self.store.save("T", "![x](picture-1)", [picture])
        with mock.patch.object(notesnook, "MOST_SENT", 300), \
                self.assertRaisesRegex(notesnook.NotesError, "with its pictures"):
            self.store.save("T", "![x](picture-1)", [picture])
        self.assertEqual(there.asked, [])

    def test_half_a_character_does_not_stop_a_save(self):
        there = support.StandInNotesnook(self, save_note={"id": "n", "version": "v"})
        self.store.save("T", "half \ud83d")
        self.assertEqual(there.asked[0][1]["markdown"], "half ?")

    def test_a_long_note_comes_whole(self):
        text = "é" * 3_000_000
        support.StandInNotesnook(self, find_notes={"notes": [{"markdown": text}]})
        self.assertEqual(self.store.find(["x"])["notes"][0]["markdown"], text)

    def test_where_it_listens_is_where_notesnook_says(self):
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/run/user/7"}):
            self.assertEqual(support.notesnook_socket_path(),
                             "/run/user/7/notesnook-da/mcp.sock")
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "", "XDG_CONFIG_HOME": "/c"}):
            self.assertEqual(support.notesnook_socket_path(),
                             "/c/Notesnook DA/notesnook-da/mcp.sock")


def note(number, markdown, title=None, **more):
    return {"id": f"n{number}", "title": title or f"Note {number}", "notebooks": [],
            "tags": [], "dateEdited": 1_790_000_000_000, "markdown": markdown, **more}


class Passages(unittest.TestCase):
    def test_what_is_searched_for(self):
        self.assertEqual(notes.searches("When did I buy the boiler?", ["boiler receipt"]),
                         ["boiler receipt", "boiler OR receipt", "buy OR boiler"])
        # What Notesnook's search reads as signs of its own is words here.
        for query in notes.searches('title:"x" OR (NOT secret*)', ['a:b "c d" -e']):
            self.assertNotRegex(query, r'[:"()*-]')

    def test_sections_follow_the_headings_and_code_is_kept(self):
        text = "Before.\n\n## One\n\nFirst.\n\n```\n# not a heading\n```\n\n# Two\n\nLast."
        self.assertEqual(notes.sections_of(text), [
            ("Start", "Before."), ("One", "First.\n\n# not a heading"), ("Two", "Last.")])

    def test_a_long_section_is_cut_where_a_paragraph_ends(self):
        text = "\n\n".join(["word " * 200] * 6)
        parts = notes.sections_of(text)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= notes.SECTION_CHARS for _heading, part in parts))
        self.assertEqual(" ".join(part for _h, part in parts).split(), text.split())

    def test_text_is_plain_so_that_a_quotation_is_found_in_it(self):
        for markdown, plain in (
                ("**Bold** and _slanted_ and ~~gone~~", "Bold and slanted and gone"),
                ("snake_case_name and 5 * 3 * 2", "snake_case_name and 5 * 3 * 2"),
                (r"1\. not a list \*here\*", "1. not a list *here*"),
                ("[the shop](https://a.example/b)", "the shop (https://a.example/b)"),
                ("[https://a.example](https://a.example)", "https://a.example"),
                ("![our tent](x.png)", "[picture: our tent]"),
                ("`a_b_c` stays", "a_b_c stays"),
                ("| --- | :-: |", "")):
            self.assertEqual(notes.plain(markdown), plain)

    def test_a_page_in_one_line_does_not_take_long(self):
        began = time.monotonic()
        for line in ("[" * 100_000, "*a " * 40_000, "_" * 100_000, "`" * 100_001,
                     "word **bold** " * 8_000, "![" * 50_000, "\\" * 100_000):
            notes.plain(line)
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(notes.plain("word **bold** " * 1_000).split(),
                         ["word", "bold"] * 1_000)

    def test_the_sections_that_fit_best_come_first_and_few_of_one_note(self):
        found = [note(1, "\n\n".join(f"## Part {n}\n\nthe boiler, {n}" for n in range(9))),
                 note(2, "Nothing of it.", title="Shopping"),
                 note(3, "The boiler: boiler receipt, 2019.", title="Boiler receipt")]
        chosen = notes.passages(found, ["boiler receipt"])
        self.assertEqual(chosen[0]["article"], "n3")
        self.assertEqual(sum(p["article"] == "n1" for p in chosen), notes.PER_NOTE)

    def test_no_more_than_there_is_room_for(self):
        found = [note(n, "boiler " * 400) for n in range(30)]
        chosen = notes.passages(found, ["boiler"], budget=5_000)
        self.assertLessEqual(sum(len(p["text"]) for p in chosen), 5_000)
        again = notes.passages(found, ["boiler"], budget=5_000,
                               exclude={(p["article"], p["section"]) for p in chosen})
        self.assertFalse({p["article"] for p in chosen} & {p["article"] for p in again})

    def test_a_saved_conversation_is_said_to_be_one(self):
        self.assertIn("a saved conversation with an AI",
                      notes.about(note(1, "x", tags=[notes.OWN_TAG], notebooks=["AI"])))
        self.assertRegex(notes.about(note(1, "x", notebooks=["Home"])),
                         r"^note in Home, edited \d+ \w+ 2026$")


class Settings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def _config(self):
        chain = MemoryKeychain()
        return Config(os.path.join(self.dir.name, "c.json"), keychain=chain), chain

    def test_off_and_private_to_begin_with(self):
        self.assertEqual([DEFAULTS[key] for key in (
            "notesnook_enabled", "notes_any_model", "notes_strict", "notesnook_key")],
            [False, False, True, ""])

    def test_the_key_is_kept_in_the_keyring_and_not_in_the_file(self):
        config, chain = self._config()
        config.notesnook_key, config.notesnook_enabled = "nn_secret", True
        config.save()
        self.assertEqual(chain.get("notesnook_key"), "nn_secret")
        with open(config.config_file) as f:
            self.assertNotIn("nn_secret", f.read())
        again = Config(config.config_file, keychain=chain)
        self.assertEqual((again.notesnook_key, again.notesnook_enabled),
                         ("nn_secret", True))
        again.notesnook_key = ""
        again.save()
        self.assertFalse(chain.get("notesnook_key"))

    def test_it_is_no_providers_key(self):
        # What is asked before a key goes to an address is not asked of one that goes to
        # none.
        self.assertFalse(set(OWN_SECRETS) & set(SECRETS))
        self.assertEqual(set(IN_KEYCHAIN), set(OWN_SECRETS) | set(SECRETS))
        config, _chain = self._config()
        config.notesnook_key = "nn_secret"
        self.assertEqual(config.secrets_in_the_clear(), [])

    def test_no_key_is_bound_and_no_action_offered_while_it_is_off(self):
        config, _chain = self._config()
        names = [name for name, _label, _key in hotkeys.enabled_actions(config)]
        self.assertNotIn("ask_notes", names)
        config.notesnook_enabled = True
        names = [name for name, _label, _key in hotkeys.enabled_actions(config)]
        self.assertIn("ask_notes", names)
        self.assertNotIn("ask_encyclopedia", names)
        self.assertNotIn("ask_notes", hotkeys.LEGACY_KEYS)


class Pictures(unittest.TestCase):
    def test_one_too_large_is_made_smaller_and_the_rest_are_left_as_they_are(self):
        import io

        from PIL import Image

        from assistant.ui import notesaving
        small = {"name": "a.webp", "mime": "image/webp", "base64": "QUJD"}
        self.assertEqual(notesaving.ready_picture(small, "picture-1"),
                         {"name": "picture-1", "mime": "image/webp", "data": "QUJD"})
        out = io.BytesIO()
        Image.effect_noise((900, 900), 90).convert("RGBA").save(out, "PNG")
        with mock.patch.object(notesnook, "LARGEST_PICTURE", 200_000):
            made = notesaving.ready_picture({"name": "s", "mime": "image/png"},
                                            "picture-2", out.getvalue())
        data = base64.b64decode(made["data"])
        self.assertLessEqual(len(data), 200_000)
        self.assertEqual((made["mime"], Image.open(io.BytesIO(data)).format),
                         ("image/jpeg", "JPEG"))


if __name__ == "__main__":
    unittest.main()
