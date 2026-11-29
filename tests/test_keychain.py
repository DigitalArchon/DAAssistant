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

from assistant.config import Config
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

    def test_the_premium_default_is_sonnet(self):
        self.assertEqual(Config(self.path).premium_text_model, "anthropic/claude-sonnet-5.5")

    def test_a_file_holding_the_old_default_moves_to_the_new_one(self):
        config = self.load({"premium_text_model": "gpt-5-chat-latest",
                            "premium_text_provider": "nanogpt", "text_provider": "nanogpt"})
        self.assertEqual(config.premium_text_model, "anthropic/claude-sonnet-5.5")
        with open(self.path) as f:
            self.assertEqual(json.load(f)["premium_text_model"], "anthropic/claude-sonnet-5.5")

    def test_a_model_of_that_name_elsewhere_is_left_alone(self):
        config = self.load({"premium_text_model": "gpt-5-chat-latest",
                            "premium_text_provider": "custom", "text_provider": "nanogpt"})
        self.assertEqual(config.premium_text_model, "gpt-5-chat-latest")

    def test_the_private_vision_model_that_is_now_refused_moves_to_todays_default(self):
        """And a TEE/ model that was a default, and still attests, is left as chosen."""
        config = self.load({"private_vision_model": "TEE/qwen3.6-27b",
                            "private_text_model": "TEE/glm-5.3-flash",
                            "text_provider": "nanogpt"})
        self.assertEqual(config.private_vision_model, "private/deepseek-v4-1-flash")
        self.assertEqual(config.private_text_model, "TEE/glm-5.3-flash")
        with open(self.path) as f:
            self.assertEqual(json.load(f)["private_vision_model"],
                             "private/deepseek-v4-1-flash")

    def test_a_private_vision_model_of_ones_own_is_left_alone(self):
        config = self.load({"private_vision_model": "TEE/kimi-k3", "text_provider": "nanogpt"})
        self.assertEqual(config.private_vision_model, "TEE/kimi-k3")
