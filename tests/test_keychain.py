"""The API key lives in the keychain, never in config.json.

Every Config here has a file of its own, so its secrets go to a MemoryKeychain - or to
one handed in, standing in for the desktop's keyring across two runs. Nothing here
reads or writes the real keyring.
"""

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (the suite's own cache, before the app is imported)

from assistant.config import DEFAULTS, RETIRED_DEFAULTS, Config
from assistant.keychain import KeychainError, MemoryKeychain, SystemKeychain


class CountingKeychain(MemoryKeychain):
    def __init__(self):
        super().__init__()
        self.writes = 0

    def set(self, name, value):
        self.writes += 1
        super().set(name, value)


class LockedKeychain(MemoryKeychain):
    """A keyring that is there but refuses: locked, or its unlock prompt dismissed."""

    def get(self, name):
        raise KeychainError("Could not read the keyring: locked")

    def set(self, name, value):
        raise KeychainError("Could not write to the keyring: locked")


class KeyInTheKeychain(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.json")

    def _file(self):
        with open(self.path) as f:
            return json.load(f)

    def _write(self, values):
        with open(self.path, "w") as f:
            json.dump(values, f)
        os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)

    def test_a_config_with_its_own_file_never_reaches_the_keyring(self):
        self.assertIsInstance(Config(self.path).keychain, MemoryKeychain)

    def test_the_key_is_saved_to_the_keychain_and_not_the_file(self):
        keychain = MemoryKeychain()
        config = Config(self.path, keychain=keychain)
        config.api_key = "sk-secret"
        config.default_language = "Japanese"
        config.save()
        self.assertNotIn("api_key", self._file())
        with open(self.path) as f:
            self.assertNotIn("sk-secret", f.read())
        self.assertEqual(keychain.get("api_key"), "sk-secret")
        # The next run reads it back from there.
        again = Config(self.path, keychain=keychain)
        self.assertEqual(again.api_key, "sk-secret")
        self.assertEqual(again.default_language, "Japanese")

    def test_a_key_left_in_the_file_moves_to_the_keychain(self):
        self._write({"api_key": "sk-old", "max_tokens": 2048})
        keychain = MemoryKeychain()
        config = Config(self.path, keychain=keychain)
        self.assertEqual(config.api_key, "sk-old")
        self.assertEqual(keychain.get("api_key"), "sk-old")
        self.assertEqual(self._file()["max_tokens"], 2048)
        self.assertNotIn("api_key", self._file())
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_the_keychains_key_wins_over_a_stale_one_in_the_file(self):
        keychain = MemoryKeychain()
        keychain.set("api_key", "sk-current")
        self._write({"api_key": "sk-stale"})
        self.assertEqual(Config(self.path, keychain=keychain).api_key, "sk-current")
        self.assertNotIn("api_key", self._file())

    def test_saving_other_settings_does_not_touch_the_keychain(self):
        keychain = CountingKeychain()
        config = Config(self.path, keychain=keychain)
        config.api_key = "sk-secret"
        config.save()
        self.assertEqual(keychain.writes, 1)
        # Settings writes every field back on OK, the key unchanged among them.
        config.api_key = "sk-secret"
        config.use_premium = True
        config.save()
        self.assertEqual(keychain.writes, 1)
        self.assertEqual(keychain.get("api_key"), "sk-secret")

    def test_clearing_the_key_removes_it_from_the_keychain(self):
        keychain = MemoryKeychain()
        config = Config(self.path, keychain=keychain)
        config.api_key = "sk-secret"
        config.save()
        config.api_key = ""
        config.save()
        self.assertIsNone(keychain.get("api_key"))
        self.assertEqual(Config(self.path, keychain=keychain).api_key, "")

    def test_a_locked_keyring_keeps_the_files_key_rather_than_losing_it(self):
        self._write({"api_key": "sk-old"})
        config = Config(self.path, keychain=LockedKeychain())
        self.assertEqual(config.api_key, "sk-old")
        self.assertIn("locked", config.keychain_error)
        config.use_premium = True
        config.save()
        self.assertEqual(self._file()["api_key"], "sk-old")

    def test_a_new_key_the_keyring_refuses_is_used_but_not_written(self):
        config = Config(self.path, keychain=LockedKeychain())
        config.api_key = "sk-typed"
        config.default_language = "French"
        with self.assertRaises(KeychainError):
            config.save()
        self.assertEqual(config.api_key, "sk-typed")          # for this run
        self.assertNotIn("api_key", self._file())             # never in plain text
        self.assertEqual(self._file()["default_language"], "French")

    def test_a_settings_save_about_something_else_keeps_the_files_key(self):
        """The Settings dialog set every field it has, the key among them, unchanged;
        that marked the key changed, and save() took it out of the file before the
        keyring refused it. The next start had no key."""
        self._write({"api_key": "sk-old", "text_provider": "nanogpt"})
        config = Config(self.path, keychain=LockedKeychain())
        config.default_language = "German"
        config.api_key = config.api_key             # as the dialog's values() did
        with self.assertRaises(KeychainError):
            config.save()
        self.assertEqual(self._file()["api_key"], "sk-old")
        self.assertEqual(self._file()["default_language"], "German")
        self.assertEqual(Config(self.path, keychain=LockedKeychain()).api_key, "sk-old")

    def test_a_key_moved_to_its_provider_stays_in_the_file_under_its_new_name(self):
        """A settings file from before providers had names, pointing at OpenRouter: the
        key moves to openrouter_api_key at the first start - and with no keyring it
        used to be dropped from the file on the way."""
        self._write({"api_url": "https://openrouter.ai/api/v1/chat/completions",
                     "api_key": "sk-or-old"})
        config = Config(self.path, keychain=LockedKeychain())
        self.assertEqual(config.text_provider, "openrouter")
        self.assertEqual(config.openrouter_api_key, "sk-or-old")
        self.assertEqual(self._file().get("openrouter_api_key"), "sk-or-old")
        self.assertNotIn("api_key", self._file())
        again = Config(self.path, keychain=LockedKeychain())
        self.assertEqual(again.openrouter_api_key, "sk-or-old")

    def test_the_files_copy_goes_once_the_keyring_takes_it(self):
        self._write({"api_key": "sk-old"})
        keychain = MemoryKeychain()
        Config(self.path, keychain=keychain)
        self.assertNotIn("api_key", self._file())
        self.assertEqual(keychain.get("api_key"), "sk-old")

    def test_a_key_cleared_with_no_keyring_leaves_the_file(self):
        self._write({"api_key": "sk-old"})
        config = Config(self.path, keychain=LockedKeychain())
        config.api_key = ""
        config.save()
        self.assertNotIn("api_key", self._file())

    def test_a_detached_copy_shares_the_keychain_but_saves_nothing(self):
        keychain = CountingKeychain()
        config = Config(self.path, keychain=keychain)
        trial = config.detached(api_key="sk-trial")
        self.assertEqual(trial.api_key, "sk-trial")
        self.assertIs(trial.keychain, keychain)
        self.assertEqual(keychain.writes, 0)
        self.assertEqual(config.api_key, "")


class SystemKeychainFailures(unittest.TestCase):
    def test_no_secure_backend_is_a_problem_not_a_crash(self):
        import keyring
        from keyring.backends import fail
        before = keyring.get_keyring()
        keyring.set_keyring(fail.Keyring())
        try:
            chain = SystemKeychain()
            self.assertIn("keyring", chain.problem())
            with self.assertRaises(KeychainError):
                chain.set("api_key", "x")
            with self.assertRaises(KeychainError):
                chain.get("api_key")
        finally:
            keyring.set_keyring(before)


class _Stalled:
    """A keyring backend - not the real keyring - that answers only once let go: one
    that is locked, its password prompt unanswered."""

    def __init__(self, secrets=None):
        import threading

        import keyring.backend

        held = self

        class Backend(keyring.backend.KeyringBackend):
            priority = 5

            def get_password(self, service, name):
                held.asked.append(name)
                held.go.wait(30)
                return held.secrets.get(name)

            def set_password(self, service, name, value):
                held.go.wait(30)
                held.secrets[name] = value

            def delete_password(self, service, name):
                held.go.wait(30)
                held.secrets.pop(name, None)

        self.go = threading.Event()
        self.asked = []
        self.secrets = dict(secrets or {})
        self.backend = Backend()


class AKeyringThatDoesNotAnswer(unittest.TestCase):
    """A locked keyring waits for its password, for good with nobody there to give it:
    the app read up to nine keys from it at every start, before the tray icon was there,
    each with no limit. Now each call is given keychain.ANSWER_SECONDS, the calls after
    one that went unanswered fail at once, and the keys are read once it answers. No
    test here reaches the real keyring: the backend is one of the test's own."""

    def setUp(self):
        import keyring

        from assistant import keychain
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.json")
        self.keychain = keychain
        self.stalled = _Stalled({"api_key": "sk-kept"})
        before = keyring.get_keyring()
        keyring.set_keyring(self.stalled.backend)
        self.addCleanup(keyring.set_keyring, before)
        self.addCleanup(self._settle)
        self.answering = []
        self.addCleanup(self._forget_callbacks, list(keychain._answering))
        keychain.when_answering(lambda: self.answering.append(True))

    def _forget_callbacks(self, before):
        self.keychain._answering[:] = before

    def _settle(self, seconds=10):
        """Let the stalled call go, and wait for the keyring's thread to be idle."""
        import time
        self.stalled.go.set()
        deadline = time.monotonic() + seconds
        while self.keychain.waiting() and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_the_start_waits_for_it_once_and_briefly(self):
        import time
        started = time.monotonic()
        config = Config(self.path, keychain=SystemKeychain())
        took = time.monotonic() - started
        self.assertLess(took, self.keychain.ANSWER_SECONDS + 1.5)
        self.assertEqual(config.api_key, "")
        self.assertIn("did not answer", config.keychain_error)
        self.assertTrue(config.keychain.waiting())
        # Only the first key was asked for: the rest failed at once, not each in turn.
        self.assertEqual(self.stalled.asked, ["api_key"])

    def test_its_keys_are_read_once_it_answers(self):
        import time
        config = Config(self.path, keychain=SystemKeychain())
        self.assertEqual(config.api_key, "")
        self.stalled.go.set()                       # the password given
        deadline = time.monotonic() + 5
        while not self.answering and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.answering, [True], "told that it answers again")
        self.assertTrue(config.secrets_again())
        self.assertEqual(config.api_key, "sk-kept")
        self.assertIsNone(config.keychain_error)
        self.assertEqual(config.key_origins.get("api_key"), "https://nano-gpt.com:443")

    def test_a_key_typed_meanwhile_is_given_to_it_and_not_replaced(self):
        config = Config(self.path, keychain=SystemKeychain())
        config.openrouter_api_key = "sk-typed"
        with self.assertRaises(KeychainError):
            config.save()                           # still waiting: not taken
        self._settle(5)
        self.assertTrue(config.secrets_again())
        self.assertEqual(config.openrouter_api_key, "sk-typed")
        self.assertEqual(self.stalled.secrets.get("openrouter_api_key"), "sk-typed")
        self.assertEqual(config.api_key, "sk-kept")

    def test_a_call_given_up_before_it_began_is_never_made_late(self):
        import time
        chain = SystemKeychain()
        with self.assertRaises(self.keychain.NotAnswering):
            chain.get("api_key")
        with self.assertRaises(self.keychain.NotAnswering):
            chain.set("tinfoil_api_key", "sk-late")     # fails at once, not queued
        self._settle(5)
        time.sleep(0.2)
        self.assertNotIn("tinfoil_api_key", self.stalled.secrets)
        self.assertEqual(chain.get("api_key"), "sk-kept")   # asked again as before



