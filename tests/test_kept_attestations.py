"""What an enclave proved, kept for the app's other private conversations, and asked for
ahead of the message (privacy.KeptAttestations, PrivacySession.attest_ahead).

A conversation began with nothing attested and took what it learned with its window: a
question in a new one a minute later waited for all of it again. Nothing here may make an
attestation last longer, or be held to less, than it was in one conversation.
"""

import dataclasses
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (the suite's own cache, before the app is imported)

from assistant import chutes, privacy, sealed  # noqa: E402
from assistant.config import Config  # noqa: E402
from assistant.privacy import (KeptAttestations, PrivacyError,  # noqa: E402
                               PrivacySession, TeeClient)
from test_privacy import (API_URL, KEY, TEXT, VISION, FakeNanoGpt,  # noqa: E402
                          FakeResponse, address_of)

SEALED = "private/glm-5-3"
STEPS = 10          # seconds any one thing here is waited for, at most


def full(server):
    """`server`'s attestations as one with nothing lacking, which Strict takes."""
    made = server.tee_client

    def tee_client(url, key, model):
        client = made(url, key, model)
        attest = client.attest
        client.attest = lambda: dataclasses.replace(attest(), level="full", shortfalls=[])
        return client
    return tee_client


class Sessions(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.kept = KeptAttestations()
        ahead = mock.patch.object(PrivacySession, "attest_ahead", support.attest_ahead)
        ahead.start()
        self.addCleanup(ahead.stop)

    def session(self, server=None, kept="shared", factory=None, key="k", url=API_URL, **more):
        session = PrivacySession(
            url, key, TEXT, VISION, clock=lambda: self.now,
            tee_factory=factory or server.tee_client,
            kept=self.kept if kept == "shared" else kept, **more)
        session.events = []
        session.listener = lambda event, model, detail: session.events.append(event)
        return session

    def wait(self, predicate, what):
        until = time.monotonic() + STEPS
        while not predicate():
            self.assertLess(time.monotonic(), until, what)
            time.sleep(0.005)


class ATeeModelsAttestation(Sessions):
    def asked(self, server):
        return len(server.plain_reports())

    def test_the_next_conversation_goes_by_it(self):
        server = FakeNanoGpt()
        first = self.session(server)
        proved = first.ensure(TEXT)
        self.now += 60
        second = self.session(server)
        self.assertIs(second.ensure(TEXT), proved)
        self.assertEqual(self.asked(server), 1)
        self.assertEqual(second.events, ["attesting", "attested"], "the window hears of it")
        # And its replies are checked against the keys that attestation bound.
        import hashlib
        came = "sha256:" + hashlib.sha256(server.stream()).hexdigest()
        self.assertEqual(second.check_reply(TEXT, "chatcmpl-1", body_hash=came,
                                            sent_at=time.time()).state,
                         privacy.VERIFIED)

    def test_a_reply_whose_price_was_taken_out_has_no_model_attested_again(self):
        """Live (Dec 26 2026), every reply of TEE/glm-5.3 is one: each read "failed", and
        the model was attested again before every message, in every window. One changed in
        any other way still has it attested again."""
        from assistant import tee_price
        from assistant.llm import LLMClient
        patient = mock.patch.object(tee_price, "SEARCH_SECONDS", 60)
        patient.start()                 # every price is tried, however slow the machine
        self.addCleanup(patient.stop)
        server = FakeNanoGpt(receipts=True, tied="e2ee")
        server.usage = {"prompt_tokens": 19, "completion_tokens": 38}
        priced = server.stream().replace(b":38}", b':38,"cost":0.0001938}')
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        client = LLMClient(Config(os.path.join(folder, "c.json")))
        client.session = server
        client.config.api_key, client.config.api_url = "k", API_URL
        server.says = "sanitized"
        for signed, state, asked in ((priced, privacy.VERIFIED, 1),
                                     (b"something else", privacy.FAILED, 1),
                                     (priced, privacy.VERIFIED, 2)):
            server.signed_bytes = signed
            session = self.session(server)
            client.stream(TEXT, [{"role": "user", "content": "hi"}], privacy=session)
            self.assertEqual(session.pop_receipt().state, state)
            self.assertEqual(self.asked(server), asked)

    def test_it_ages_from_when_it_was_made_whoever_used_it_since(self):
        server = FakeNanoGpt()
        self.session(server).ensure(TEXT)
        self.now += privacy.TEE_MAX_AGE_SECONDS - 1
        second = self.session(server)
        second.ensure(TEXT)
        self.assertEqual(self.asked(server), 1)
        self.now += 1
        second.ensure(TEXT)                     # a second after it took it up
        self.assertEqual(self.asked(server), 2)
        self.session(server).ensure(TEXT)
        self.assertEqual(self.asked(server), 2)

    def test_a_conversation_given_none_to_share_asks_for_itself(self):
        """As Settings' Check attestation and Test connection are."""
        server = FakeNanoGpt()
        self.session(server).ensure(TEXT)
        self.session(server, kept=None).ensure(TEXT)
        self.assertEqual(self.asked(server), 2)

    def test_another_key_address_or_model_is_another_attestation(self):
        server = FakeNanoGpt()
        self.session(server).ensure(TEXT)
        self.session(server, key="k2").ensure(TEXT)
        self.session(server, url="https://api.nano-gpt.com/api/v1/chat/completions"
                     ).ensure(TEXT)
        self.session(server).ensure(VISION)
        self.assertEqual(self.asked(server), 4)
        self.assertNotIn("k2", repr(list(self.kept._tee)), "the key itself is a name in it")

    def test_a_reply_that_fails_its_check_counts_against_it_everywhere(self):
        server = FakeNanoGpt()
        first, second = self.session(server), self.session(server)
        first.ensure(TEXT)
        second.ensure(TEXT)
        server.signer = KEY + 1
        self.assertEqual(first.check_reply(TEXT, "chatcmpl-1").state, privacy.FAILED)
        second.ensure(TEXT)
        self.assertEqual(self.asked(server), 2)
        first.ensure(TEXT)
        self.session(server).ensure(TEXT)
        self.assertEqual(self.asked(server), 2, "once is enough for all of them")

    def test_one_begun_before_the_doubt_does_not_answer_it(self):
        server = FakeNanoGpt()
        first = self.session(server)
        first.ensure(TEXT)
        slot = first._slot(TEXT)
        made = server.tee_client

        def doubted_meanwhile(*args):
            client = made(*args)
            attest = client.attest

            def attest_as_a_reply_fails():
                found = attest()
                self.kept.doubt(slot)
                return found
            client.attest = attest_as_a_reply_fails
            return client

        self.now += privacy.TEE_MAX_AGE_SECONDS
        second = self.session(factory=doubted_meanwhile)
        second.ensure(TEXT)
        self.session(server).ensure(TEXT)
        self.assertEqual(self.asked(server), 3)

    def test_a_reply_on_its_way_is_checked_by_the_keys_it_was_sent_under(self):
        """Attested again meanwhile, for another conversation, by a machine with another
        key: the one client the attestations shared would have said FAILED."""
        server = FakeNanoGpt()
        first = self.session(server)
        first.ensure(TEXT)
        under = first._tee[TEXT].client
        self.kept.doubt(first._slot(TEXT))
        self.session(server).ensure(TEXT)
        self.assertIs(first._tee[TEXT].client, under)
        self.assertEqual(under.signers, {address_of(KEY).lower()})
        self.assertIsNot(self.kept.tee(API_URL, "k", TEXT).newest.client, under)

    def test_strict_takes_only_one_it_would_not_refuse(self):
        server = FakeNanoGpt()                  # partial: its receipt keys are loose
        self.session(server).ensure(TEXT)
        strict = self.session(server, strict=True)
        with self.assertRaisesRegex(PrivacyError, "strict attestation is on"):
            strict.ensure(TEXT)
        self.assertEqual(self.asked(server), 2, "asked again before it was refused")
        self.assertNotIn(TEXT, strict.attestations)
        whole = full(server)
        with self.subTest("one that lacks nothing"):
            self.kept = KeptAttestations()
            self.session(factory=whole).ensure(TEXT)
            self.session(factory=whole, strict=True).ensure(TEXT)
            self.assertEqual(self.asked(server), 3)

    def test_one_that_could_not_be_checked_in_full_just_then_is_not_handed_on(self):
        for lacking in sorted(privacy.UNCHECKED_FOR_NOW):
            with self.subTest(lacking=lacking):
                self.kept = KeptAttestations()
                server = FakeNanoGpt()
                made = server.tee_client

                def tee_client(*args, made=made, lacking=lacking):
                    client = made(*args)
                    attest = client.attest
                    client.attest = lambda: dataclasses.replace(attest(),
                                                                shortfalls=[lacking])
                    return client

                first = self.session(factory=tee_client)
                first.ensure(TEXT)
                first.ensure(TEXT)
                self.assertEqual(self.asked(server), 1, "it serves its own conversation")
                self.session(server).ensure(TEXT)
                self.assertEqual(self.asked(server), 2)

    def test_two_conversations_at_once_ask_once(self):
        server = FakeNanoGpt()
        asked, go = threading.Event(), threading.Event()
        made = server.tee_client

        def slow(*args):
            asked.set()
            self.assertTrue(go.wait(STEPS))
            return made(*args)

        sessions = [self.session(factory=slow) for _ in range(2)]
        threads = [threading.Thread(target=s.ensure, args=(TEXT,)) for s in sessions]
        threads[0].start()
        self.assertTrue(asked.wait(STEPS))
        threads[1].start()
        self.wait(lambda: sessions[1].events == ["attesting"], "the second never asked")
        go.set()
        for thread in threads:
            thread.join(STEPS)
        self.assertIs(sessions[0].attestations[TEXT], sessions[1].attestations[TEXT])
        self.assertEqual(self.asked(server), 1)

    def test_one_stuck_in_another_conversation_is_waited_for_in_its_time(self):
        session = self.session(FakeNanoGpt())
        slot = session._slot(TEXT)
        slot.asking.acquire()
        self.addCleanup(slot.asking.release)
        with mock.patch.object(privacy, "WAIT_BEHIND_SECONDS", 0.05), \
                self.assertRaisesRegex(PrivacyError, "another conversation; nothing was "
                                                     "sent"):
            session.ensure(TEXT)

    def test_old_ones_do_not_stay_with_their_clients(self):
        server = FakeNanoGpt()
        self.session(server).ensure(TEXT)
        self.now += privacy.TEE_MAX_AGE_SECONDS
        self.session(server).ensure(VISION)
        self.assertIsNone(self.kept.tee(API_URL, "k", TEXT).newest)


class ASealedModelsProof(Sessions):
    def setUp(self):
        super().setUp()
        self.made = []
        self.lacking = {}

    def client(self, *_args):
        def verify(_relay, secret):
            good = sealed.Verified(
                hpke_public_key="ab" * 32, enclave="router-0.tinfoil.sh",
                hardware="AMD SEV-SNP", measurement="m", release_digest="d" * 64,
                release_tag="v1", latest_release="", latest_checked=True,
                checked_at=1_700_000_000.0 + len(self.made))
            self.made.append(secret)
            return dataclasses.replace(good, **self.lacking)

        client = sealed.PrivateModeClient(API_URL, "k", enclave=sealed.Enclave(
            sealed.relay_url(API_URL), verifier=verify, clock=lambda: self.now))
        client.private_ids = lambda: [SEALED]
        return client

    def private(self, **more):
        session = PrivacySession(API_URL, "k", SEALED, SEALED, clock=lambda: self.now,
                                 sealed_factory=self.client,
                                 kept=more.pop("kept", self.kept), **more)
        session.events = []
        session.listener = lambda event, model, detail: session.events.append(event)
        return session

    def test_it_is_shared_and_the_cache_secret_is_not(self):
        first, second = self.private(), self.private()
        first.ensure(SEALED)
        self.now += 60
        found = second.ensure(SEALED)
        self.assertEqual(len(self.made), 1)
        self.assertNotEqual(first.sealed_client(SEALED).enclave.cache_secret,
                            second.sealed_client(SEALED).enclave.cache_secret)
        self.assertEqual(found.checked_at, 1_700_000_000.0, "it says when it was made")
        # Taken up as the session's own: a request seals to it without more being asked.
        self.assertIs(second.sealed_client(SEALED)._attested, found.proof)

    def test_nothing_of_a_conversation_stays_in_what_is_kept(self):
        first = self.private()
        first.ensure(SEALED)
        secret = first.sealed_client(SEALED).enclave.cache_secret
        proof = self.kept.proof("nanogpt", sealed.relay_url(API_URL))
        self.assertEqual(set(vars(proof)), {"lock", "verified", "at"})
        self.assertNotIn(secret, repr(proof.verified))

    def test_it_ages_from_when_it_was_made(self):
        self.private().ensure(SEALED)
        self.now += sealed.MAX_AGE_SECONDS - 1
        second = self.private()
        second.ensure(SEALED)
        self.assertEqual(len(self.made), 1)
        self.now += 1
        second.ensure(SEALED)
        self.assertEqual(len(self.made), 2)

    def test_a_key_that_changed_for_one_has_changed_for_all(self):
        first, second = self.private(), self.private()
        proof = first.ensure(SEALED).proof
        second.ensure(SEALED)
        first.sealed_client(SEALED).enclave.invalidate(proof)
        self.assertFalse(second._attested_now(SEALED))
        second.ensure(SEALED)
        self.assertEqual(len(self.made), 2)

    def test_strict_has_one_it_would_refuse_made_again_first(self):
        self.lacking = {"latest_checked": False}
        self.private().ensure(SEALED)
        self.lacking = {}
        self.private(strict=True).ensure(SEALED)
        self.assertEqual(len(self.made), 2)
        self.lacking = {"latest_release": "v2"}
        self.now += sealed.MAX_AGE_SECONDS
        strict = self.private(strict=True)
        with self.assertRaisesRegex(PrivacyError, "an older release than v2"):
            strict.ensure(SEALED)
        self.assertEqual(len(self.made), 3, "one just made is not made twice")

    def test_forgetting_a_key_never_waits_for_good(self):
        client = self.client()
        client.enclave.proof.lock.acquire()     # another conversation's, attesting
        self.addCleanup(client.enclave.proof.lock.release)
        started = time.monotonic()
        with mock.patch.object(sealed, "WAIT_BEHIND_SECONDS", 0.05):
            client.enclave.invalidate()
        self.assertLess(time.monotonic() - started, 2)

    def test_the_other_services_share_by_address_and_key(self):
        services = {"tinfoil": ("https://inference.tinfoil.sh/v1", "tk",
                                "https://inference.tinfoil.sh:443"),
                    "chutes": ("https://llm.chutes.ai/v1", "ck",
                               "https://llm.chutes.ai:443")}
        with mock.patch("assistant.tinfoil_direct.available", return_value=(True, "")):
            sessions = [PrivacySession(API_URL, "k", "Tinfoil::x", "Chutes::y-TEE",
                                       services=services, kept=self.kept) for _ in range(2)]
            tinfoil = [s.sealed_client("Tinfoil::x") for s in sessions]
            instances = [s.sealed_client("Chutes::y-TEE") for s in sessions]
        self.assertIsNot(tinfoil[0], tinfoil[1])
        self.assertIs(tinfoil[0].enclave.proof, tinfoil[1].enclave.proof)
        self.assertNotEqual(tinfoil[0].enclave.cache_secret, tinfoil[1].enclave.cache_secret)
        self.assertIsNot(tinfoil[0].enclave.proof,
                         self.kept.proof("nanogpt", sealed.relay_url(API_URL)))
        self.assertIsInstance(instances[0].state, chutes.ChutesState)
        self.assertIs(instances[0].state, instances[1].state)
        self.assertIsNot(self.kept.chutes("https://llm.chutes.ai/v1", "other"),
                         instances[0].state)


class AheadOfTheMessage(Sessions):
    def test_send_finds_it_done_and_nothing_was_sent(self):
        server = FakeNanoGpt()
        session = self.session(server)
        session.attest_ahead([TEXT])
        self.wait(lambda: TEXT in session.attestations, "never attested")
        self.assertEqual(server.posts and server.chat_posts, [])
        self.wait(lambda: not session._attesting, "never ended")
        asked = len(server.reports)
        session.ensure(TEXT)
        self.assertEqual(len(server.reports), asked)

    def test_it_returns_at_once_and_send_waits_for_what_is_left(self):
        server = FakeNanoGpt()
        asked, go = threading.Event(), threading.Event()
        made = server.tee_client

        def slow(*args):
            asked.set()
            self.assertTrue(go.wait(STEPS))
            return made(*args)

        session = self.session(factory=slow)
        started = time.monotonic()
        session.attest_ahead([TEXT])
        self.assertLess(time.monotonic() - started, 1)
        self.assertTrue(asked.wait(STEPS))
        found = []
        send = threading.Thread(target=lambda: found.append(session.ensure(TEXT)))
        send.start()
        self.wait(lambda: session.events == ["attesting", "attesting"],
                  "Send did not say it was waiting")
        session.attest_ahead([TEXT])            # typing on: one is under way
        go.set()
        send.join(STEPS)
        self.assertEqual(found, [session.attestations[TEXT]])
        self.assertEqual(len(server.plain_reports()), 1)

    def test_only_what_needs_it_and_may_be_sent_to_is_asked(self):
        server = FakeNanoGpt()
        session = self.session(server, uses=("text",))
        with mock.patch.object(privacy.threading, "Thread") as thread:
            session.attest_ahead([VISION, "openai/gpt-latest", ""])
            thread.assert_not_called()          # not this conversation's, not private
            session.attest_ahead([TEXT, TEXT])
            thread.assert_called_once()
        session.ensure(TEXT)
        self.now += 60
        with mock.patch.object(privacy.threading, "Thread") as thread:
            session.attest_ahead([TEXT])
            thread.assert_not_called()          # attested
            self.now += privacy.TEE_MAX_AGE_SECONDS
            session.attest_ahead([TEXT])
            thread.assert_called_once()         # grown old

    def test_a_refusal_is_said_and_asked_again_a_little_later(self):
        server = FakeNanoGpt(nonce_bound=False)
        session = self.session(server)
        session.attest_ahead([TEXT])
        self.wait(lambda: "refused" in session.events and not session._attesting,
                  "never refused")
        self.now += privacy.AHEAD_AGAIN_SECONDS - 1
        session.attest_ahead([TEXT])            # still typing
        self.assertEqual(session.events, ["attesting", "refused"])
        with self.assertRaises(PrivacyError):
            session.ensure(TEXT)                # Send asks whenever it is pressed
        server.nonce_bound = True
        self.now += 1
        session.attest_ahead([TEXT])
        self.wait(lambda: session.events[-1] == "attested", "never asked again")

    def test_a_sealed_models_is_judged_by_its_proof(self):
        class Client:
            enclave = mock.Mock()
        session = self.session(FakeNanoGpt())
        session._sealed_by["nanogpt"] = Client()
        session.attestations[SEALED] = object()
        for fresh in (True, False):
            Client.enclave.fresh.return_value = fresh
            self.assertIs(session._attested_now(SEALED), fresh)


class BothReportsAtOnce(unittest.TestCase):
    """RedPill's gateway's report and the model's own were asked for one after the
    other."""

    def client(self, server):
        return TeeClient(API_URL, "k", TEXT, session=server, intel=server.intel_verify,
                         nvidia=server.nvidia_verify)

    def test_they_are_on_their_way_together(self):
        together = threading.Barrier(2)

        class Slow(FakeNanoGpt):
            def get(self, url, **kwargs):
                together.wait(STEPS)            # broken unless both are asked for
                return super().get(url, **kwargs)

        server = Slow(aci="bound", receipts=True)
        found = self.client(server).attest()
        self.assertEqual(found.attested, "gateway")
        self.assertEqual(len({r["params"]["nonce"] for r in server.reports}), 2)

    def test_a_model_that_cannot_be_attested_is_refused_without_waiting_for_it(self):
        go = threading.Event()
        self.addCleanup(go.set)

        class Stuck(FakeNanoGpt):
            def get(self, url, params=None, **kwargs):
                if params.get("report") == "aci":
                    go.wait(STEPS)
                    return FakeResponse(400, {})
                return FakeResponse(503, {"error": {
                    "message": "paused", "code": "tee_verification_unavailable"}})

        started = time.monotonic()
        with self.assertRaisesRegex(PrivacyError, "could not fetch"):
            self.client(Stuck()).attest()
        self.assertLess(time.monotonic() - started, STEPS / 2)

    def test_a_gateway_that_does_not_bind_our_nonce_still_refuses(self):
        with self.assertRaisesRegex(PrivacyError, "gateway did not bind"):
            self.client(FakeNanoGpt(aci="unbound")).attest()

    def test_one_that_never_answers_ends_with_the_attestations_time(self):
        go = threading.Event()
        self.addCleanup(go.set)

        class Stuck(FakeNanoGpt):
            def get(self, url, params=None, **kwargs):
                if params.get("report") == "aci":
                    go.wait(STEPS)
                return super().get(url, params=params, **kwargs)

        with mock.patch.object(privacy, "ATTEMPT_SECONDS", 0.3), \
                self.assertRaisesRegex(PrivacyError, "was given up"):
            self.client(Stuck()).attest()


class TheAppAsksAhead(unittest.TestCase):
    """Which windows and dialogs do, and when."""

    @classmethod
    def setUpClass(cls):
        from assistant import gtkcompat  # noqa: F401
        from gi.repository import Gtk
        if not Gtk.init_check(sys.argv)[0]:
            raise unittest.SkipTest("no display")

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.config = Config(os.path.join(folder, "c.json"))
        self.config.api_key, self.config.api_url = "k", API_URL
        self.config.privacy_mode = True
        self.config.private_text_model = self.config.private_premium_model = TEXT
        self.config.private_vision_model = VISION
        self.asked = []
        patched = mock.patch.object(PrivacySession, "attest_ahead",
                                    lambda _s, models: self.asked.append(list(models)))
        patched.start()
        self.addCleanup(patched.stop)

    def window(self, private=True, **more):
        from assistant.ui.chat import ChatWindow
        app = mock.Mock(config=self.config)
        session = PrivacySession.start(self.config, uses=("text",)) if private else None
        window = ChatWindow(app, "t", [], privacy=session, **more)
        self.addCleanup(lambda: window._destroyed or window.destroy())
        return window

    def test_a_private_window_as_it_opens_and_as_a_message_is_typed(self):
        window = self.window()
        self.assertEqual(self.asked, [[TEXT]])
        window.entry.get_buffer().set_text("h")
        self.assertEqual(self.asked, [[TEXT]] * 2)
        window.entry.get_buffer().set_text("")
        self.assertEqual(len(self.asked), 2)
        window._cancel = threading.Event()      # a request under way does its own
        window.entry.get_buffer().set_text("next")
        self.assertEqual(len(self.asked), 2)
        window._cancel = None

    def test_a_window_that_is_not_private_never(self):
        self.window(private=False).entry.get_buffer().set_text("h")
        self.assertEqual(self.asked, [])

    def test_a_dictionary_window_only_once_a_message_is_typed(self):
        window = self.window(lookup=lambda word, status=None: [])
        self.assertEqual(self.asked, [], "a look-up on this computer contacted someone")
        window.entry.get_buffer().set_text("why")
        self.assertEqual(self.asked, [[TEXT]])

    def test_nor_does_the_encyclopedias_reader_as_it_opens(self):
        from assistant.ui.encyclopedia_windows import (AskEncyclopediaWindow,
                                                       SearchEncyclopediaWindow)
        from assistant.ui.notes_windows import AskNotesWindow
        self.assertFalse(SearchEncyclopediaWindow.ASKS_AT_ONCE)
        self.assertTrue(AskEncyclopediaWindow.ASKS_AT_ONCE)
        self.assertTrue(AskNotesWindow.ASKS_AT_ONCE)

    def test_a_refusal_ahead_of_a_message_says_so_and_offers_nothing_yet(self):
        window = self.window()
        window._on_privacy_event("refused", TEXT, "it could not be attested")
        self.assertIn("asked again when you send", window.status.get_text())
        window._on_privacy_event("retired", TEXT,
                                 privacy.ModelRetired(TEXT, ["private/other"]))
        self.assertIsNone(window._retired_pending)
        self.assertIn(TEXT, window._retired)

    def test_a_send_dialog_has_the_models_its_plan_names_attested(self):
        from assistant.app import Assistant
        app = Assistant.__new__(Assistant)
        app.config, app._reviews = self.config, []
        app.attested = KeptAttestations()
        session = app._start_privacy(("vision", "text"))
        self.assertIs(session._shared, app.attested)
        dialog, route = mock.Mock(), {"privacy": session}
        app._watch_review(dialog, route, lambda: ("vision", "text"),
                          lambda _s: lambda search: [(VISION, "reads")] + (
                              [("never/this", "x")] if search else [(TEXT, "answers")]))
        self.assertEqual(self.asked, [[VISION, TEXT]])
        # And one not private asks nobody.
        self.config.privacy_mode = False
        app._watch_review(dialog, {"privacy": None}, lambda: ("text",),
                          lambda _s: [("openai/gpt-latest", "answers")])
        self.assertEqual(len(self.asked), 1)

    def test_every_private_conversation_of_the_apps_shares_one_store(self):
        """And Settings' checks none: they are made to ask the enclave."""
        import inspect

        from assistant import app, llm
        from assistant.ui import dialogs
        source = inspect.getsource(app)
        self.assertEqual(source.count("PrivacySession.start("),
                         source.count('kept=getattr(self, "attested", None)'))
        for module in (llm, dialogs):
            self.assertNotIn("kept=", inspect.getsource(module))


if __name__ == "__main__":
    unittest.main()