class _Prompting(_Stalled):
    """keyring's Secret Service backend over a collection that is `locked`: any call
    then raises the desktop's unlock prompt (`prompts`), which stays up, queued behind
    the others, after the app has gone on without it and quit (KDE Wallet, GNOME
    Keyring), and waits for its password (`go`). keychain._state, standing in for the
    Locked property, says what `locked` is: neither prompts."""

    def __init__(self, secrets=None):
        super().__init__(secrets)
        self.locked = True
        self.prompts = []
        held, waits = self, self.backend

        class Backend(type(waits)):
            def get_password(self, service, name):
                held._unlock(("get", name))
                return held.secrets.get(name)

            def set_password(self, service, name, value):
                held._unlock(("set", name))
                held.secrets[name] = value

        self.backend = Backend()

    def _unlock(self, what):
        if self.locked:
            self.prompts.append(what)
            self.go.wait(30)
            self.locked = False


class ALockedKeyring(unittest.TestCase):
    """Each start read the keys, and each read of a locked KDE Wallet raised its unlock
    prompt, which stayed after the app went on without it and quit: one for every start,
    one after another. Now the start says it is locked, and the first action that needs
    a key asks for its password, once. Nothing here reaches the real keyring."""

    def setUp(self):
        import keyring

        from assistant import keychain
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.json")
        self.keychain = keychain
        self.ring = _Prompting({"api_key": "sk-kept"})
        before = keyring.get_keyring()
        keyring.set_keyring(self.ring.backend)
        self.addCleanup(keyring.set_keyring, before)
        real_state = keychain._state
        keychain._state = lambda b: ((keychain.LOCKED if self.ring.locked else keychain.OPEN)
                                     if b is self.ring.backend else keychain.UNKNOWN)
        self.addCleanup(setattr, keychain, "_state", real_state)
        self.addCleanup(self._settle)
        self.answering = []
        self.addCleanup(self._forget_callbacks, list(keychain._answering))
        keychain.when_answering(lambda: self.answering.append(True))

    def _forget_callbacks(self, before):
        self.keychain._answering[:] = before

    def _settle(self, seconds=10):
        import time
        self.ring.go.set()
        deadline = time.monotonic() + seconds
        while self.keychain.waiting() and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_the_start_raises_no_prompt_and_says_it_is_locked(self):
        import time
        started = time.monotonic()
        config = Config(self.path, keychain=SystemKeychain())
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.ring.prompts, [])
        self.assertEqual(config.api_key, "")
        self.assertIn("The keyring is locked", config.keychain_error)
        self.assertTrue(config.keychain.locked() and not config.keychain.waiting())
        config.openrouter_api_key = "sk-typed"
        with self.assertRaisesRegex(KeychainError, "The keyring is locked"):
            config.save()                       # a save made by itself asks nothing
        self.assertEqual(self.ring.prompts, [])

    def test_an_action_that_needs_a_key_asks_once_and_the_keys_are_read_once_answered(self):
        import time
        config = Config(self.path, keychain=SystemKeychain())
        with self.keychain.users_own():         # as _require_api_key, and Settings' Save
            self.assertFalse(config.secrets_again())
            self.assertIn("asks for its password", config.keychain_error)
            started = time.monotonic()
            with self.assertRaises(self.keychain.Unlocking):
                config.keychain.get("api_key")
            self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(self.ring.prompts, [("get", "api_key")], "never a second")
        self.ring.go.set()                      # the password given
        deadline = time.monotonic() + 5
        while not self.answering and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.answering, [True], "told that it answers")
        self.assertTrue(config.secrets_again())     # as _keyring_answered, by itself
        self.assertEqual(config.api_key, "sk-kept")
        self.assertIsNone(config.keychain_error)

    def test_the_first_action_that_needs_a_key_asks_and_opens_no_settings(self):
        """With the keys held back by a locked keyring, an action's check for a key read
        them again as the user's own (its prompt, once), and said the keyring asks for
        its password: Settings, opened as for a key never entered, would show none."""
        from unittest import mock

        from assistant import app as app_module
        config = Config(self.path, keychain=SystemKeychain())
        app = app_module.Assistant.__new__(app_module.Assistant)
        app.config = config
        app.notify = mock.Mock()
        app.show_settings = mock.Mock()
        with mock.patch.object(app_module.providers, "unready",
                               lambda c: None if c.api_key else "Set an API key."):
            self.assertFalse(app._require_api_key())
            self.assertEqual(self.ring.prompts, [("get", "api_key")])
            app.notify.assert_called_once()
            self.assertIn("asks for its password", app.notify.call_args[0][0])
            app.show_settings.assert_not_called()
            self.assertFalse(app._require_api_key())       # while it is up: no second
            self.assertEqual(len(self.ring.prompts), 1)
            self._settle(5)                                 # its password given
            config.secrets_again()                          # as _keyring_answered
            self.assertTrue(app._require_api_key())

    def test_the_start_says_it_is_locked_and_not_that_no_key_is_set(self):
        """The start's notice said the keyring is locked, then, as for a first run, "No
        API key is set for NanoGPT. Add it in Settings": the keys may be there."""
        from unittest import mock

        from assistant import app as app_module
        config = Config(self.path, keychain=SystemKeychain())
        app = app_module.Assistant.__new__(app_module.Assistant)
        app.config = config
        told = []
        with mock.patch.object(app_module.GLib, "idle_add", lambda fn, *a: told.append((fn, a))), \
                mock.patch.object(app_module.proxy, "refusal", lambda: None):
            app._tell_start()
        self.assertEqual(len(told), 1)
        fn, args = told[0]
        self.assertEqual(fn.__name__, "_startup_notice")
        self.assertIn("The keyring is locked", args[0])
        self.assertIn("asks for its password when you first use the assistant", args[0])
        self.assertEqual(self.ring.prompts, [])

    def test_whether_it_is_locked_is_asked_without_unlocking_it(self):
        import secretstorage
        from keyring.backends import SecretService
        from secretstorage.exceptions import ItemNotFoundException

        asked = []

        class Bus:
            def close(self):
                asked.append("closed")

        class Collection:
            locked = True

            def __init__(self, bus, path):
                asked.append(path)
                if path == "/gone":
                    raise ItemNotFoundException("No such object")

            def is_locked(self):
                return Collection.locked

            def unlock(self):
                raise AssertionError("never asked to unlock")

        before = (secretstorage.dbus_init, secretstorage.Collection)
        secretstorage.dbus_init, secretstorage.Collection = Bus, Collection
        self.addCleanup(setattr, secretstorage, "dbus_init", before[0])
        self.addCleanup(setattr, secretstorage, "Collection", before[1])
        backend = SecretService.Keyring()
        check = type(self)._real_state          # the module's own, not setUp's stand-in
        self.assertEqual(check(backend), self.keychain.LOCKED)
        self.assertEqual(asked, [self.keychain.DEFAULT_COLLECTION, "closed"])
        Collection.locked = False
        self.assertEqual(check(backend), self.keychain.OPEN)
        backend.preferred_collection = "/gone"
        self.assertEqual(check(backend), self.keychain.NONE)
        asked.clear()
        self.assertEqual(check(self.ring.backend), self.keychain.UNKNOWN)
        self.assertEqual(asked, [])


from assistant import keychain as _keychain

ALockedKeyring._real_state = staticmethod(getattr(_keychain, "_state", lambda backend: None))

if __name__ == "__main__":
    unittest.main()


class HandEditedValues(unittest.TestCase):
    """MANUAL invites editing config.json by hand; a value of the wrong type is made the
    right one where that is plain, and otherwise the default stands in, with a word."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.json")

    def load(self, values):
        with open(self.path, "w") as f:
            json.dump(values, f)
        return Config(self.path)

    def test_a_number_in_quotes_is_a_number(self):
        config = self.load({"capture_max_long_edge": "3600", "max_tokens": 8192.0})
        self.assertEqual(config.capture_max_long_edge, 3600)
        self.assertEqual(config.max_tokens, 8192)
        self.assertEqual(config.load_warnings, [])

    def test_a_yes_or_no_in_words_is_one(self):
        config = self.load({"use_premium": "true", "web_search_enabled": "off",
                            "upscale_small_captures": 0})
        self.assertIs(config.use_premium, True)
        self.assertIs(config.web_search_enabled, False)
        self.assertIs(config.upscale_small_captures, False)

    def test_what_cannot_be_read_as_its_kind_is_the_default_and_said(self):
        config = self.load({"capture_max_long_edge": "big", "hotkeys": "Ctrl+1",
                            "use_premium": 7, "default_language": "German"})
        self.assertEqual(config.capture_max_long_edge, 3000)
        # Left out, hotkeys is undecided, as in a file from before shortcuts could be
        # chosen: hotkeys.migrate decides from what worked.
        self.assertIsNone(config.hotkeys)
        self.assertIs(config.use_premium, False)
        self.assertEqual(config.default_language, "German")
        self.assertEqual(len(config.load_warnings), 3)
        self.assertTrue(any("capture_max_long_edge" in w and "whole number" in w
                            for w in config.load_warnings))

    def test_a_capture_with_the_hand_edited_cap_works(self):
        from PIL import Image
        from assistant import imaging
        config = self.load({"capture_max_long_edge": "3600"})
        _image, info = imaging.prepare_for_vision(Image.new("RGB", (4000, 100)), config)
        self.assertEqual(info["sent_size"][0], 3600)


class RetiredDefaults(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.json")

    def load(self, values):
        with open(self.path, "w") as f:
            json.dump(values, f)
        return Config(self.path)

    def test_no_default_is_a_retired_one(self):
        for (setting, _provider), retired in RETIRED_DEFAULTS.items():
            with self.subTest(setting):
                self.assertNotIn(DEFAULTS[setting], retired)

    def test_a_file_on_the_text_model_that_is_gone_moves_to_todays_default(self):
        """NanoGPT answers every request for it with HTTP 410 (Dec 2026)."""
        gone = "deepseek-ai/DeepSeek-V3.1-Terminus"
        config = self.load({"text_model": gone, "text_provider": "nanogpt"})
        self.assertEqual(config.text_model, DEFAULTS["text_model"])
        with open(self.path) as f:
            self.assertEqual(json.load(f)["text_model"], DEFAULTS["text_model"])
        elsewhere = self.load({"text_model": gone, "text_provider": "openrouter"})
        self.assertEqual(elsewhere.text_model, gone)

    def test_a_default_that_still_answers_is_left_as_it_is(self):
        """What a file holds may have been chosen: only a model that is gone is moved off."""
        held = {"premium_text_model": "anthropic/claude-sonnet-5.5",
                "vision_model": "Qwen/Qwen3-VL-235B-A22B-Instruct",
                "private_text_model": "private/deepseek-v4-1-flash",
                "private_premium_model": "private/glm-5-3"}
        config = self.load({**held, "text_provider": "nanogpt"})
        self.assertEqual({key: getattr(config, key) for key in held}, held)

    def test_a_file_holding_the_old_default_moves_to_the_new_one(self):
        config = self.load({"premium_text_model": "gpt-5-chat-latest",
                            "premium_text_provider": "nanogpt", "text_provider": "nanogpt"})
        self.assertEqual(config.premium_text_model, DEFAULTS["premium_text_model"])
        with open(self.path) as f:
            self.assertEqual(json.load(f)["premium_text_model"], DEFAULTS["premium_text_model"])

    def test_a_model_of_that_name_elsewhere_is_left_alone(self):
        config = self.load({"premium_text_model": "gpt-5-chat-latest",
                            "premium_text_provider": "custom", "text_provider": "nanogpt"})
        self.assertEqual(config.premium_text_model, "gpt-5-chat-latest")

    def test_the_private_vision_model_that_is_now_refused_moves_to_todays_default(self):
        """And a TEE/ model that was a default, and still attests, is left as chosen."""
        config = self.load({"private_vision_model": "TEE/qwen3.6-27b",
                            "private_text_model": "TEE/glm-5.3-flash",
                            "text_provider": "nanogpt"})
        self.assertEqual(config.private_vision_model, DEFAULTS["private_vision_model"])
        self.assertEqual(config.private_text_model, "TEE/glm-5.3-flash")
        with open(self.path) as f:
            self.assertEqual(json.load(f)["private_vision_model"],
                             DEFAULTS["private_vision_model"])

    def test_a_private_vision_model_of_ones_own_is_left_alone(self):
        config = self.load({"private_vision_model": "TEE/kimi-k3", "text_provider": "nanogpt"})
        self.assertEqual(config.private_vision_model, "TEE/kimi-k3")
