"""Privacy Mode: attestation, reply signatures, the sealed client, and the rule that a
private conversation never leaves its attested models.

The TEE checks run against a fake nano-gpt that attests, signs and streams like the
real one (the report data layout, NRAS's JWT list and EIP-191 signatures as measured
live, Sept 2026). Intel's and NVIDIA's verification is checked against a real
attestation captured with its collateral (tests/data/tee_attestation.json), at the
moment it was captured, and against forgeries of it; the certificate rules Intel's own
chain keeps, against synthetic chains under a root of their own. The end-to-end
encrypted client runs only where Tinfoil's SDK is installed
(tools/install-private-mode.sh), against a mocked transport.

Run:  python3 -m unittest tests.test_privacy -v
"""

import base64
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (the suite's own cache, before the app is imported)

from assistant import gtkcompat  # noqa: F401  (pins GI versions)
from assistant import dcap, models, netguard, nras, privacy, sealed
from assistant.config import Config
from assistant.ethsig import (address_of, keccak256, personal_hash, recover,
                              recover_personal, sign)
from assistant.llm import LLMClient, LLMError
from assistant.privacy import ModelRetired, PrivacyError, PrivacySession, TeeClient
from assistant.ui.markdown_html import turn_html

KEY = 0xB25C7DB31FEED9122727BF0939DC769A96564B2DE4C4726D035B36ECF1E5B364
ADDRESS = "0x5ce9454909639D2D17A3F753ce7d93fa0b9aB12E"
API_URL = "https://nano-gpt.com/api/v1/chat/completions"
TEXT = "TEE/glm-5.3-flash"
VISION = "TEE/qwen3.8-27b"


def jwt(claims):
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    return f"{part({'alg': 'ES384'})}.{part(claims)}.c2ln"


def fake_quote(report_data):
    """A version 4 TDX quote with every field in place and nothing signed: enough for
    parse_quote, and for tests that stand in for Intel's verification."""
    header = (struct.pack("<HHI", 4, dcap.ECDSA_P256, dcap.TDX_TEE_TYPE) + bytes(4)
              + dcap.INTEL_QE_VENDOR_ID + bytes(20))
    body = bytes(520) + report_data
    inner = struct.pack("<HI", dcap.PCK_CHAIN, 0)
    cert = bytes(dcap.QE_REPORT_LEN) + bytes(64) + struct.pack("<H", 0) + inner
    signature_data = bytes(128) + struct.pack("<HI", dcap.QE_REPORT_DATA, len(cert)) + cert
    return (header + body + struct.pack("<I", len(signature_data)) + signature_data).hex()


class FakeResponse:
    def __init__(self, status=200, body=None, lines=(), content=None, headers=None):
        from requests.structures import CaseInsensitiveDict
        self.status_code = status
        self._body = body
        self._lines = list(lines)
        self.text = json.dumps(body) if body is not None else ""
        if content is None:
            content = stream_bytes(self._lines) if self._lines else self.text.encode()
        self.content = content
        self.headers = CaseInsensitiveDict(headers or {})
        self.closed = False

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body

    def iter_lines(self):
        yield from self._lines

    def iter_content(self, chunk_size=1, decode_unicode=False):
        """The bytes, seven at a time: a line falls across pieces, as on the wire."""
        for at in range(0, len(self.content), 7):
            yield self.content[at:at + 7]

    def close(self):
        self.closed = True


def sse_lines(reply, response_id="chatcmpl-42"):
    """A streamed reply as requests' iter_lines yields it: a chunk per word, then DONE."""
    words = reply.split(" ")
    pieces = [words[0]] + [" " + word for word in words[1:]]
    return [b"data: " + json.dumps({"id": response_id,
                                    "choices": [{"delta": {"content": piece}}]}).encode()
            for piece in pieces] + [b"data: [DONE]"]


def stream_bytes(lines):
    """The bytes a stream of `lines` carried: each an event, and a blank line after."""
    return b"".join(line + b"\n\n" for line in lines)


def stream_hash(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def e2ee_public_key(private_key):
    """`private_key`'s uncompressed secp256k1 public key, as RedPill's keyset lists the
    e2ee key whose address is the attested signing address."""
    from assistant import ethsig
    point = ethsig._mul(private_key, ethsig._G)
    return "04" + point[0].to_bytes(32, "big").hex() + point[1].to_bytes(32, "big").hex()


UP_TO_DATE = dcap.Result(status="UpToDate", platform="UpToDate", qe="UpToDate",
                         notes=["Intel's certificate chain verifies"])


def canonical(value):
    """JSON as RedPill signs and digests its keysets and receipts (RFC 8785, which for
    these is sorted keys and no spaces)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


# When the gateway says it served a reply (its receipt's `served_at`), when a test's
# request went, and the time the check is made, by the client's clock (TeeClient's
# `wall`): for a receipt dated as RedPill's session records are (TINFOIL, below). A
# FakeNanoGpt given no `served_at` dates its receipts by the clock, as they are looked up.
SERVED = 1_800_000_000
SENT = SERVED - 2.0
CHECKED = SERVED + 3.0


class FakeNanoGpt:
    """A requests.Session standing in for nano-gpt: TEE attestation and the records of
    replies, NRAS, and the chat endpoint. Records every request so a test can say none
    was made.

    Intel's and NVIDIA's verification are stood in for by `intel` (a dcap.Result to
    return, or an exception to raise) and `nvidia` (a GPU count, or an exception); the
    real ones are tested against real evidence in RealEvidence below.

    As nano-gpt is live (Nov 2026): the quote binds the signing address and our nonce,
    and the record of a reply, signed by `signer`, hashes the exact bytes its stream
    carried - or `signed_bytes`. `tied` adds RedPill's keyset to the attestation:
    listing the signing key as its e2ee key ("e2ee", as nano-gpt relays it), bound by
    the quote itself in RedPill's statement ("statement"), or neither ("none"). With it,
    `receipts` puts the gateway's receipt in each record: its upstream `upstream`,
    signed by the keyset's key or `receipt_key`, under the keyset's digest or `digest`,
    served at `served_at` (by default the time it is looked up; given, its TeeClients'
    clock reads CHECKED). `receipt_id` and `route` are the headers a reply names them in,
    and the first `not_ready` lookups of a record find none yet. The stream carries
    `tail` after its [DONE], or, `cut`, ends before it.

    `aci` is what `report=aci` answers (Nov 10 2026, gateway_report): RedPill's
    gateway's own report binding the keyset `tied` makes ("e2ee" when not given) to our
    nonce ("bound") or to another ("unbound"), a 400 as for a model only Chutes or
    Tinfoil serves ("400"), nano-gpt's rate limit ("429"), or, None, the plain report, as
    before nano-gpt offered the gateway's. Every attestation asked for is in `reports`: its params, headers and
    timeout.

    `record`: RedPill's record of the gateway's session, which each receipt names by its
    sha256 and api.redpill.ai serves - as `record_body`, or with `record_status` or a
    `record_length` header, when given (Nov 11 2026). Every request for one is in
    `records_asked`."""

    def __init__(self, nonce_bound=True, gpu=True, evidence=True, signer=KEY,
                 attestation_status=200, signature_status=200, reply="Hello there",
                 intel=UP_TO_DATE, nvidia=8, nras_status=200, attestation_extra=None,
                 signed_bytes=None, tied=None, receipts=False, upstream="verified",
                 receipt_key=None, digest=None, not_after=4_000_000_000, receipt_id=None,
                 route=None, not_ready=0, tail=b"", cut=False, aci=None, record=None,
                 record_body=None, record_status=200, record_length=None, served_at=None):
        if aci is not None and tied is None:
            tied = "e2ee"
        self.aci = aci
        self.reports = []
        self.nonce_bound = nonce_bound
        # More of the attestation's body: what RedPill's gateway adds, say.
        self.attestation_extra = attestation_extra or {}
        self.gpu = gpu
        self.evidence = evidence
        self.signer = signer
        self.attestation_status = attestation_status
        self.signature_status = signature_status
        self.reply = reply
        self.intel = intel
        self.nvidia = nvidia if gpu else nras.NrasError("NVIDIA rejected the GPU evidence")
        self.nras_status = nras_status
        self.signed_bytes = signed_bytes
        self.tied, self.receipts, self.upstream = tied, receipts, upstream
        self.receipt_key, self.digest, self.not_after = receipt_key, digest, not_after
        self.receipt_id, self.route, self.not_ready = receipt_id, route, not_ready
        self.served_at = served_at
        self.tail, self.cut = tail, cut
        self.record, self.record_body = record, record_body
        self.record_status, self.record_length = record_status, record_length
        self.records_asked = []
        self._keyset, self._making_keyset = None, threading.Lock()
        self.says = None                # how it says it passed the reply on, if at all
        self.usage = None               # what a last event says the reply took, if it does
        self.gets = []
        self.posts = []
        self.lookups = []           # the headers of each lookup of a reply's record

    def lines(self):
        lines = sse_lines(self.reply)
        if self.usage:
            lines.insert(-1, b"data: " + json.dumps({"id": "chatcmpl-42", "choices": [],
                                                     "usage": self.usage},
                                                    separators=(",", ":")).encode())
        return lines[:-1] if self.cut else lines

    def stream(self):
        """The bytes the chat endpoint's stream carries."""
        return stream_bytes(self.lines()) + self.tail

    @property
    def keyset(self):
        """RedPill's workload keyset, as `tied` has it - made once, its Ed25519 key with
        it - or None."""
        if self.tied is None:
            return None
        with self._making_keyset:       # both reports are asked for at once
            if self._keyset is None:
                self._keyset = self._make_keyset()
            return self._keyset

    def _make_keyset(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        self.gateway = Ed25519PrivateKey.generate()
        public = self.gateway.public_key().public_bytes_raw().hex()
        return {
            "subject": None, "not_after": self.not_after,
            "receipt_signing_keys": [{"key_id": "dstack-kms-receipt-ed25519-v1",
                                      "algo": "ed25519", "public_key": public}],
            "e2ee_public_keys": [{"key_id": "dstack-kms-e2ee-v1",
                                  "algo": "secp256k1-aes-256-gcm-hkdf-sha256",
                                  "public_key": e2ee_public_key(
                                      KEY if self.tied != "none" else 7)}],
            "tls_public_keys": []}

    def report(self, nonce):
        """The quote's report data: the signing address, zero padding and `nonce`, or
        RedPill's statement of the keyset and `nonce`, as its verifier computes it."""
        if self.tied == "statement":
            digest = "sha256:" + hashlib.sha256(canonical(self.keyset)).hexdigest()
            statement = (f'{{"keyset_digest":"{digest}","nonce":"{nonce}",'
                         f'"purpose":"aci.report_data.v1"}}')
            return hashlib.sha256(statement.encode()).digest() + bytes(32)
        return bytes.fromhex(address_of(KEY).lower()[2:]) + bytes(12) + bytes.fromhex(nonce)

    def gateway_report(self, nonce):
        """What `report=aci` answers, as `aci` has it (nano-gpt, Nov 10 2026)."""
        if self.aci == "400":
            return FakeResponse(400, {"error": "report=aci is only available for models "
                                               "served through RedPill"})
        if self.aci == "429":
            return FakeResponse(429, {"error": "Rate limit exceeded"})
        keyset = self.keyset
        digest = "sha256:" + hashlib.sha256(canonical(keyset)).hexdigest()
        bound_to = nonce if self.aci == "bound" else "ab" * 32
        statement = (f'{{"keyset_digest":"{digest}","nonce":"{bound_to}",'
                     f'"purpose":"aci.report_data.v1"}}')
        report = hashlib.sha256(statement.encode()).digest() + bytes(32)
        return FakeResponse(200, {
            "api_version": "aci/1", "workload_keyset_digest": digest,
            "attestation": {"tee_type": "tdx", "workload_keyset": keyset,
                            "report_data": report[:32].hex(),
                            "evidence": {"quote": fake_quote(report)}}})

    def asked(self, url, params, headers, timeout):
        """Note an attestation asked for."""
        self.gets.append(url)
        self.reports.append({"params": dict(params or {}), "headers": dict(headers or {}),
                             "timeout": timeout})

    def plain_reports(self):
        """The model's own attestations asked for, not the gateway's."""
        return [r for r in self.reports if r["params"].get("report") != "aci"]

    def receipt(self, request_hash, response_hash):
        """RedPill's receipt for one exchange, as nano-gpt's lookup carries it."""
        keyset = self.keyset
        receipt = {
            "api_version": "aci/1", "receipt_id": "rcpt-1",
            "key_id": "dstack-kms-receipt-ed25519-v1",
            "served_at": (int(time.time()) if self.served_at is None
                          else self.served_at),
            "workload_keyset_digest": (self.digest or "sha256:"
                                       + hashlib.sha256(canonical(keyset)).hexdigest()),
            "event_log": [
                {"type": "request.received", "body_hash": f"sha256:{request_hash}"},
                {"type": "upstream.verified", "result": self.upstream, "required": True,
                 "session_id": self.session_id, "model_id": "m"},
                {"type": "response.returned", "body_hash": f"sha256:{response_hash}"}]}
        receipt["signature"] = (self.receipt_key or self.gateway).sign(
            canonical(receipt)).hex()
        return receipt

    @property
    def session_id(self):
        """The session a receipt names: the sha256 of RedPill's record of it, as JCS."""
        return hashlib.sha256(canonical(self.record)).hexdigest() if self.record else "s"

    def intel_verify(self, raw, session):
        if isinstance(self.intel, BaseException):
            raise self.intel
        return self.intel

    def nvidia_verify(self, answer, nonce, session):
        if isinstance(self.nvidia, BaseException):
            raise self.nvidia
        return self.nvidia

    def tee_client(self, url, key, model):
        wall = time.time if self.served_at is None else (lambda: CHECKED)
        return TeeClient(url, key, model, session=self, intel=self.intel_verify,
                         nvidia=self.nvidia_verify, wall=wall)

    def get(self, url, params=None, headers=None, timeout=None, stream=False,
            allow_redirects=True):
        if url.startswith(privacy.SESSION_RECORDS):
            self.records_asked.append({"url": url, "headers": dict(headers or {}),
                                       "stream": stream, "timeout": timeout})
            body = (self.record_body if self.record_body is not None
                    else json.dumps(self.record).encode())
            length = {"content-length": self.record_length} if self.record_length else {}
            return FakeResponse(self.record_status, None, content=body, headers=length)
        if "/tee/attestation" in url:
            self.asked(url, params, headers, timeout)
            if params.get("report") == "aci" and self.aci is not None:
                return self.gateway_report(params["nonce"])
            if self.attestation_status != 200:
                return FakeResponse(self.attestation_status, {"error": "no"})
            nonce = params["nonce"]
            report = self.report(nonce if self.nonce_bound else "00" * 32)
            attestation = {"report_data": report.hex()}
            if self.keyset is not None:
                attestation["workload_keyset"] = self.keyset
            return FakeResponse(200, {
                "signing_address": address_of(KEY).lower(),
                "attestation": attestation,
                "intel_quote": fake_quote(report),
                "nvidia_payload": json.dumps(
                    {"nonce": nonce,
                     "evidence_list": [{"evidence": "e"}] if self.evidence else []}),
                **self.attestation_extra,
            })
        self.gets.append(url)
        if "/tee/signature/" in url:
            self.lookups.append(dict(headers or {}))
            if self.not_ready:
                self.not_ready -= 1
                return FakeResponse(404, {"error": "not yet"})
            if self.signature_status != 200:
                return FakeResponse(self.signature_status, {"error": "none kept"})
            request_hash = hashlib.sha256(b"the request as nano-gpt passed it on").hexdigest()
            response_hash = hashlib.sha256(self.stream() if self.signed_bytes is None
                                           else self.signed_bytes).hexdigest()
            text = f"{request_hash}:{response_hash}"
            record = {"text": text,
                      "signature": sign(personal_hash(text.encode()), self.signer,
                                        12345).hex()}
            if self.receipts:
                record["receipt"] = self.receipt(request_hash, response_hash)
            return FakeResponse(200, record)
        return FakeResponse(404, {})

    def post(self, url, json=None, headers=None, data=None, stream=False, timeout=None):
        self.posts.append({"url": url, "data": data, "json": json, "headers": headers})
        if url.startswith(privacy.NRAS_URL):
            # As NVIDIA's tokens are: issued by its service, for the nonce it was sent,
            # and current.
            now = int(time.time())
            return FakeResponse(self.nras_status,
                                [["JWT", jwt({"x-nvidia-overall-att-result": self.gpu,
                                              "iss": nras.ISSUER,
                                              "eat_nonce": (json or {}).get("nonce"),
                                              "nbf": now - 60, "exp": now + 3600})],
                                 {}])
        if url == API_URL:
            named = {"X-Receipt-Id": self.receipt_id, "X-TEE-Verification-Route": self.route,
                     "X-NanoGPT-TEE-Response": self.says}
            return FakeResponse(200, None, self.lines(), content=self.stream(),
                                headers={key: value for key, value in named.items() if value})
        return FakeResponse(404, {})

    @property
    def chat_posts(self):
        return [p for p in self.posts if p["url"] == API_URL]


def session_for(server, text=TEXT, vision=VISION):
    return PrivacySession(API_URL, "k", text, vision, tee_factory=server.tee_client)


class TempConfig(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.config = Config(os.path.join(self.dir, "c.json"))
        self.config.api_key = "k"
        self.config.api_url = API_URL
        # The TEE/ models FakeNanoGpt attests, which were the defaults until the
        # private/ ones (Nov 2026): what these tests send to, whatever the defaults.
        self.config.private_text_model = TEXT
        self.config.private_premium_model = "TEE/glm-5.3"
        self.config.private_vision_model = VISION

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


# ---- signatures ----------------------------------------------------------------------

class Signatures(unittest.TestCase):
    def test_keccak_and_addresses_match_known_vectors(self):
        self.assertEqual(keccak256(b"").hex(),
                         "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
        self.assertEqual(keccak256(b"abc").hex(),
                         "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45")
        self.assertEqual(address_of(1), "0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf")
        self.assertEqual(address_of(KEY), ADDRESS)

    def test_a_signature_recovers_its_signer_and_only_its_signer(self):
        digest = personal_hash(b"req:resp")
        signature = sign(digest, KEY, 987654321)
        self.assertEqual(recover(digest, signature), ADDRESS)
        self.assertEqual(recover_personal("req:resp", signature.hex()), ADDRESS)
        self.assertNotEqual(recover(personal_hash(b"tampered"), signature), ADDRESS)


# ---- TEE attestation -----------------------------------------------------------------

class TeeAttestation(unittest.TestCase):
    def client(self, **server):
        return FakeNanoGpt(**server).tee_client(API_URL, "k", TEXT)

    def test_a_bound_quote_intel_and_nvidia_vouch_for_is_attested_its_loose_keys_named(self):
        """The quote binds the key that signs each reply's record, as nano-gpt serves
        it (Nov 2026), and not the gateway's receipt keys: said, keyset or none. Nor
        its GPUs: NVIDIA vouches for them, for our nonce, but the quote's report data is
        the signing key and the nonce, nothing of the GPUs' (SealedLore, Nov 11 2026)."""
        attestation = self.client().attest()
        self.assertEqual(attestation.level, "partial")
        self.assertEqual(attestation.shortfalls,
                         [privacy.RECEIPT_KEYS_LOOSE, privacy.GPUS_LOOSE])
        self.assertTrue(attestation.gpu_ok)
        self.assertEqual(attestation.gpus, 8)
        self.assertEqual(attestation.tcb_status, "UpToDate")
        self.assertEqual(attestation.signing_address, address_of(KEY).lower())
        self.assertIn("binds the signing key to our nonce", attestation.detail)
        self.assertIn("vouches for 8 GPUs", attestation.detail)
        self.assertIn("the quote does not commit to the GPU evidence, so the GPUs may be "
                      "another machine's", attestation.detail)
        self.assertEqual(attestation.headline, "TEE attested (receipt keys not in the "
                                               "quote, GPUs not tied to the quote)")
        # No gateway's report and no mark of RedPill's: the machine whose key signs, not
        # known to be a gateway.
        self.assertEqual(attestation.attested, "enclave")
        self.assertIn("Whether that machine runs the model itself or passes requests on "
                      "is not shown", privacy.what_was_attested(attestation))

    def test_one_whose_quote_binds_the_gateways_keys_itself_falls_short_of_its_gpus(self):
        """RedPill's own statement in the report data: the keyset, its signing key
        among them, and our nonce - the receipt keys bound, the GPUs still not."""
        client = self.client(tied="statement")
        attestation = client.attest()
        self.assertEqual(attestation.level, "partial")
        self.assertEqual(attestation.shortfalls, [privacy.GPUS_LOOSE])
        # The keyset is the gateway's: what was attested is RedPill's gateway.
        self.assertEqual(attestation.attested, "gateway")
        self.assertEqual(attestation.headline,
                         "TEE gateway attested (GPUs not tied to the quote)")
        self.assertIn("binds the gateway's keys, its signing key among them, to our "
                      "nonce", attestation.detail)
        self.assertIsNotNone(client.keyset)
        self.assertEqual(attestation.signing_address, address_of(KEY).lower())

    def test_no_gpu_evidence_is_named_once_and_not_as_gpus_not_tied(self):
        """With no GPU evidence there is nothing for the quote to leave untied."""
        attestation = self.client(tied="statement", evidence=False).attest()
        self.assertEqual(attestation.shortfalls, ["no GPU evidence"])

    def test_no_gpu_evidence_is_partial_and_says_so(self):
        attestation = self.client(evidence=False).attest()
        self.assertEqual(attestation.level, "partial")
        self.assertIsNone(attestation.gpu_ok)
        self.assertIn("no GPU evidence", attestation.headline)

    def test_an_unbound_nonce_is_refused(self):
        with self.assertRaisesRegex(PrivacyError, "did not bind"):
            self.client(nonce_bound=False).attest()

    def test_a_quote_intel_does_not_vouch_for_is_refused(self):
        with self.assertRaisesRegex(PrivacyError, "failed verification: .*revoked"):
            self.client(intel=dcap.DcapError("the PCK certificate has been revoked")).attest()

    def test_a_tcb_that_is_not_current_is_partial_and_named(self):
        stale = dcap.Result(status="OutOfDate", platform="OutOfDate", qe="UpToDate")
        attestation = self.client(intel=stale).attest()
        self.assertEqual(attestation.level, "partial")
        self.assertIn("Intel TCB OutOfDate", attestation.headline)

    def test_intel_out_of_reach_is_partial_not_a_pass(self):
        attestation = self.client(intel=dcap.Result(collateral=False)).attest()
        self.assertEqual(attestation.level, "partial")
        self.assertIn("Intel TCB unchecked", attestation.headline)

    def test_without_cryptography_nothing_is_attested_and_it_says_what_to_install(self):
        """It used to pass with "signatures unchecked": the quote's bytes, unchecked,
        named the key, and every reply that key signed then read "signed by attested
        enclave"."""
        for intel, nvidia in ((ImportError("cryptography"), ImportError("cryptography")),
                              (UP_TO_DATE, ImportError("cryptography"))):
            with self.assertRaisesRegex(PrivacyError, "cannot be checked without Python's "
                                                      "cryptography package "
                                                      r"\(python3-cryptography\)"):
                self.client(intel=intel, nvidia=nvidia).attest()

    def test_a_verdict_nvidia_did_not_sign_is_refused(self):
        with self.assertRaisesRegex(PrivacyError, "GPU attestation failed: .*nonce"):
            self.client(nvidia=nras.NrasError("not made for this request's nonce")).attest()
        with self.assertRaisesRegex(PrivacyError, "NVIDIA rejected"):
            self.client(gpu=False).attest()
        with self.assertRaisesRegex(PrivacyError, "NVIDIA rejected"):
            self.client(nras_status=400).attest()

    def test_nvidia_out_of_reach_is_partial(self):
        self.assertIn("GPUs unverified", self.client(nras_status=503).attest().headline)
        keys = self.client(nvidia=nras.KeysUnavailable("keys could not be fetched"))
        self.assertIn("NVIDIA signature unchecked", keys.attest().headline)

    def test_nvidia_is_asked_about_the_gpu_evidence_with_our_nonce(self):
        """nano-gpt's copy of the GPU evidence names a nonce of its own, and NVIDIA was
        sent that one: evidence replayed with the nonce it was made for came back
        vouched for, for that nonce. Now NVIDIA checks it against ours."""
        address = address_of(KEY).lower()
        ours = []

        def respond(nonce):
            ours.append(nonce)
            report = bytes.fromhex(address[2:]) + bytes(12) + bytes.fromhex(nonce)
            return 200, {"signing_address": address, "intel_quote": fake_quote(report),
                         "nvidia_payload": json.dumps({
                             "nonce": "0d" * 32, "arch": "HOPPER",
                             "evidence_list": [{"evidence": "e"}]})}

        server = ShapedNanoGpt(respond)
        server.tee_client(API_URL, "k", TEXT).attest()
        self.assertEqual(server.nras_nonces, ours)
        sent = next(p["json"] for p in server.posts if p["url"] == privacy.NRAS_URL)
        self.assertEqual((sent["arch"], sent["evidence_list"]), ("HOPPER",
                                                                 [{"evidence": "e"}]))

    def test_a_model_offering_no_attestation_is_refused(self):
        with self.assertRaisesRegex(PrivacyError, "offers no attestation"):
            self.client(attestation_status=400).attest()

    def test_reply_records(self):
        """Only the signer was checked, so "signed" said nothing of the text shown: the
        record's response hash must be the hash of the exact bytes that came now. From
        SealedLore (Nov 2026)."""
        server = FakeNanoGpt()
        client = server.tee_client(API_URL, "k", TEXT)
        client.attest()
        came = stream_hash(server.stream())
        self.assertEqual(client.check_reply("chatcmpl-1", body_hash=came)[0],
                         privacy.VERIFIED)
        self.assertEqual(client.check_reply("chatcmpl-1")[0], privacy.UNCHECKED,
                         "no bytes to compare")
        state, detail = client.check_reply("chatcmpl-1",
                                           body_hash=stream_hash(b"data: [DONE]\n\n"))
        self.assertEqual(state, privacy.FAILED)
        self.assertIn("other bytes than the reply that came", detail)

        other = self.client(signer=1)
        other.attest()
        self.assertEqual(other.check_reply("chatcmpl-1", body_hash=came)[0], privacy.FAILED)

        none_kept = self.client(signature_status=500)
        none_kept.attest()
        self.assertEqual(none_kept.check_reply("chatcmpl-1", body_hash=came)[0],
                         privacy.UNCHECKED)
        self.assertEqual(client.check_reply(None)[0], privacy.UNCHECKED)


# ---- real evidence -------------------------------------------------------------------

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data",
                       "tee_attestation.json")


def _has_cryptography():
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


def key_usage(cert_sign):
    """keyUsage as Intel's certificates have it: a CA's key signs certificates and
    CRLs, any other's signs data."""
    from cryptography import x509
    return x509.KeyUsage(digital_signature=not cert_sign, content_commitment=not cert_sign,
                         key_encipherment=False, data_encipherment=False,
                         key_agreement=False, key_cert_sign=cert_sign, crl_sign=cert_sign,
                         encipher_only=False, decipher_only=False)


def synthetic_cert(name, key, issuer=None, ca=None, path_length=None, cert_sign=None):
    """A certificate named `name` for `key`, signed by `issuer` - (its certificate, its
    key) - or by itself; with basicConstraints if `ca` is given, and keyUsage if
    `cert_sign` is."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    issuer_cert, issuer_key = issuer or (None, key)
    builder = (x509.CertificateBuilder().subject_name(subject)
               .issuer_name(issuer_cert.subject if issuer_cert else subject)
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(datetime(2018, 1, 1, tzinfo=timezone.utc))
               .not_valid_after(datetime(2049, 1, 1, tzinfo=timezone.utc)))
    if ca is not None:
        builder = builder.add_extension(x509.BasicConstraints(ca=ca, path_length=path_length),
                                        critical=True)
    if cert_sign is not None:
        builder = builder.add_extension(key_usage(cert_sign), critical=True)
    return builder.sign(issuer_key, hashes.SHA256())


class FixtureSession:
    """Serves one real attestation, captured live from TEE/glm-5.3-flash with Intel's
    collateral and NVIDIA's answer and key, exactly as they came (tests/data)."""

    def __init__(self, fixture, intel_status=200, jwks=None):
        self.fixture = fixture
        self.intel_status = intel_status
        self.jwks = fixture["jwks"] if jwks is None else jwks
        self.closed = False

    def close(self):
        self.closed = True

    def get(self, url, params=None, headers=None, timeout=None, **_kwargs):
        if "/tee/attestation" in url:
            return FakeResponse(200, {
                "signing_address": self.fixture["signing_address"],
                "intel_quote": self.fixture["intel_quote"],
                "nvidia_payload": json.dumps({"nonce": self.fixture["nonce"],
                                              "evidence_list": [{"evidence": "e"}]})})
        if url == nras.JWKS_URL:
            return FakeResponse(200, self.jwks)
        for item in self.fixture["collateral"]:
            if item["url"] == url and (item["params"] or None) == (params or None):
                if self.intel_status != 200:
                    return FakeResponse(self.intel_status, {})
                return FakeResponse(item["status"], None,
                                    content=base64.b64decode(item["body"]),
                                    headers=item["headers"])
        return FakeResponse(404, {})

    def post(self, url, json=None, headers=None, timeout=None, **_kw):
        if url == privacy.NRAS_URL:
            return FakeResponse(200, self.fixture["nras_answer"])
        return FakeResponse(404, {})


class KeysOutOfReach(FakeNanoGpt):
    """nano-gpt as FakeNanoGpt has it, a quote binding our nonce and all, but NVIDIA's
    service answering with the verdict captured in tests/data - made for the nonce of
    that request - and its signing keys out of reach."""

    def __init__(self, fixture, **kwargs):
        super().__init__(**kwargs)
        self.fixture = fixture

    def get(self, url, params=None, headers=None, timeout=None, **_kwargs):
        if url == nras.JWKS_URL:
            self.gets.append(url)
            return FakeResponse(503, {})
        return super().get(url, params, headers, timeout)

    def post(self, url, json=None, **kwargs):
        if url == privacy.NRAS_URL:
            self.posts.append({"url": url, "json": json})
            return FakeResponse(200, self.fixture["nras_answer"])
        return super().post(url, json=json, **kwargs)


@unittest.skipUnless(_has_cryptography(), "the cryptography package is not installed")
class RealEvidence(unittest.TestCase):
    """Intel's and NVIDIA's real signatures, checked at the moment they were captured."""

    def setUp(self):
        with open(FIXTURE) as f:
            self.fixture = json.load(f)
        self.now = self.fixture["now"]
        self.when = datetime.fromtimestamp(self.now, timezone.utc)
        self.quote = bytes.fromhex(self.fixture["intel_quote"])
        self.session = FixtureSession(self.fixture)
        dcap._cache.clear()
        nras._keys.update(at=0.0, keys={})

    def tearDown(self):
        dcap._cache.clear()
        nras._keys.update(at=0.0, keys={})

    def intel(self, raw=None, session=None):
        return dcap.verify(raw or self.quote, session or self.session, now=self.when)

    def nvidia(self, answer=None, nonce=None, session=None, now=None):
        return nras.verify(answer or self.fixture["nras_answer"],
                           nonce or self.fixture["nonce"], session or self.session,
                           now=now or self.now)

    # Intel

    def test_the_quote_verifies_up_to_intels_root_and_is_current(self):
        result = self.intel()
        self.assertTrue(result.collateral)
        self.assertEqual(result.status, "UpToDate")
        self.assertEqual((result.platform, result.module, result.qe),
                         ("UpToDate", "UpToDate", "UpToDate"))
        self.assertEqual(result.fmspc, "20a06f000000")

    def test_a_revoked_tcb_is_refused_whatever_else_is_named(self):
        """Only the worst status was compared with Revoked, and one this app does not
        list ranks above it: a platform Intel had revoked passed as partial beside it."""
        for platform, module, qe in (("Revoked", "TDRelaunchAdvised", "UpToDate"),
                                     ("UpToDate", "Revoked", "SomethingNew"),
                                     ("SomethingNew", "UpToDate", "Revoked")):
            dcap._cache.clear()
            with mock.patch.object(dcap, "platform_level",
                                   return_value={"tcbStatus": platform}), \
                    mock.patch.object(dcap, "module_status", return_value=module), \
                    mock.patch.object(dcap, "qe_status", return_value=qe), \
                    self.assertRaisesRegex(dcap.DcapError, "revoked this platform"):
                self.intel()
        dcap._cache.clear()
        with mock.patch.object(dcap, "module_status", return_value="TDRelaunchAdvised"):
            result = self.intel()
        self.assertEqual(result.status, "TDRelaunchAdvised")    # partial, and named

    def test_a_changed_report_breaks_the_quote_signature(self):
        tampered = bytearray(self.quote)
        tampered[dcap.HEADER_LEN + 520] ^= 1            # the report data: our nonce
        with self.assertRaisesRegex(dcap.DcapError, "quote's signature"):
            self.intel(bytes(tampered))

    def test_a_debug_td_is_refused(self):
        debug = bytearray(self.quote)
        debug[dcap.HEADER_LEN + 120] |= 0x01            # TDATTRIBUTES.DEBUG
        with self.assertRaisesRegex(dcap.DcapError, "debug TD"):
            self.intel(bytes(debug))

    def test_a_chain_to_any_other_root_is_refused(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Intel SGX Root CA"),
                          x509.NameAttribute(x509.NameOID.ORGANIZATION_NAME,
                                             "Intel Corporation"),
                          x509.NameAttribute(x509.NameOID.LOCALITY_NAME, "Santa Clara"),
                          x509.NameAttribute(x509.NameOID.STATE_OR_PROVINCE_NAME, "CA"),
                          x509.NameAttribute(x509.NameOID.COUNTRY_NAME, "US")])
        # Intel's root in every respect but its key, extensions included.
        impostor = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                    .public_key(key.public_key()).serial_number(1)
                    .not_valid_before(datetime(2018, 1, 1, tzinfo=timezone.utc))
                    .not_valid_after(datetime(2049, 1, 1, tzinfo=timezone.utc))
                    .add_extension(x509.BasicConstraints(ca=True, path_length=1),
                                   critical=True)
                    .add_extension(key_usage(cert_sign=True), critical=True)
                    .sign(key, hashes.SHA256()))
        original = dcap.intel_root
        dcap.intel_root = lambda: impostor
        try:
            with self.assertRaisesRegex(dcap.DcapError, "signature does not verify"):
                self.intel()
        finally:
            dcap.intel_root = original

    def test_a_revocation_list_intel_did_not_sign_is_refused(self):
        forged = json.loads(json.dumps(self.fixture))
        crl = bytearray(base64.b64decode(forged["collateral"][0]["body"]))
        crl[-5] ^= 1                                    # inside the CRL's signature
        forged["collateral"][0]["body"] = base64.b64encode(bytes(crl)).decode()
        with self.assertRaisesRegex(dcap.DcapError, "CRL is not signed"):
            self.intel(session=FixtureSession(forged))

    def test_tcb_information_intel_did_not_sign_is_refused(self):
        forged = json.loads(json.dumps(self.fixture))
        body = base64.b64decode(forged["collateral"][2]["body"]).decode()
        body = body.replace('"tcbEvaluationDataNumber":', '"tcbEvaluationDataNumber":1', 1)
        forged["collateral"][2]["body"] = base64.b64encode(body.encode()).decode()
        with self.assertRaisesRegex(dcap.DcapError, "signature on its tcbInfo"):
            self.intel(session=FixtureSession(forged))

    def test_tcb_information_signed_with_a_pck_chain_is_refused(self):
        """A PCK certificate chains to Intel's root just as the TCB signing one does,
        and its key lives in the very platform whose TCB is being judged."""
        from urllib.parse import quote as url_quote
        pck_chain = dcap.parse_quote(self.quote).pck_chain_pem.decode()
        for index, header, key in ((2, "TCB-Info-Issuer-Chain", "tcbInfo"),
                                   (3, "SGX-Enclave-Identity-Issuer-Chain",
                                    "enclaveIdentity")):
            dcap._cache.clear()
            forged = json.loads(json.dumps(self.fixture))
            forged["collateral"][index]["headers"][header] = url_quote(pck_chain)
            with self.assertRaisesRegex(dcap.DcapError, f"Intel's {key} isn't signed by "
                                                        f"Intel's TCB signing certificate"):
                self.intel(session=FixtureSession(forged))

    def test_collateral_out_of_reach_is_reported_not_passed(self):
        result = self.intel(session=FixtureSession(self.fixture, intel_status=503))
        self.assertFalse(result.collateral)
        self.assertEqual(result.status, "")
        self.assertIn("could not be fetched", result.notes[-1])

    def test_collateral_that_arrived_but_cannot_be_read_is_refused(self):
        """Out of reach is "unchecked", a partial attestation. What did arrive and
        cannot be read was taken for the same - a CRL that is no CRL, an issuer chain or
        a signed document left out, JSON that does not parse - so that an answer shaped
        to fail parsing, by whatever answered at Intel's address, bought a pass as
        "unchecked" for a revoked platform. It is refused now, as a bad signature is.
        From DA Vibe Manager's copy of this module (Nov 2026)."""
        def forged(index, body=None, drop_header=None):
            copy = json.loads(json.dumps(self.fixture))
            if body is not None:
                copy["collateral"][index]["body"] = base64.b64encode(body).decode()
            if drop_header:
                del copy["collateral"][index]["headers"][drop_header]
            return FixtureSession(copy)

        for session, refusal in (
                (forged(0, b"<html>not a CRL</html>"), "a CRL from Intel could not be read"),
                (forged(1, b"<html>not a CRL</html>"), "a CRL from Intel could not be read"),
                (forged(2, drop_header="TCB-Info-Issuer-Chain"),
                 "Intel's response had no TCB-Info-Issuer-Chain"),
                (forged(3, drop_header="SGX-Enclave-Identity-Issuer-Chain"),
                 "Intel's response had no SGX-Enclave-Identity-Issuer-Chain"),
                (forged(2, b'{"signature": "00"}'), "Intel's tcbInfo was missing"),
                (forged(3, b'{"enclaveIdentity": {"id": "TD_QE"'),
                 "Intel's collateral could not be read")):
            dcap._cache.clear()
            with self.subTest(refusal), self.assertRaisesRegex(dcap.DcapError, refusal):
                self.intel(session=session)

    def test_an_attestation_whose_collateral_cannot_be_read_is_refused_not_partial(self):
        copy = json.loads(json.dumps(self.fixture))
        copy["collateral"][0]["body"] = base64.b64encode(b"<html>maintenance</html>").decode()
        client = TeeClient(API_URL, "k", self.fixture["model"], session=FixtureSession(copy),
                           intel=lambda raw, s: dcap.verify(raw, s, now=self.when),
                           nvidia=lambda a, n, s: nras.verify(a, n, s, now=self.now))
        with mock.patch.object(privacy.secrets, "token_hex",
                               return_value=self.fixture["nonce"]), \
                self.assertRaisesRegex(PrivacyError, "failed verification: a CRL from "
                                                     "Intel could not be read"):
            client.attest()

    def test_collateral_that_cannot_be_read_is_not_kept_for_the_hour(self):
        """A 200 that was not Intel's - a proxy's page, a portal's - was cached as it came,
        and refused every quote for the hour the cache lasts, however soon Intel's service
        answered again. Now what is fetched for a quote is kept once all of it has been
        read and its signatures checked. From DA Toolkit (322cdb1)."""
        portal = json.loads(json.dumps(self.fixture))
        for item in portal["collateral"]:
            item["body"] = base64.b64encode(b"<html>Sign in to the Wi-Fi</html>").decode()
        with self.assertRaisesRegex(dcap.DcapError, "could not be read"):
            self.intel(session=FixtureSession(portal))
        self.assertEqual(dcap._cache, {}, "nothing of it kept")
        # Intel's own answer, a moment later, is read and checked - and then kept.
        self.assertEqual(self.intel().status, "UpToDate")
        self.assertEqual({key[0] for key in dcap._cache},
                         {item["url"] for item in self.fixture["collateral"]})
        gone = FixtureSession(self.fixture, intel_status=503)
        self.assertTrue(self.intel(session=gone).collateral, "served from what was kept")
        # One whose signature fails is not kept either.
        dcap._cache.clear()
        forged = json.loads(json.dumps(self.fixture))
        body = json.loads(base64.b64decode(forged["collateral"][2]["body"]))
        body["signature"] = "00" * 64
        forged["collateral"][2]["body"] = base64.b64encode(json.dumps(body).encode()).decode()
        with self.assertRaises(dcap.DcapError):
            self.intel(session=FixtureSession(forged))
        self.assertEqual(dcap._cache, {})

    def test_a_quote_or_collateral_that_cannot_be_read_is_refused_as_that(self):
        """Read in ways the checks did not foresee, they raised Python's own errors -
        a PCK chain that is no PEM, a key of another kind - which went up as they were.
        A DcapError now, saying the quote could not be read. From DA Toolkit (0a4a8af)."""
        quote = dcap.parse_quote(self.quote)
        broken = self.quote.replace(quote.pck_chain_pem,
                                    b"x" * len(quote.pck_chain_pem))
        with self.assertRaisesRegex(dcap.DcapError, "PCK chain could not be read"):
            self.intel(broken)
        for error in (AttributeError("'str' object has no attribute 'get'"),
                      RecursionError("maximum recursion depth exceeded"),
                      TypeError("unsupported operand")):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(dcap, "verify_chain", side_effect=error), \
                    self.assertRaisesRegex(dcap.DcapError,
                                           f"could not be read \\({type(error).__name__}\\)"):
                self.intel()
        # What says what it is goes up as it is: no cryptography is nothing verified.
        with mock.patch.object(dcap, "verify_chain", side_effect=ImportError("no")), \
                self.assertRaises(ImportError):
            self.intel()

    def test_the_quoting_enclave_is_intels_whether_or_not_its_collateral_can_be_had(self):
        """It is what makes the attestation key the QE's, not any enclave's the platform
        certified. It was checked only against Intel's QE identity, fetched with the
        collateral: out of reach, or made so, a quote such an enclave signed passed as
        partial."""
        quote = dcap.parse_quote(self.quote)
        dcap.qe_is_intels(dcap.INTEL_TD_QE, quote.qe_report)       # the real one is
        other = bytearray(quote.qe_report)
        other[128:160] = b"\x11" * 32                               # another's MRSIGNER
        with self.assertRaisesRegex(dcap.DcapError, "not signed by Intel"):
            dcap.qe_is_intels(dcap.INTEL_TD_QE, bytes(other))
        # The real quote, held to an identity its QE does not have, with Intel's
        # collateral out of reach: refused, not partial.
        impostor = dict(dcap.INTEL_TD_QE, mrsigner="11" * 32)
        with mock.patch.object(dcap, "INTEL_TD_QE", impostor), \
                self.assertRaisesRegex(dcap.DcapError, "not signed by Intel"):
            self.intel(session=FixtureSession(self.fixture, intel_status=503))

    def test_the_td_qe_identity_pinned_is_the_one_intel_signed(self):
        item = next(c for c in self.fixture["collateral"]
                    if c["url"] == dcap.QE_IDENTITY_URL)
        signed = json.loads(base64.b64decode(item["body"]))["enclaveIdentity"]
        self.assertEqual(dcap.INTEL_TD_QE, {key: signed[key] for key in dcap.INTEL_TD_QE})

    # NVIDIA

    def test_nvidias_verdict_verifies_for_every_gpu(self):
        self.assertEqual(self.nvidia(), 8)

    def test_a_verdict_for_another_nonce_is_refused(self):
        with self.assertRaisesRegex(nras.NrasError, "nonce"):
            self.nvidia(nonce="00" * 32)

    def test_an_old_verdict_is_refused(self):
        with self.assertRaisesRegex(nras.NrasError, "validity window"):
            self.nvidia(now=self.now + 86400)

    def test_edited_claims_break_nvidias_signature(self):
        answer = json.loads(json.dumps(self.fixture["nras_answer"]))
        header, claims, signature = answer[0][1].split(".")
        decoded = json.loads(base64.urlsafe_b64decode(claims + "=="))
        decoded["jti"] = "replayed"
        claims = base64.urlsafe_b64encode(json.dumps(decoded).encode()).decode().rstrip("=")
        answer[0][1] = f"{header}.{claims}.{signature}"
        with self.assertRaisesRegex(nras.NrasError, "signature does not verify"):
            self.nvidia(answer)

    def test_a_token_in_no_shape_to_read_is_refused_as_that(self):
        """A token whose header or claims are no objects, or whose validity window is no
        times, and anything else reading NVIDIA's answer raises, went up as the Python
        error it was. An NrasError now. From DA Toolkit (0a4a8af)."""
        def part(data):
            return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

        nonce = self.fixture["nonce"]
        for header, claims in (([1], {}), ({"alg": "ES384"}, "claims"),
                               ({"alg": "ES384"}, [1, 2])):
            token = f"{part(header)}.{part(claims)}.{part('x' * 72)}"
            with self.subTest(header=header, claims=claims), \
                    self.assertRaisesRegex(nras.NrasError, "malformed token"):
                nras.verify_token(token, self.session, nonce, self.now, signed=False)
        for window in ({"nbf": "yesterday", "exp": self.now}, {"exp": [self.now]},
                       {"nbf": None}):
            claims = dict(window, iss=nras.ISSUER, eat_nonce=nonce)
            with self.subTest(window=window), \
                    self.assertRaisesRegex(nras.NrasError, "not given as times"):
                nras._claims_hold(claims, nonce, self.now)
        with mock.patch.object(nras, "_public_key", side_effect=KeyError("x")), \
                self.assertRaisesRegex(nras.NrasError, r"could not be read \(KeyError\)"):
            self.nvidia()
        with mock.patch.object(nras, "_verify", side_effect=ImportError("no")), \
                self.assertRaises(ImportError):
            self.nvidia()

    def test_a_gpu_token_swapped_for_another_is_refused(self):
        answer = json.loads(json.dumps(self.fixture["nras_answer"]))
        gpus = sorted(answer[1])
        answer[1][gpus[0]] = answer[1][gpus[1]]
        with self.assertRaisesRegex(nras.NrasError, "not the one"):
            self.nvidia(answer)

    def test_a_key_nvidia_does_not_publish_is_refused(self):
        session = FixtureSession(self.fixture, jwks={"keys": []})
        with self.assertRaisesRegex(nras.NrasError, "does not publish"):
            self.nvidia(session=session)

    def attest_with_nvidias_keys_out_of_reach(self, nonce, now):
        """The attestation, made with `nonce`, at `now`, of a TEE model whose GPU
        evidence NVIDIA answered for with the captured verdict."""
        server = KeysOutOfReach(self.fixture)
        client = TeeClient(API_URL, "k", TEXT, session=server, intel=server.intel_verify)
        try:
            with mock.patch.object(privacy.secrets, "token_hex", return_value=nonce), \
                    mock.patch("time.time", return_value=now):
                return client.attest()
        finally:
            self.assertIn(nras.JWKS_URL, server.gets, "NVIDIA's keys were not looked for")

    def test_with_nvidias_keys_out_of_reach_a_verdict_for_another_nonce_is_refused(self):
        """Without its keys NVIDIA's signatures cannot be checked, and only the overall
        verdict used to be read: one made for an earlier request passed as "unchecked".
        The answer comes over TLS from NVIDIA itself, so its nonce and its time are
        held to even then."""
        with self.assertRaisesRegex(PrivacyError, "GPU attestation failed: NVIDIA's "
                                                  "verdict was not made for this "
                                                  "request's nonce"):
            self.attest_with_nvidias_keys_out_of_reach("0d" * 32, self.now)

    def test_with_nvidias_keys_out_of_reach_an_old_verdict_is_refused(self):
        with self.assertRaisesRegex(PrivacyError, "GPU attestation failed: a token is "
                                                  "outside its validity window"):
            self.attest_with_nvidias_keys_out_of_reach(self.fixture["nonce"],
                                                       self.now + 86400)

    def test_without_nvidias_keys_each_gpus_verdict_is_still_checked(self):
        """Only the overall verdict, its nonce and its time were read without NVIDIA's
        keys: a GPU whose token said its measurements failed, or a GPU token the
        overall one does not list, passed as "unchecked"."""
        no_keys = FixtureSession(self.fixture, jwks={"no": "keys"})
        with self.assertRaises(nras.KeysUnavailable):
            self.nvidia(session=no_keys)                    # as it came: unchecked
        label, overall = self.fixture["nras_answer"][0]
        tokens = dict(self.fixture["nras_answer"][1])
        gpu = sorted(tokens)[0]
        header, claims, signature = tokens[gpu].split(".")
        failing = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))
        failing["measres"] = "fail"
        part = base64.urlsafe_b64encode(json.dumps(failing).encode()).decode().rstrip("=")
        tokens[gpu] = f"{header}.{part}.{signature}"
        # Listed by the overall verdict, digest and all: only the signatures, which go
        # unchecked here, would have told it from NVIDIA's.
        o_header, o_claims, o_signature = overall.split(".")
        verdict = json.loads(base64.urlsafe_b64decode(o_claims + "=" * (-len(o_claims) % 4)))
        verdict["submods"][gpu][1][1] = hashlib.sha256(tokens[gpu].encode()).hexdigest()
        o_part = base64.urlsafe_b64encode(json.dumps(verdict).encode()).decode().rstrip("=")
        forged = [[label, f"{o_header}.{o_part}.{o_signature}"], tokens]
        with self.assertRaisesRegex(nras.NrasError, f"{gpu} failing: measurements"):
            self.nvidia(answer=forged, session=no_keys)
        unlisted = [[label, overall], dict(tokens)]
        with self.assertRaisesRegex(nras.NrasError, "not the one NVIDIA's verdict lists"):
            self.nvidia(answer=unlisted, session=no_keys)

    def test_keys_fetched_before_are_used_when_fresh_ones_cannot_be_had(self):
        """Older than an hour, but NVIDIA's, fetched over TLS from its own service: a
        signature checked against them beats one not checked at all."""
        self.assertEqual(self.nvidia(), 8)                  # fetched now, and kept
        nras._keys["at"] = dcap.since_boot() - nras.KEYS_TTL - 1
        no_keys = FixtureSession(self.fixture, jwks={"no": "keys"})
        self.assertEqual(self.nvidia(session=no_keys), 8)
        label, overall = self.fixture["nras_answer"][0]
        forged = overall[:-4] + ("AAAA" if not overall.endswith("AAAA") else "BBBB")
        with self.assertRaisesRegex(nras.NrasError, "signature does not verify"):
            self.nvidia(answer=[[label, forged], self.fixture["nras_answer"][1]],
                        session=no_keys)

    def test_with_nvidias_keys_out_of_reach_a_current_verdict_is_partial(self):
        attestation = self.attest_with_nvidias_keys_out_of_reach(self.fixture["nonce"],
                                                                 self.now)
        self.assertEqual(attestation.level, "partial")
        self.assertIn("NVIDIA signature unchecked", attestation.headline)
        self.assertIn("NVIDIA's verdict unchecked", attestation.summary)

    # where their requests go

    def test_without_a_session_given_each_uses_netguards(self):
        """They made their own requests.Session, which follows a redirect wherever it
        points, https to plain http included. netguard's follows one only where the
        request could have been sent in the first place."""
        import inspect

        import requests
        for module in (privacy, dcap, nras):
            self.assertNotIn("requests.Session(", inspect.getsource(module))
        plain = AssertionError("a plain requests.Session was made")
        with mock.patch.object(netguard, "session", return_value=self.session) as made, \
                mock.patch.object(requests, "Session", side_effect=plain):
            self.assertEqual(dcap.verify(self.quote, now=self.when).status, "UpToDate")
            self.assertTrue(self.session.closed, "dcap.verify left its own session open")
            self.assertEqual(nras.verify(self.fixture["nras_answer"], self.fixture["nonce"],
                                         now=self.now), 8)
            self.assertIs(TeeClient(API_URL, "k", TEXT).session, self.session)
        self.assertEqual(made.call_count, 3)

    # together

    def test_the_whole_attestation_holds_with_only_its_receipt_keys_and_gpus_short(self):
        """Sept 2026's capture has no keyset: no receipts, and nothing binds them
        either; and its quote binds the signing key and our nonce, not its GPUs.
        Everything else is proved."""
        client = TeeClient(API_URL, "k", self.fixture["model"], session=self.session,
                           intel=lambda raw, s: dcap.verify(raw, s, now=self.when),
                           nvidia=lambda a, n, s: nras.verify(a, n, s, now=self.now))
        original = privacy.secrets.token_hex
        privacy.secrets.token_hex = lambda _n: self.fixture["nonce"]
        try:
            attestation = client.attest()
        finally:
            privacy.secrets.token_hex = original
        self.assertEqual(attestation.headline, "TEE attested (receipt keys not in the "
                                               "quote, GPUs not tied to the quote)")
        self.assertEqual(attestation.shortfalls,
                         [privacy.RECEIPT_KEYS_LOOSE, privacy.GPUS_LOOSE])
        self.assertEqual((attestation.gpus, attestation.tcb_status), (8, "UpToDate"))
        self.assertEqual(attestation.signing_address, self.fixture["signing_address"])
        self.assertIsNone(client.keyset)


@unittest.skipUnless(_has_cryptography(), "the cryptography package is not installed")
class IntelsChainRules(unittest.TestCase):
    """verify_chain held a certificate to its issuer's name, signature and dates, and
    no more: any certificate Intel's root vouched for - the TCB signing one, a PCK
    certificate whose key a compromised platform gave up - could issue certificates of
    its own that passed as Intel's. And Intel's TCB information and QE identity were
    believed signed by any certificate chaining to the root. Synthetic chains, under a
    root of their own; the real one is RealEvidence's."""

    NOW = datetime(2026, 9, 26, tzinfo=timezone.utc)

    @classmethod
    def setUpClass(cls):
        from cryptography.hazmat.primitives.asymmetric import ec
        cls.keys = {name: ec.generate_private_key(ec.SECP256R1())
                    for name in ("root", "ca", "leaf")}

    def root(self, path_length=1):
        return synthetic_cert("Test Root CA", self.keys["root"], ca=True,
                              path_length=path_length, cert_sign=True)

    def under(self, issuer, issuer_key, name, key, **extensions):
        return synthetic_cert(name, self.keys[key], (issuer, self.keys[issuer_key]),
                              **extensions)

    def test_a_chain_of_authorities_allowed_to_sign_verifies(self):
        root = self.root()
        ca = self.under(root, "root", "Test CA", "ca", ca=True, path_length=0,
                        cert_sign=True)
        leaf = self.under(ca, "ca", "Test leaf", "leaf", ca=False, cert_sign=False)
        dcap.verify_chain([leaf, ca], root, self.NOW)

    def test_a_chain_through_a_certificate_that_is_no_ca_is_refused(self):
        root = self.root()
        signing = self.under(root, "root", "Intel SGX TCB Signing", "ca", ca=False,
                             cert_sign=False)
        leaf = self.under(signing, "ca", "Intel SGX PCK Certificate", "leaf", ca=False,
                          cert_sign=False)
        with self.assertRaisesRegex(dcap.DcapError, "CN=Intel SGX TCB Signing signed a "
                                                    "certificate, and is not a "
                                                    "certificate authority"):
            dcap.verify_chain([leaf, signing], root, self.NOW)
        # Nor one that does not say what it is.
        bare = self.under(root, "root", "Bare", "ca")
        leaf = self.under(bare, "ca", "Test leaf", "leaf", ca=False)
        with self.assertRaisesRegex(dcap.DcapError, "Bare signed a certificate, and is "
                                                    "not a certificate authority"):
            dcap.verify_chain([leaf, bare], root, self.NOW)

    def test_an_authority_beyond_its_path_length_is_refused(self):
        root = self.root(path_length=0)
        ca = self.under(root, "root", "Test CA", "ca", ca=True, path_length=0,
                        cert_sign=True)
        leaf = self.under(ca, "ca", "Test leaf", "leaf", ca=False, cert_sign=False)
        with self.assertRaisesRegex(dcap.DcapError, "Test Root CA may have 0 certificate "
                                                    "authorities below it, and the chain "
                                                    "puts 1 there"):
            dcap.verify_chain([leaf, ca], root, self.NOW)

    def test_an_authority_whose_key_is_not_for_certificates_is_refused(self):
        root = self.root()
        ca = self.under(root, "root", "Test CA", "ca", ca=True, path_length=0,
                        cert_sign=False)
        leaf = self.under(ca, "ca", "Test leaf", "leaf", ca=False, cert_sign=False)
        with self.assertRaisesRegex(dcap.DcapError, "Test CA signed a certificate with "
                                                    "a key not meant for that"):
            dcap.verify_chain([leaf, ca], root, self.NOW)

    def signed_tcb_info(self, signer_name, through_ca=False):
        """Intel's TCB info as its service sends it, signed by a certificate named
        `signer_name` that the root issued - or, `through_ca`, that a CA under the root
        issued."""
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        from cryptography.hazmat.primitives.serialization import Encoding
        root = self.root()
        issuers = [root]
        if through_ca:
            issuers.insert(0, self.under(root, "root", "Intel SGX PCK Platform CA", "ca",
                                         ca=True, path_length=0, cert_sign=True))
        signer = self.under(issuers[0], "ca" if through_ca else "root", signer_name,
                            "leaf", ca=False, cert_sign=False)
        raw = json.dumps({"id": "TDX", "fmspc": "20a06f000000"}, separators=(",", ":"))
        r, s = decode_dss_signature(self.keys["leaf"].sign(raw.encode(),
                                                           ec.ECDSA(hashes.SHA256())))
        signature = (r.to_bytes(32, "big") + s.to_bytes(32, "big")).hex()
        content = f'{{"tcbInfo":{raw},"signature":"{signature}"}}'.encode()
        chain = b"".join(cert.public_bytes(Encoding.PEM) for cert in [signer] + issuers)
        return dcap._signed_json(content, "tcbInfo", chain.decode(), root, self.NOW)

    def test_tcb_info_signed_by_any_but_the_tcb_signing_certificate_is_refused(self):
        info, signer = self.signed_tcb_info("Intel SGX TCB Signing")
        self.assertEqual(info["fmspc"], "20a06f000000")
        for name in ("Intel SGX PCK Certificate", "Intel SGX TCB Signing 2"):
            with self.assertRaisesRegex(dcap.DcapError, "Intel's tcbInfo isn't signed by "
                                                        "Intel's TCB signing certificate"):
                self.signed_tcb_info(name)

    def test_the_tcb_signing_certificate_must_be_the_roots_own(self):
        """Named as Intel's TCB signing certificate, but issued by a CA under the root:
        its chain verifies, a CA allowed to issue and all, and its name was all that was
        asked of it. Now it must be the only certificate between the signature and the
        root, as in the other apps' copies of this module (Nov 2026)."""
        root = self.root()
        ca = self.under(root, "root", "Intel SGX PCK Platform CA", "ca", ca=True,
                        path_length=0, cert_sign=True)
        signer = self.under(ca, "ca", "Intel SGX TCB Signing", "leaf", ca=False,
                            cert_sign=False)
        dcap.verify_chain([signer, ca], root, self.NOW)             # a chain that holds
        with self.assertRaisesRegex(dcap.DcapError, "Intel's tcbInfo isn't signed by "
                                                    "Intel's TCB signing certificate"):
            self.signed_tcb_info("Intel SGX TCB Signing", through_ca=True)


@unittest.skipUnless(hasattr(time, "CLOCK_BOOTTIME"), "no CLOCK_BOOTTIME here")
class ClocksThatCountSleep(unittest.TestCase):
    """The end-to-end encrypted enclave's five-minute attestation, Intel's collateral
    and NVIDIA's keys were aged by time.monotonic, which stops while the machine is
    suspended: a laptop that slept for hours took them all for as fresh as when it
    went to sleep. Here the boot clock moves on while the monotonic one stands still,
    as across a suspend."""

    def setUp(self):
        self.boot = 1000.0
        real = time.clock_gettime

        def clock_gettime(clock):
            return self.boot if clock == time.CLOCK_BOOTTIME else real(clock)

        for patch in (mock.patch.object(time, "clock_gettime", clock_gettime),
                      mock.patch.object(time, "monotonic", return_value=50.0)):
            patch.start()
            self.addCleanup(patch.stop)

    def sleep(self, hours):
        self.boot += hours * 3600

    def test_the_boot_clock_is_read_and_the_monotonic_one_only_without_it(self):
        self.assertEqual(dcap.since_boot(), 1000.0)
        with mock.patch.object(dcap, "_BOOTTIME", None):
            self.assertEqual(dcap.since_boot(), 50.0)
        with mock.patch.object(time, "clock_gettime", side_effect=OSError):
            self.assertEqual(dcap.since_boot(), 50.0)

    def test_the_sealed_enclave_is_attested_again_after_a_sleep(self):
        verified = []
        enclave = sealed.Enclave(sealed.relay_url(API_URL),
                                 verifier=lambda relay, secret: verified.append(1) or 1)
        enclave.current()
        enclave.current()
        self.assertEqual(len(verified), 1)
        self.sleep(2)
        enclave.current()
        self.assertEqual(len(verified), 2)

    def test_intels_collateral_is_fetched_again_after_a_sleep(self):
        dcap._cache.clear()
        self.addCleanup(dcap._cache.clear)
        session = mock.Mock()
        session.get.return_value = FakeResponse(200, None, content=b"collateral")
        for _ in range(2):
            self.assertEqual(dcap._fetch(session, dcap.ROOT_CRL_URL)[0], b"collateral")
        self.assertEqual(session.get.call_count, 1)
        self.sleep(2)
        dcap._fetch(session, dcap.ROOT_CRL_URL)
        self.assertEqual(session.get.call_count, 2)

    def test_a_tee_attestation_is_made_again_after_a_sleep(self):
        server = FakeNanoGpt()
        session = session_for(server)
        session.ensure(TEXT)
        session.ensure(TEXT)
        self.sleep(1)
        session.ensure(TEXT)
        self.assertEqual(len(server.plain_reports()), 2)

    def test_nvidias_keys_are_fetched_again_after_a_sleep(self):
        nras._keys.update(at=0.0, keys={})
        self.addCleanup(nras._keys.update, at=0.0, keys={})
        session = mock.Mock()
        session.get.return_value = FakeResponse(200, {"keys": [{"kid": "k1"}]})
        for _ in range(2):
            self.assertIn("k1", nras._jwks(session))
        self.assertEqual(session.get.call_count, 1)
        self.sleep(2)
        nras._jwks(session)
        self.assertEqual(session.get.call_count, 2)


# ---- the session ---------------------------------------------------------------------

class InstanceEvidence:
    """Chutes' per-instance attestation, built with a real key: each instance's
    certificate key is bound into its quote's report data, and signs a body carrying the
    nonce, the quote and the GPU evidence - the shape TEE/kimi-k3 answers with. The
    signed quote is under "quote", as live in Nov 2026; `quote_fields` names others
    (Sept 2026's "tdx_quote"), or none."""

    def __init__(self, count=2):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import rsa
        self.keys, self.certs = [], []
        for i in range(count):
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,
                                                 "attestation-service")])
            cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                    .public_key(key.public_key()).serial_number(i + 1)
                    .not_valid_before(datetime(2026, 1, 1, tzinfo=timezone.utc))
                    .not_valid_after(datetime(2027, 1, 1, tzinfo=timezone.utc))
                    .sign(key, hashes.SHA256()))
            self.keys.append(key)
            self.certs.append(cert)
        self.gpu_nonce = "ab" * 32

    def body(self, nonce, sign_with=None, bind=True, signed_nonce=None, other_quote=False,
             failed=(), quote_fields=("quote",)):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        evidence = []
        for i, (key, cert) in enumerate(zip(self.keys, self.certs)):
            spki = cert.public_key().public_bytes(Encoding.DER,
                                                  PublicFormat.SubjectPublicKeyInfo)
            bound = hashlib.sha256(spki).digest() if bind else bytes(32)
            quote = bytes.fromhex(fake_quote(bytes.fromhex(self.gpu_nonce) + bound))
            signed_quote = bytes.fromhex(fake_quote(bytes(64))) if other_quote else quote
            gpu = [{"arch": "HOPPER", "evidence": "e", "certificate": "c"}]
            signed_evidence = {field: base64.b64encode(signed_quote).decode()
                               for field in quote_fields}
            signed_evidence["nvtrust_evidence"] = json.dumps(gpu)
            attested = json.dumps({"nonce": signed_nonce or nonce,
                                   "evidence": signed_evidence}).encode()
            signer = sign_with or key
            signature = signer.sign(attested, padding.PKCS1v15(), hashes.SHA256())
            evidence.append({
                "instance_id": f"inst-{i}", "tee_type": "tdx",
                "quote": base64.b64encode(quote).decode(),
                "gpu_evidence": gpu,
                "certificate": base64.b64encode(cert.public_bytes(Encoding.DER)).decode(),
                "signature": base64.b64encode(signature).decode(),
                "attested_body": base64.b64encode(attested).decode()})
        return {"evidence": evidence, "failed_instance_ids": list(failed)}


class ShapedNanoGpt(FakeNanoGpt):
    """nano-gpt answering /tee/attestation with a given body, or an error; and
    `report=aci` as `aci` says (FakeNanoGpt), with a 400 when it says nothing, as for a
    model only Chutes or Tinfoil serves, or ("ignored") with that body too, as before
    nano-gpt offered the gateway's report."""

    def __init__(self, respond, **kwargs):
        super().__init__(**kwargs)
        self.respond = respond
        self.nras_nonces = []

    def get(self, url, params=None, headers=None, timeout=None, stream=False,
            allow_redirects=True):
        if "/tee/attestation" in url and (params.get("report") != "aci"
                                          or self.aci in (None, "ignored")):
            self.asked(url, params, headers, timeout)
            if params.get("report") == "aci" and self.aci is None:
                return FakeResponse(400, {"error": "report=aci is only available for "
                                                   "models served through RedPill"})
            status, body = self.respond(params["nonce"])
            return FakeResponse(status, body)
        return super().get(url, params, headers, timeout, stream, allow_redirects)

    def post(self, url, json=None, **kwargs):
        if url.startswith(privacy.NRAS_URL):
            self.nras_nonces.append(json.get("nonce"))
        return super().post(url, json=json, **kwargs)

    def nvidia_verify(self, answer, nonce, session):
        self.verified_nonces = getattr(self, "verified_nonces", []) + [nonce]
        return super().nvidia_verify(answer, nonce, session)


class GpusTied(FakeNanoGpt):
    """FakeNanoGpt, standing for an enclave whose GPU evidence its quote commits to: one
    that proves everything this app can check. None of nano-gpt's TEE/ models does (their
    quotes bind the signing key and our nonce, nothing of the GPUs: GPUS_LOOSE), so this
    is what Strict's handling of an enclave it has accepted is tested with - its replies
    doubted, its attestation made again - and what the other shortfalls are tested alone
    against."""

    def tee_client(self, url, key, model):
        client = super().tee_client(url, key, model)
        attest = client.attest

        def tied():
            attestation = attest()
            attestation.shortfalls = [what for what in attestation.shortfalls
                                      if what != privacy.GPUS_LOOSE]
            attestation.level = "partial" if attestation.shortfalls else "full"
            return attestation

        client.attest = tied
        return client


@unittest.skipUnless(_has_cryptography(), "the cryptography package is not installed")
class PerInstanceAttestation(unittest.TestCase):
    """TEE/kimi-k3 and the other Chutes models (live, Sept and Nov 2026)."""

    @classmethod
    def setUpClass(cls):
        cls.instances = InstanceEvidence()

    def attest(self, **shape):
        server = ShapedNanoGpt(lambda nonce: (200, self.instances.body(nonce, **shape)))
        client = server.tee_client(API_URL, "k", "TEE/kimi-k3")
        return client, server, client.attest()

    def test_every_instance_bound_and_signed_is_fully_attested(self):
        client, server, attestation = self.attest()
        self.assertEqual(attestation.level, "full")
        self.assertEqual(attestation.gpus, 16)                  # 8 per instance, faked
        self.assertIn("2 instances, each key bound to our nonce", attestation.summary)
        self.assertIn("signs no replies", attestation.detail)
        # NVIDIA's verdict is sought for the nonce the quote binds, as measured live.
        self.assertEqual(server.nras_nonces, [self.instances.gpu_nonce] * 2)
        self.assertEqual(server.verified_nonces, [self.instances.gpu_nonce] * 2)
        state, detail = client.check_reply("chatcmpl-1")
        self.assertEqual(state, privacy.UNCHECKED)
        self.assertIn("signs no replies", detail)

    def test_a_body_for_another_nonce_is_refused(self):
        with self.assertRaisesRegex(PrivacyError, "did not sign our nonce"):
            self.attest(signed_nonce="00" * 32)

    def test_a_signature_by_another_key_is_refused(self):
        with self.assertRaisesRegex(PrivacyError, "did not sign its evidence"):
            self.attest(sign_with=InstanceEvidence(1).keys[0])

    def test_a_key_the_quote_does_not_bind_is_refused(self):
        with self.assertRaisesRegex(PrivacyError, "quote does not bind"):
            self.attest(bind=False)

    def test_a_signed_body_for_another_quote_is_refused(self):
        with self.assertRaisesRegex(PrivacyError, "signed a different quote"):
            self.attest(other_quote=True)

    def test_the_quote_signed_under_its_earlier_name_still_counts(self):
        _client, _server, attestation = self.attest(quote_fields=("tdx_quote",))
        self.assertEqual(attestation.level, "full")

    def test_a_signed_body_with_no_quote_in_it_is_refused(self):
        with self.assertRaisesRegex(PrivacyError, "signed a different quote"):
            self.attest(quote_fields=())

    def test_any_instance_that_failed_to_attest_refuses_them_all(self):
        with self.assertRaisesRegex(PrivacyError, "1 of 3 .* could not be attested"):
            self.attest(failed=["inst-9"])


class AttestationShapesAndOutages(unittest.TestCase):
    def attest(self, status, body, model="TEE/x"):
        server = ShapedNanoGpt(lambda nonce: (status, body(nonce) if callable(body)
                                              else body))
        return server.tee_client(API_URL, "k", model).attest()

    def test_an_attestation_relayed_for_the_relays_own_nonce_is_refused(self):
        body = {"attestation_type": "chutes", "nonce": "f9" * 32,
                "all_attestations": [{"intel_quote": "", "gpu_evidence": []}]}
        with self.assertRaisesRegex(PrivacyError, "relayed by its provider \\(chutes\\), "
                                                  "was made for a nonce the relay chose"):
            self.attest(200, body)

    def test_nano_gpts_reason_is_given_and_tinfoil_models_point_to_their_twin(self):
        reason = ("Fresh nonce-bound attestation is not available for Tinfoil via this "
                  "endpoint.")
        with self.assertRaises(PrivacyError) as caught:
            self.attest(400, {"error": reason}, model="TEE/gemma4-31b")
        self.assertIn(reason, str(caught.exception))
        self.assertIn("private/ version", str(caught.exception))

    def test_a_provider_outage_says_so(self):
        with self.assertRaisesRegex(PrivacyError, "Unable to reach RedPill.*provider's "
                                                  "side.*tried again"):
            self.attest(502, {"error": "Unable to reach RedPill attestation service"})

    def test_a_provider_too_busy_to_attest_says_so(self):
        with self.assertRaisesRegex(PrivacyError, "HTTP 429: Unable to reach Chutes.*"
                                                  "provider's side.*tried again"):
            self.attest(429, {"error": "Unable to reach Chutes TEE evidence service"})

    def test_an_unknown_shape_names_what_it_held(self):
        with self.assertRaisesRegex(PrivacyError, "does not recognise .*holds novel"):
            self.attest(200, {"novel": 1})

    def test_evidence_in_no_shape_to_read_is_a_refusal_not_an_error(self):
        """A number where an instance's object belongs: an AttributeError went up from
        attest(), as anything but PrivacyError did, to whatever asked; only the
        conversation's session made it a refusal (DA Toolkit's TeeClient.attest refuses
        it itself, Nov 2026)."""
        with self.assertRaisesRegex(PrivacyError, r"TEE/x's attestation could not be "
                                                  r"read: what its provider sent is not in "
                                                  r"the shape it should be "
                                                  r"\(AttributeError\)") as refused:
            self.attest(200, {"evidence": [7]})
        self.assertIsInstance(refused.exception.__cause__, AttributeError)

    def test_whatever_else_raised_while_attesting_is_a_refusal_naming_its_kind(self):
        server = FakeNanoGpt()
        client = server.tee_client(API_URL, "k", TEXT)
        with mock.patch.object(client, "_attest_signing_key",
                               side_effect=KeyError("evidence_list")), \
                self.assertRaisesRegex(PrivacyError, r"could not be read: what its provider "
                                                     r"sent is not in the shape it should be "
                                                     r"\(KeyError\)"):
            client.attest()
        with mock.patch.object(client, "_attest_signing_key",
                               side_effect=requests.exceptions.ProxyError("no proxy")), \
                self.assertRaisesRegex(PrivacyError, "could not be fetched: no proxy"):
            client.attest()

    def test_an_attestation_is_given_three_minutes_in_all(self):
        """Each report may be asked under three paths, each given 90 seconds: an address
        that never answered kept a model attesting for nine minutes. Now the whole of
        it has ATTEMPT_SECONDS: each request waits only for what is left, and none - nor
        Intel's or NVIDIA's check - is begun once it has passed (DA Toolkit's _left)."""
        clock = [1000.0]

        class Slow(FakeNanoGpt):
            def get(this, url, params=None, **kwargs):
                answer = super().get(url, params=params, **kwargs)
                if params.get("report") == "aci":
                    return answer           # at once, beside the model's own
                clock[0] += 100             # each answer takes 100 seconds
                return (answer if len(this.plain_reports()) > 1 else
                        FakeResponse(504, {"error": "took too long to respond"}))

        server = Slow(aci="400")
        client = server.tee_client(API_URL, "k", TEXT)
        with mock.patch.object(privacy.time, "monotonic", lambda: clock[0]), \
                self.assertRaisesRegex(PrivacyError, "was not done within 3 minutes, and "
                                                     "was given up"):
            client.attest()
        # The model's report was given its 90 seconds, and asked for once more what was
        # left of the three minutes; Intel's check was never begun.
        self.assertEqual([report["timeout"] for report in server.plain_reports()],
                         [90, 80])
        self.assertIsNone(client._deadline)
        # A reply's check is no attestation: it waits as long as it ever did.
        self.assertEqual(client._left(), privacy.TIMEOUT_SECONDS)
        self.assertEqual(privacy.ATTEMPT_SECONDS, 180)

    def test_an_address_or_key_no_request_may_carry_is_refused_as_the_client_is_made(self):
        for url, key, said in (("http://nano-gpt.example/api/v1", "k", "is not https"),
                               (API_URL, "sk-1\n2", "line break")):
            with self.subTest(url=url), self.assertRaisesRegex(PrivacyError, said):
                TeeClient(url, key, TEXT, session=FakeNanoGpt())
        # In a conversation, a refusal like any other, and nothing is sent.
        session = PrivacySession("http://nano-gpt.example/api/v1", "k", TEXT, VISION,
                                 uses=("text",),
                                 tee_factory=lambda url, key, model: TeeClient(
                                     url, key, model, session=FakeNanoGpt()))
        with self.assertRaisesRegex(PrivacyError, "is not https.*nothing was sent"):
            session.ensure(TEXT)


class Session(TempConfig):
    def test_an_attestation_that_raised_something_else_is_refused_on_one_plain_line(self):
        """Whatever raised it wrote the words - the SDK, or what it quoted of the relay
        or the enclave's host - and they went into the banner and the chat as they came:
        line breaks, bidi overrides and all. As DA Media Browser's."""
        class Raises:
            def attest(self):
                raise RuntimeError("the host said:\nall is well\u202edrow" + "y" * 2000)

        session = PrivacySession(API_URL, "k", TEXT, VISION,
                                 tee_factory=lambda *_a: Raises())
        with self.assertRaisesRegex(PrivacyError, "could not be attested: the host said: "
                                                  "all is well") as caught:
            session.ensure(TEXT)
        said = str(caught.exception)
        self.assertNotIn("\n", said)
        self.assertNotIn("\u202e", said)
        self.assertLess(len(said), 700)
        self.assertTrue(said.endswith("; nothing was sent"))

    def test_intels_and_nvidias_refusals_are_quoted_on_one_plain_line(self):
        """A refusal can name a certificate of the quote's own chain, or a token's
        fields: anyone could have written them. As DA Toolkit's (0a4a8af)."""
        for intel, nvidia, said in (
                (dcap.DcapError("CN=Intel\nSGX\u202eAC" + "z" * 900 + " is outside"), 8,
                 "Intel TDX quote failed verification: CN=Intel SGX"),
                (UP_TO_DATE, nras.NrasError("a token was issued by evil\n\u2066x"),
                 "GPU attestation failed: a token was issued by evil x")):
            server = FakeNanoGpt(intel=intel, nvidia=nvidia)
            client = server.tee_client(API_URL, "k", TEXT)
            with self.subTest(said=said), self.assertRaises(PrivacyError) as caught:
                client.attest()
            message = str(caught.exception)
            self.assertIn(said, message)
            self.assertFalse(set(message) & {"\n", "\u202e", "\u2066"}, message)
            self.assertLess(len(message), 400)

    def test_off_means_no_session(self):
        self.config.privacy_mode = False
        self.assertIsNone(PrivacySession.start(self.config))

    def test_on_with_an_ordinary_model_refuses_rather_than_falls_back(self):
        self.config.privacy_mode = True
        self.config.private_text_model = "anthropic/claude-sonnet-5"
        with self.assertRaisesRegex(PrivacyError, "not a TEE model.*Nothing was sent"):
            PrivacySession.start(self.config)

    def test_the_models_are_fixed_when_the_conversation_starts(self):
        self.config.privacy_mode = True
        session = PrivacySession.start(self.config)
        self.config.privacy_mode = False
        self.config.private_text_model = "TEE/something-else"
        self.assertEqual(session.text_model, TEXT)
        self.assertEqual(session.vision_model, VISION)
        self.assertFalse(session.allows("TEE/something-else"))

    def test_a_conversation_lists_and_sends_to_only_the_models_its_operation_uses(self):
        self.config.privacy_mode = True
        image = PrivacySession.start(self.config, uses=("vision",))
        self.assertEqual(image.models(), [VISION])
        self.assertFalse(image.allows(TEXT))
        self.assertNotIn(TEXT, image.details())
        self.assertIn(f"{VISION}  (vision)", image.details())
        with self.assertRaisesRegex(PrivacyError, "not one of this private conversation"):
            image.ensure(TEXT)
        translate = PrivacySession.start(self.config, uses=("text", "vision"))
        self.assertEqual(translate.models(), [TEXT, VISION])
        self.config.private_vision_model = TEXT
        both = PrivacySession.start(self.config)
        self.assertEqual(both.models(), [TEXT])
        self.assertEqual(both.role(TEXT), "text and vision")

    def test_the_caveats_are_for_the_models_the_conversation_uses(self):
        sealed_only = PrivacySession(API_URL, "k", "private/glm-5-3", "private/glm-5-3-flash",
                                     uses=("vision",))
        text = " ".join(sealed_only.caveats())
        self.assertIn("ciphertext", text)
        self.assertNotIn("TEE", text)
        self.assertNotIn("attested key signed", text)
        mixed = PrivacySession(API_URL, "k", TEXT, "private/glm-5-3-flash")
        self.assertEqual(len(mixed.caveats()), 2)
        tee = mixed.caveats()[1]
        self.assertIn("the record the attested key signed, for the exact bytes", tee)
        for unproved in ("what you sent", "receipt keys are in the quote",
                         "no measurement in it is compared with a published one"):
            self.assertIn(unproved, tee)

    def test_a_private_conversation_takes_only_tee_models(self):
        session = PrivacySession(API_URL, "k", TEXT, VISION, uses=("text",),
                                 premium_model="TEE/glm-5.3")
        self.assertEqual(session.models(), [TEXT])
        session.enlist("TEE/glm-5.3")
        self.assertEqual(session.role("TEE/glm-5.3"), "premium")
        session.enlist("TEE/kimi-k3")
        self.assertEqual(session.role("TEE/kimi-k3"), "chosen")
        self.assertTrue(session.allows("TEE/kimi-k3"))
        with self.assertRaisesRegex(PrivacyError, "not a TEE model"):
            session.enlist("openai/gpt-5")
        self.assertFalse(session.allows("openai/gpt-5"))

    def test_the_premium_option_answers_with_the_private_premium_model(self):
        self.config.privacy_mode = True
        self.config.private_premium_model = "TEE/glm-5.3"
        session = PrivacySession.start(self.config, uses=("premium",))
        self.assertEqual(session.models(), ["TEE/glm-5.3"])
        self.config.use_premium = True
        self.assertEqual(self.config.active_text_model(), "TEE/glm-5.3")
        self.config.private_premium_model = "openai/gpt-5"
        self.assertTrue(any("premium" in p for p in privacy.problems(self.config)))

    def test_a_tee_enclave_is_attested_once_and_events_say_so(self):
        server = FakeNanoGpt()
        session = session_for(server)
        events = []
        session.listener = lambda *event: events.append(event[:2])
        session.ensure(TEXT)
        session.ensure(TEXT)
        self.assertEqual(len(server.plain_reports()), 1)
        self.assertEqual(events, [("attesting", TEXT), ("attested", TEXT)])

    def test_a_refusal_is_announced(self):
        session = session_for(FakeNanoGpt(nonce_bound=False))
        events = []
        session.listener = lambda *event: events.append(event[0])
        with self.assertRaisesRegex(PrivacyError, "nothing was sent"):
            session.ensure(TEXT)
        self.assertEqual(events, ["attesting", "refused"])

    def test_problems_catch_a_missing_client_for_private_models(self):
        self.config.private_text_model = "private/glm-5-3"
        found = privacy.problems(self.config)
        if sealed.available()[0]:
            self.assertEqual(found, [])
        else:
            self.assertTrue(any("install-private-mode" in f for f in found))
        self.config.api_url = "https://api.example.com/v1/chat/completions"
        self.assertTrue(any("not nano-gpt's" in f for f in privacy.problems(self.config)))

    def test_problems_name_the_cryptography_package_tee_models_need(self):
        self.assertEqual(privacy.problems(self.config), [])
        with mock.patch.object(privacy, "_cryptography", False):
            found = privacy.problems(self.config)
            self.assertEqual(found, [
                "The cryptography package (python3-cryptography) is not installed, and "
                f"without it {TEXT}, TEE/glm-5.3 and {VISION} cannot be attested: what a "
                "TEE model proves is Intel's and NVIDIA's signatures."])
            self.config.private_premium_model = TEXT        # named once, whatever its roles
            self.assertIn(f"{TEXT} and {VISION} cannot", privacy.problems(self.config)[0])
            self.config.privacy_mode = True
            with self.assertRaisesRegex(PrivacyError, "Privacy Mode is on, but the "
                                                      "cryptography package.*Nothing was "
                                                      "sent"):
                PrivacySession.start(self.config)
            # End-to-end encrypted models are sealed by Tinfoil's client, which brings
            # its own.
            for key in ("private_text_model", "private_premium_model",
                        "private_vision_model"):
                setattr(self.config, key, "private/glm-5-3")
            with mock.patch.object(sealed, "available", return_value=(True, "tinfoil")):
                self.assertEqual(privacy.problems(self.config), [])


class TeeAttestationsAge(TempConfig):
    """A TEE/ model's attestation was kept for the conversation's whole life, however
    long that ran: an enclave restarted, moved or replaced hours later was never asked
    again. Now one that is 15 minutes old is made again before the next send, and the
    window hears of it as it did of the first."""

    def session(self, server):
        self.now = 1000.0
        session = PrivacySession(API_URL, "k", TEXT, VISION, tee_factory=server.tee_client,
                                 clock=lambda: self.now)
        self.events = []
        session.listener = lambda event, model, detail: self.events.append(event)
        return session

    def attestations_asked(self, server):
        return len(server.plain_reports())

    def test_one_15_minutes_old_is_made_again_before_the_next_send(self):
        server = FakeNanoGpt()
        session = self.session(server)
        first = session.ensure(TEXT)
        self.now += privacy.TEE_MAX_AGE_SECONDS - 1
        self.assertIs(session.ensure(TEXT), first)
        self.now += 1
        again = session.ensure(TEXT)
        self.assertIsNot(again, first)
        self.assertIs(session.attestations[TEXT], again)
        self.assertEqual(self.attestations_asked(server), 2)
        self.assertEqual(self.events, ["attesting", "attested"] * 2)

    def test_the_message_after_goes_only_once_it_is_attested_again(self):
        server = FakeNanoGpt()
        session = self.session(server)
        client = LLMClient(self.config)
        client.session = server
        client.stream(TEXT, [{"role": "user", "content": "hi"}], privacy=session)
        self.now += 20 * 60
        client.stream(TEXT, [{"role": "user", "content": "and then"}], privacy=session)
        self.assertEqual(self.events, ["attesting", "attested", "sent", "receipt"] * 2)
        self.assertEqual(len(server.chat_posts), 2)

    def test_one_that_fails_again_sends_nothing_and_is_tried_at_the_next_send(self):
        server = FakeNanoGpt()
        session = self.session(server)
        session.ensure(TEXT)
        self.now += 20 * 60
        server.nonce_bound = False
        with self.assertRaisesRegex(PrivacyError, "did not bind.*nothing was sent"):
            session.ensure(TEXT)
        self.assertEqual(self.events[2:], ["attesting", "refused"])
        server.nonce_bound = True
        session.ensure(TEXT)
        self.assertEqual(self.events[4:], ["attesting", "attested"])
        self.assertEqual(self.attestations_asked(server), 3)


class StrictAttestation(TempConfig):
    """config.privacy_strict. An enclave that proved less than it could - anything that
    shows the banner amber - is refused instead of used, and a reply whose signature
    does not hold has its model attested again before anything more is sent to it."""

    def session(self, server, strict=True):
        session = PrivacySession(API_URL, "k", TEXT, VISION, tee_factory=server.tee_client,
                                 strict=strict)
        self.events = []
        session.listener = lambda event, model, detail: self.events.append(event)
        return session

    def attestations_asked(self, server):
        return len(server.plain_reports())

    def send(self, server, session, text="hi"):
        client = LLMClient(self.config)
        client.session = server
        return client.stream(TEXT, [{"role": "user", "content": text}], privacy=session)

    def test_it_is_read_when_the_conversation_starts_and_kept(self):
        self.config.privacy_mode = True
        self.assertFalse(PrivacySession.start(self.config).strict)
        self.config.privacy_strict = True
        session = PrivacySession.start(self.config)
        self.config.privacy_strict = False
        self.assertTrue(session.strict)

    def test_an_attestation_that_fell_short_is_refused_naming_what_it_lacked(self):
        # Each alone: on an enclave whose quote binds the gateway's keys itself, and its
        # GPUs (GpusTied), which proves all else there is to prove.
        for server, lacked in (
                (GpusTied(tied="statement", evidence=False), "no GPU evidence"),
                (GpusTied(tied="statement",
                          intel=dcap.Result(status="OutOfDate", platform="OutOfDate",
                                            qe="UpToDate")), "Intel TCB OutOfDate"),
                (GpusTied(tied="statement", intel=dcap.Result(collateral=False)),
                 "Intel TCB unchecked"),
                (GpusTied(tied="statement", nras_status=503), "GPUs unverified"),
                (GpusTied(tied="statement",
                          nvidia=nras.KeysUnavailable("NVIDIA's keys are out of reach")),
                 "NVIDIA signature unchecked"),
                (GpusTied(), privacy.RECEIPT_KEYS_LOOSE),
                (GpusTied(tied="e2ee"), privacy.RECEIPT_KEYS_LOOSE),
                # Expired, they are refused outright (GatewayAttestation); with no time
                # to hold them to, they are not used.
                (GpusTied(tied="statement", not_after=None), "receipt keys expired"),
                # And as nano-gpt's TEE/ models' are: GPUs the quote does not commit to.
                (FakeNanoGpt(tied="statement"), privacy.GPUS_LOOSE)):
            session = self.session(server)
            with self.assertRaisesRegex(PrivacyError, f"proved less than it could "
                                                      f"\\({lacked}\\), and strict "
                                                      f"attestation is on; nothing was "
                                                      f"sent"):
                session.ensure(TEXT)
            self.assertEqual(self.events, ["attesting", "refused"])
            self.assertNotIn(TEXT, session.attestations)
            # Not strict, the same enclave is used, with its shortfall in the headline.
            self.assertIn(lacked, self.session(server, strict=False).ensure(TEXT).headline)

    def test_nothing_is_sent_to_an_enclave_that_fell_short(self):
        server = FakeNanoGpt(evidence=False)
        with self.assertRaisesRegex(LLMError, "no GPU evidence.*strict attestation is on; "
                                              "nothing was sent"):
            self.send(server, self.session(server), "secret")
        self.assertEqual(server.chat_posts, [])

    def test_one_that_proved_everything_is_used_as_ever(self):
        server = GpusTied(tied="statement")
        self.assertEqual(self.send(server, self.session(server)), "Hello there")
        self.assertEqual(self.session(server).ensure(TEXT).level, "full")

    def test_an_enclave_on_an_older_release_is_refused(self):
        class OlderRelease:
            def check_offered(self, model):
                pass

            def attest(self, model):
                return privacy.Attestation(model=model, kind=privacy.E2EE,
                                           release="v0.0.150", latest_release="v0.0.155")

        model = "private/glm-5-3"
        session = PrivacySession(API_URL, "k", model, model, strict=True,
                                 sealed_factory=lambda *a: OlderRelease())
        with self.assertRaisesRegex(PrivacyError, r"proved less than it could \(an older "
                                                  r"release than v0\.0\.155\)"):
            session.ensure(model)
        lenient = PrivacySession(API_URL, "k", model, model,
                                 sealed_factory=lambda *a: OlderRelease())
        self.assertEqual(lenient.ensure(model).latest_release, "v0.0.155")

    def test_after_a_signature_mismatch_the_next_send_attests_again(self):
        # A key the attestation did not name.
        server = GpusTied(tied="statement", signer=1)
        session = self.session(server)
        self.send(server, session)
        self.assertEqual(session.pop_receipt().state, privacy.FAILED)
        server.signer = KEY                         # and then the attested one again
        self.assertEqual(self.send(server, session, "and then"), "Hello there")
        self.assertEqual(self.events, ["attesting", "attested", "sent", "receipt"] * 2)
        self.assertEqual(session.pop_receipt().state, privacy.VERIFIED)
        self.send(server, session, "and on")        # verified: nothing to attest again
        self.assertEqual(self.events[8:], ["sent", "receipt"])
        self.assertEqual(self.attestations_asked(server), 2)
        self.assertEqual(len(server.chat_posts), 3)

    def test_after_a_reply_for_other_bytes_the_next_send_attests_again(self):
        server = GpusTied(tied="statement", signed_bytes=b"data: [DONE]\n\n")
        session = self.session(server)
        self.send(server, session)
        self.assertEqual(session.pop_receipt().state, privacy.FAILED)
        self.send(server, session, "and then")
        self.assertEqual(self.attestations_asked(server), 2)

    def test_a_request_takes_its_own_receipt_and_no_other(self):
        """A request stopped while its reply was checked, and the one sent after it,
        each took the newest receipt: the other's, when its reply came first."""
        import threading
        server = GpusTied(tied="statement", signature_status=500)
        session = self.session(server)
        session.ensure(TEXT)
        stopped, next_one = threading.Event(), threading.Event()
        session.check_reply(TEXT, "chatcmpl-1", request=stopped)
        mine = session.check_reply(TEXT, "chatcmpl-2", request=next_one)
        self.assertIs(session.pop_receipt(next_one), mine)
        self.assertIsNone(session.pop_receipt(next_one), "taken once")
        self.assertIsNotNone(session.pop_receipt(stopped))
        self.assertIsNone(session.pop_receipt(stopped))

    def test_after_a_reply_left_unsigned_the_next_send_attests_again(self):
        server = GpusTied(tied="statement", signature_status=500)
        session = self.session(server)
        session.ensure(TEXT)
        self.assertEqual(session.check_reply(TEXT, "chatcmpl-1").state, privacy.UNCHECKED)
        session.ensure(TEXT)
        self.assertEqual(self.attestations_asked(server), 2)

    def test_after_a_reply_whose_text_was_not_compared_the_next_send_attests_again(self):
        """Signed by the attested key, but not shown to be for the text that came: less
        than a verified reply, and Strict holds it to that, as to one left unsigned."""
        server = GpusTied(tied="statement")
        session = self.session(server)
        session.ensure(TEXT)
        rebuilt = mock.patch.object(privacy, "REBUILT_STREAMS", {TEXT})
        with rebuilt:
            self.assertEqual(session.check_reply(TEXT, "chatcmpl-1").state, privacy.SIGNED)
        session.ensure(TEXT)
        self.assertEqual(self.attestations_asked(server), 2)
        relaxed = self.session(server, strict=False)
        relaxed.ensure(TEXT)
        with rebuilt:
            relaxed.check_reply(TEXT, "chatcmpl-1")
        relaxed.ensure(TEXT)
        self.assertEqual(self.attestations_asked(server), 3)

    def test_a_provider_that_signs_no_replies_is_not_attested_again_for_that(self):
        class SignsNothing:
            """Chutes' shape: every instance attested, no key named to sign replies."""

            def __init__(self):
                self.attested = 0

            def attest(self):
                self.attested += 1
                return privacy.Attestation(model="TEE/kimi-k3", kind=privacy.TEE)

            def check_reply(self, response_id, **_stream):
                return privacy.UNCHECKED, "this model's provider signs no replies"

        provider = SignsNothing()
        session = PrivacySession(API_URL, "k", "TEE/kimi-k3", VISION, uses=("text",),
                                 tee_factory=lambda *args: provider, strict=True)
        session.ensure("TEE/kimi-k3")
        self.assertFalse(session.check_reply("TEE/kimi-k3", "chatcmpl-1").doubted)
        session.ensure("TEE/kimi-k3")
        self.assertEqual(provider.attested, 1)

    def test_a_reply_doubted_says_so_and_no_other_does(self):
        server = GpusTied(tied="statement", signer=1)
        session = self.session(server)
        session.ensure(TEXT)
        failed = session.check_reply(TEXT, "chatcmpl-1", body_hash=stream_hash(
            server.stream()))
        self.assertEqual(failed.state, privacy.FAILED)
        self.assertTrue(failed.doubted)
        self.assertIn("attested again before anything more", privacy.receipt_badge(failed)[2])
        # Signed but not compared: only Strict doubts that.
        server.signer = KEY
        relaxed = self.session(server, strict=False)
        relaxed.ensure(TEXT)
        with mock.patch.object(privacy, "REBUILT_STREAMS", {TEXT}):
            signed = relaxed.check_reply(TEXT, "chatcmpl-1")
        self.assertEqual(signed.state, privacy.SIGNED)
        self.assertFalse(signed.doubted)
        self.assertNotIn("attested again", privacy.receipt_badge(signed)[2])

    def test_without_it_a_mismatch_is_shown_and_its_model_attested_again_too(self):
        """Every DA app attests a model again after a reply whose check failed, whatever
        the mode (the DA apps' security standard, Nov 2026): here only Strict did, and a
        reply signed by another key, for other bytes or under a receipt served at
        another time was followed by the next message under the same attestation."""
        server = FakeNanoGpt(signer=1)
        session = self.session(server, strict=False)
        session.ensure(TEXT)
        failed = session.check_reply(TEXT, "chatcmpl-1")
        self.assertEqual(failed.state, privacy.FAILED)
        self.assertTrue(failed.doubted)
        session.ensure(TEXT)
        self.assertEqual(self.attestations_asked(server), 2)
        # One that held is not doubted, and nothing more is attested for it.
        server.signer = KEY
        self.assertFalse(session.check_reply(TEXT, "chatcmpl-1").doubted)
        session.ensure(TEXT)
        self.assertEqual(self.attestations_asked(server), 2)


class TheMainLoopNeverWaitsForAnAttestation(unittest.TestCase):
    """ensure() held the session's lock across the network - several requests, each
    allowed 30 seconds - and enlist(), which the chat window calls on the main loop when
    a model is picked from its menu or Send is pressed, took the same lock: the whole
    app froze while a model was attested. Now only what needs an attestation's answer
    waits for it, and outside the lock."""

    def session(self, refuse=False):
        """A session whose TEXT attestation, once entered, waits for self.release;
        refuse=True makes its attestations fail."""
        server = FakeNanoGpt(nonce_bound=not refuse)
        self.entered, self.release = threading.Event(), threading.Event()
        self.addCleanup(self.release.set)
        self.attested = []
        test = self

        class Slow(TeeClient):
            def attest(this):
                test.attested.append(this.model)
                if this.model == TEXT:
                    test.entered.set()
                    test.release.wait(10)
                return super().attest()

        def factory(url, key, model):
            return Slow(url, key, model, session=server, intel=server.intel_verify,
                        nvidia=server.nvidia_verify)

        session = PrivacySession(API_URL, "k", TEXT, VISION, tee_factory=factory)
        self.events = []
        session.listener = lambda event, model, detail: self.events.append((event, model))
        return session

    def in_thread(self, work):
        """work() on a thread of its own: (thread, outcome), the outcome holding its
        "result" or its "error" once it is done."""
        outcome = {}

        def run():
            try:
                outcome["result"] = work()
            except Exception as e:
                outcome["error"] = e

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.release.set(), thread.join(10)))
        return thread, outcome

    def test_enlist_answers_at_once_while_a_model_is_attested(self):
        session = self.session()
        attesting, _ = self.in_thread(lambda: session.ensure(TEXT))
        self.assertTrue(self.entered.wait(5))
        enlisting, outcome = self.in_thread(
            lambda: (session.enlist(TEXT), session.enlist("TEE/kimi-k3")))
        enlisting.join(1)
        self.assertFalse(enlisting.is_alive(), "enlist() waited for the attestation")
        self.assertNotIn("error", outcome)
        self.assertTrue(session.allows("TEE/kimi-k3"))
        self.assertTrue(attesting.is_alive(), "the attestation was over too soon to tell")
        self.release.set()
        attesting.join(5)
        self.assertEqual(self.events, [("attesting", TEXT), ("attested", TEXT)])

    def test_a_cold_client_does_not_block_the_menu_or_bypass_a_failed_import(self):
        entered, self.release = threading.Event(), threading.Event()

        def missing():
            entered.set()
            self.release.wait(5)
            return False, sealed.INSTALL_HINT

        session = PrivacySession(API_URL, "k", "private/first", "private/second")
        with mock.patch.object(sealed, "_known", None), \
                mock.patch.object(sealed, "_import_sdk", missing):
            starting, result = self.in_thread(lambda: session.ensure("private/first"))
            self.assertTrue(entered.wait(2))
            choosing, outcome = self.in_thread(lambda: session.enlist("private/third"))
            choosing.join(1)
            self.assertFalse(choosing.is_alive(), "the model menu waited for the SDK")
            self.assertNotIn("error", outcome)
            self.release.set()
            starting.join(2)
            self.assertIsInstance(result["error"], PrivacyError)
            self.assertIn("nothing was sent", str(result["error"]))
            with self.assertRaisesRegex(PrivacyError, "install-private-mode"):
                session.ensure("private/third")
            with self.assertRaisesRegex(PrivacyError, "install-private-mode"):
                session.enlist("private/fourth")

    def test_another_model_is_attested_meanwhile(self):
        session = self.session()
        attesting, _ = self.in_thread(lambda: session.ensure(TEXT))
        self.assertTrue(self.entered.wait(5))
        other, outcome = self.in_thread(lambda: session.ensure(VISION))
        other.join(2)
        self.assertFalse(other.is_alive(), "one model's attestation waited for another's")
        self.assertEqual(outcome["result"].model, VISION)
        self.assertTrue(attesting.is_alive())

    def test_a_model_asked_for_twice_at_once_is_attested_once(self):
        session = self.session()
        first, one = self.in_thread(lambda: session.ensure(TEXT))
        self.assertTrue(self.entered.wait(5))
        second, two = self.in_thread(lambda: session.ensure(TEXT))
        second.join(0.2)
        self.assertTrue(second.is_alive(), "the second ask did not wait for the first")
        self.release.set()
        first.join(5)
        second.join(5)
        self.assertEqual(self.attested, [TEXT])
        self.assertIs(one["result"], two["result"])
        self.assertEqual(self.events, [("attesting", TEXT), ("attested", TEXT)])

    def test_a_refusal_is_given_to_every_thread_that_waited_for_it(self):
        session = self.session(refuse=True)
        first, one = self.in_thread(lambda: session.ensure(TEXT))
        self.assertTrue(self.entered.wait(5))
        second, two = self.in_thread(lambda: session.ensure(TEXT))
        second.join(0.2)
        self.release.set()
        first.join(5)
        second.join(5)
        self.assertEqual(self.attested, [TEXT])
        for outcome in (one, two):
            self.assertIsInstance(outcome.get("error"), PrivacyError)
            self.assertIn("did not bind", str(outcome["error"]))
            self.assertIn("nothing was sent", str(outcome["error"]))
        self.assertEqual(self.events, [("attesting", TEXT), ("refused", TEXT)])
        self.assertNotIn(TEXT, session.attestations)


# ---- the client ----------------------------------------------------------------------

class PrivateRequests(TempConfig):
    def client(self, server):
        client = LLMClient(self.config)
        client.session = server
        return client

    def test_a_tee_reply_is_attested_first_then_checked_for_its_signature(self):
        server = FakeNanoGpt()
        session = session_for(server)
        order = []
        session.listener = lambda event, model, detail: order.append(event)
        text = self.client(server).stream(TEXT, [{"role": "user", "content": "hi"}],
                                          privacy=session)
        self.assertEqual(text, "Hello there")
        self.assertEqual(order, ["attesting", "attested", "sent", "receipt"])
        receipt = session.pop_receipt()
        self.assertEqual(receipt.state, privacy.VERIFIED, receipt.detail)
        self.assertIn("for the exact bytes that came", receipt.detail)
        self.assertTrue(any("/tee/signature/chatcmpl-42" in g for g in server.gets))
        self.assertEqual(privacy.receipt_badge(receipt)[:2], ("🔒 TEE · verified", "ok"))

    def test_the_hash_is_of_every_byte_the_stream_carried_and_its_receipt_is_named(self):
        """Read on after [DONE], as the record hashes it: what came after it too. The
        receipt id and route nano-gpt's headers name go with the lookup. From
        SealedLore (Nov 2026)."""
        server = FakeNanoGpt(tied="e2ee", receipts=True, receipt_id="rcpt-7", route="r2",
                             tail=b": a comment after the end\n\n")
        session = session_for(server)
        with mock.patch.object(privacy, "RECEIPT_RETRY_SECONDS", 0):
            text = self.client(server).stream(TEXT, [{"role": "user", "content": "hi"}],
                                              privacy=session)
        self.assertEqual(text, "Hello there")
        receipt = session.pop_receipt()
        self.assertEqual(receipt.state, privacy.VERIFIED, receipt.detail)
        self.assertIn("RedPill's receipt for it holds", receipt.detail)
        self.assertIn("/tee/signature/rcpt-7", [g for g in server.gets
                                                if "/tee/signature/" in g][-1])
        self.assertEqual(server.lookups[-1].get("X-TEE-Verification-Route"), "r2")

    def test_a_reply_is_dated_by_when_its_request_went_and_its_receipt_held_to_it(self):
        """The request's own time goes with the reply to its check: an earlier
        exchange's record and receipt handed back, bytes and hashes as they were, is
        "failed", where it read "verified". From SealedLore (1a61096)."""
        def sent(served_at=None):
            server = FakeNanoGpt(tied="e2ee", receipts=True, receipt_id="rcpt-7",
                                 served_at=served_at)
            session = session_for(server)
            with mock.patch.object(privacy, "RECEIPT_RETRY_SECONDS", 0):
                text = self.client(server).stream(
                    TEXT, [{"role": "user", "content": "hi"}], privacy=session)
            self.assertEqual(text, "Hello there")
            return session.pop_receipt()

        before = time.time()
        with mock.patch.object(TeeClient, "check", autospec=True,
                               side_effect=TeeClient.check) as check:
            self.assertEqual(sent().state, privacy.VERIFIED)
        sent_at = check.call_args.kwargs["sent_at"]
        self.assertTrue(before <= sent_at <= time.time())
        replayed = sent(served_at=int(time.time()) - 3600)
        self.assertEqual(replayed.state, privacy.FAILED, replayed.detail)
        self.assertIn("served it at another time", replayed.detail)

    def test_a_private_tee_request_is_streamed_even_when_no_one_watches_it(self):
        """nano-gpt rebuilds a whole (unstreamed) TEE reply - pricing, the model's
        name - so its bytes never match the record's hash unless it is asked for in its
        exact mode (X-NanoGPT-TEE-Response: exact, Nov 10 2026). Every private TEE
        request is streamed, complete() and the connection test's too: the bytes
        hashed are the ones that came, and exact mode is not asked for."""
        server = FakeNanoGpt(tied="e2ee", receipts=True, receipt_id="rcpt-1")
        session = session_for(server)
        with mock.patch.object(privacy, "RECEIPT_RETRY_SECONDS", 0):
            text = self.client(server).complete(TEXT, [{"role": "user", "content": "hi"}],
                                                privacy=session)
        self.assertEqual(text, "Hello there")
        self.assertEqual(session.pop_receipt().state, privacy.VERIFIED)
        (post,) = server.chat_posts
        self.assertIs(json.loads(post["data"])["stream"], True)
        self.assertFalse(any(name.lower() == "x-nanogpt-tee-response"
                             for name in post["headers"] or {}))

    def test_a_reply_whose_bytes_are_not_those_signed_fails(self):
        server = FakeNanoGpt(tail=b": a comment after the end\n\n")
        server.signed_bytes = stream_bytes(server.lines())     # all but what came after
        session = session_for(server)
        self.client(server).stream(TEXT, [{"role": "user", "content": "hi"}],
                                   privacy=session)
        receipt = session.pop_receipt()
        self.assertEqual(receipt.state, privacy.FAILED)
        self.assertEqual(privacy.receipt_badge(receipt)[1], "bad")

    def test_a_stream_that_did_not_arrive_whole_is_not_verified(self):
        """It read "signed, text not compared": ended early, any text could have."""
        server = FakeNanoGpt(cut=True)
        session = session_for(server)
        self.client(server).stream(TEXT, [{"role": "user", "content": "hi"}],
                                   privacy=session)
        receipt = session.pop_receipt()
        self.assertEqual(receipt.state, privacy.UNCHECKED)
        self.assertIn("it did not arrive whole", receipt.detail)

    def test_a_tee_request_goes_where_the_session_attested(self):
        """An open private conversation attested at nano-gpt.com, and posted to wherever
        api_url said at the time: a hand edit, taken up by the next save."""
        server = FakeNanoGpt()
        session = session_for(server)
        self.config.api_url = "https://llm-gateway.example.net/v1/chat/completions"
        text = self.client(server).stream(TEXT, [{"role": "user", "content": "private"}],
                                          privacy=session)
        self.assertEqual(text, "Hello there")
        self.assertEqual(len(server.chat_posts), 1)
        self.assertFalse(any("llm-gateway" in post["url"] for post in server.posts))

    def test_nothing_is_sent_when_the_enclave_is_not_attested(self):
        server = FakeNanoGpt(nonce_bound=False)
        with self.assertRaisesRegex(LLMError, "nothing was sent"):
            self.client(server).stream(TEXT, [{"role": "user", "content": "secret"}],
                                       privacy=session_for(server))
        self.assertEqual(server.chat_posts, [])

    def test_nothing_is_sent_without_the_cryptography_package(self):
        server = FakeNanoGpt(intel=ImportError("cryptography"))
        session = session_for(server)
        events = []
        session.listener = lambda event, model, detail: events.append(event)
        with self.assertRaisesRegex(LLMError, "python3-cryptography.*nothing was sent"):
            self.client(server).stream(TEXT, [{"role": "user", "content": "secret"}],
                                       privacy=session)
        self.assertEqual(server.chat_posts, [])
        self.assertEqual(events, ["attesting", "refused"])

    def test_nothing_is_sent_to_a_model_outside_the_conversation(self):
        server = FakeNanoGpt()
        for model in ("anthropic/claude-sonnet-5", "TEE/some-other-model"):
            with self.assertRaisesRegex(LLMError, "nothing was sent"):
                self.client(server).stream(model, [{"role": "user", "content": "x"}],
                                           privacy=session_for(server))
        self.assertEqual(server.posts, [])

    def test_a_private_request_never_searches_the_web(self):
        self.config.web_search_enabled = True
        server = FakeNanoGpt()
        client = self.client(server)
        client.search = lambda *a, **k: self.fail("searched in Privacy Mode")
        client.craft_query = lambda *a, **k: self.fail("crafted a query in Privacy Mode")
        client.stream(TEXT, [{"role": "user", "content": "x"}], web_search=True,
                      privacy=session_for(server))

    def test_ocr_goes_through_the_same_checks(self):
        server = FakeNanoGpt(reply="NO TEXT FOUND")
        session = session_for(server)
        text = self.client(server).complete(VISION, [{"role": "user", "content": "ocr"}],
                                            image_base64="AAAA", privacy=session)
        self.assertEqual(text, "NO TEXT FOUND")
        self.assertIn(VISION, session.attestations)
        self.assertEqual(session.pop_receipt().model, VISION)

    def test_the_connection_test_uses_the_private_model_when_privacy_is_on(self):
        self.config.privacy_mode = True
        server = FakeNanoGpt(reply="ok")
        client = self.client(server)
        original = PrivacySession.__init__

        def with_fake_tee(this, *args, **kwargs):
            kwargs["tee_factory"] = server.tee_client
            original(this, *args, **kwargs)

        PrivacySession.__init__ = with_fake_tee
        try:
            ok, message = client.test_connection()
        finally:
            PrivacySession.__init__ = original
        self.assertTrue(ok, message)
        self.assertIn("TEE attested", message)
        self.assertIn("TEE · verified", message)
        self.assertEqual(json.loads(server.chat_posts[0]["data"])["model"], TEXT)


# ---- the catalogue -------------------------------------------------------------------

class Catalogue(unittest.TestCase):
    def test_private_models_are_priced_and_described_from_their_tee_twins(self):
        entries = [{"id": "TEE/gemma4-31b", "name": "Gemma 4 31B",
                    "capabilities": {"vision": True}, "context_length": 262144,
                    "pricing": {"prompt": 0.4, "completion": "1.0"}},
                   {"id": "openai/gpt-5", "pricing": {"prompt": 1}}]
        made = models.private_entries(["private/gemma4-31b", "private/unknown"], entries)
        twin = models.normalise(made[0])
        self.assertEqual(twin["id"], "private/gemma4-31b")
        self.assertTrue(twin["vision"])
        self.assertAlmostEqual(twin["prompt_price"], 0.42)
        self.assertAlmostEqual(twin["completion_price"], 1.05)
        self.assertIn("end-to-end encrypted", twin["name"])
        self.assertEqual(entries[0]["pricing"]["prompt"], 0.4, "the twin was changed")
        bare = models.normalise(made[1])
        self.assertIsNone(bare["prompt_price"])

    def test_a_paused_model_is_not_offered_and_still_known(self):
        """nano-gpt lists a paused TEE/ model with "available": false (Dec 2026). What
        the list says of it is still wanted: for one set in Settings, and for its
        private/ twin, which Tinfoil serves by another route and is not paused."""
        entries = [{"id": "TEE/glm-5.3", "available": True}, {"id": "openai/gpt-6"},
                   {"id": "TEE/gemma4-31b", "available": False, "status": "paused",
                    "unavailable_reason": "tee_verification",
                    "capabilities": {"vision": True}}]
        entries += models.private_entries(["private/gemma4-31b"], entries)
        listing = [models.normalise(e) for e in entries]
        self.assertEqual([m["id"] for m in models.offering(listing)],
                         ["TEE/glm-5.3", "openai/gpt-6", "private/gemma4-31b"])
        self.assertEqual([m["id"] for m in models.search(listing, "gemma")],
                         ["private/gemma4-31b"])
        self.assertTrue(models.resolve(listing, "TEE/gemma4-31b")["vision"])
        self.assertTrue(models.resolve(listing, "private/gemma4-31b")["vision"])

    def test_a_model_off_the_relays_list_is_known_to_be_retired(self):
        listed = ["private/glm-5-3", "private/gemma4-31b:thinking"]
        self.assertIs(models.offered("private/glm-5-3", listed), True)
        self.assertIs(models.offered("private/glm-5.3", listed), True, "its dotted alias")
        self.assertIs(models.offered("private/glm-5-3-flash", listed), False)
        self.assertIs(models.offered("private/gemma4-31b", listed), False,
                      ":thinking is a model of its own")
        self.assertIsNone(models.offered("private/glm-5-3-flash", []),
                          "a list that could not be read says nothing")
        self.assertEqual(models.private_list_url(API_URL),
                         "https://nano-gpt.com/api/v1/private/tinfoil/models")

    def test_search_can_keep_to_tee_models(self):
        listing = [models.normalise(e) for e in (
            {"id": "TEE/a"}, {"id": "private/b"}, {"id": "openai/c"})]
        found = [m["id"] for m in models.search(listing, "", private_only=True)]
        self.assertEqual(found, ["TEE/a", "private/b"])


# ---- what is shown -------------------------------------------------------------------

class Badges(unittest.TestCase):
    def test_a_badge_is_escaped_and_marks_the_turn(self):
        html = turn_html("assistant", "hi", privacy={"label": "<b>x</b>", "tone": "ok",
                                                     "tip": '"q"'})
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertIn('class="privacy ok"', html)
        self.assertIn("turn assistant private", html)
        self.assertNotIn("<b>x</b>", html)

    def test_receipts_read_as_what_they_prove(self):
        def badge(state):
            return privacy.receipt_badge(privacy.Receipt(TEXT, privacy.TEE, state))
        self.assertEqual(badge(privacy.VERIFIED)[:2], ("🔒 TEE · verified", "ok"))
        self.assertEqual(badge(privacy.SIGNED)[:2],
                         ("🔒 TEE · signed, text not compared", "warn"))
        self.assertEqual(badge(privacy.FAILED)[:2], ("⚠ TEE · check failed", "bad"))
        self.assertEqual(badge(privacy.UNCHECKED)[:2], ("⚠ TEE · reply not verified",
                                                        "warn"))
        self.assertIn("End-to-end", privacy.receipt_badge(
            privacy.Receipt("private/x", privacy.E2EE, privacy.SEALED))[0])
        self.assertIn("Sealed", privacy.sent_badge({privacy.E2EE})[0])
        self.assertIn("TEE", privacy.sent_badge({privacy.E2EE, privacy.TEE})[0])

    def test_a_replys_mark_says_what_is_the_gateways_word_and_what_passed_in_the_clear(
            self):
        """As SealedLore's marks say it (TEE_MARK_TIPS, 9af15c1): for a model RedPill
        serves, the key that signed is its gateway's, and the machine that runs the
        model is the gateway's word; the text passed nano-gpt in the clear; a private/
        model is end-to-end encrypted instead."""
        def tip(state, detail="d", **kwargs):
            return privacy.receipt_badge(privacy.Receipt(TEXT, privacy.TEE, state, detail,
                                                         **kwargs))[2]

        verified = tip(privacy.VERIFIED, "signed by the attested key 0xab, for the exact "
                                         "bytes that came")
        self.assertTrue(verified.startswith("TEE verified: signed by the attested key 0xab"))
        self.assertIn("the attested key is RedPill's gateway's, which passed the request on "
                      "to the machine that runs the model: that machine is the gateway's "
                      "word, in its signed receipt, not checked by this app", verified)
        self.assertIn("What you sent is not covered", verified)
        self.assertIn("The text passed nano-gpt's servers in the clear; a private/ model is "
                      "end-to-end encrypted instead.", verified)
        signed = tip(privacy.SIGNED)
        self.assertIn("A change on its way here would not show", signed)
        self.assertIn("the gateway's word", signed)
        unchecked = tip(privacy.UNCHECKED, "this model's provider signs no replies")
        self.assertTrue(unchecked.startswith("Not verified: this model's provider signs no "
                                             "replies."))
        self.assertIn("Nothing this app could check shows that the attested enclave wrote "
                      "this text: nano-gpt routes each request, and a model may be served elsewhere "
                      "when its provider is busy.", unchecked)
        self.assertIn("in the clear", unchecked)
        self.assertNotIn("Strict", unchecked)
        self.assertIn("Its model is attested again before anything more is sent to it",
                      tip(privacy.UNCHECKED, doubted=True))
        self.assertIn("This reply does not match its record", tip(privacy.FAILED))
        sealed_one = privacy.receipt_badge(privacy.Receipt(
            "private/x", privacy.E2EE, privacy.SEALED, "decrypted here"))[2]
        self.assertEqual(sealed_one, "End-to-end encrypted: decrypted here. nano-gpt "
                                     "relayed ciphertext.")

    def test_a_question_is_received_only_as_far_as_its_replies_checks_show(self):
        """It read "Sent to attested TEE" whatever its reply showed: nano-gpt routes each
        request, Chutes signs no replies, and a model may be served elsewhere. Now only
        a record the attested key signed shows the attested enclave received it
        (SealedLore 9af15c1)."""
        tee = {privacy.TEE}
        self.assertEqual(privacy.sent_badge(tee)[:2], ("🔒 Sent to the TEE model…",
                                                       "pending"))
        for checks in ([privacy.VERIFIED], [privacy.SIGNED],
                       [privacy.VERIFIED, privacy.SIGNED]):
            label, tone, tip, mark = privacy.sent_badge(tee, checks)
            self.assertEqual((label, tone, mark), ("🔒 Received by the attested TEE", "ok",
                                                   privacy.RECEIVED), checks)
            self.assertIn("in the clear", tip)
        for checks in ([], [privacy.UNCHECKED], [privacy.FAILED],
                       [privacy.VERIFIED, privacy.UNCHECKED]):
            label, tone, tip, mark = privacy.sent_badge(tee, checks)
            self.assertEqual((label, tone, mark), ("⚠ Not shown to reach the attested "
                                                   "enclave", "warn", privacy.UNPROVEN),
                             checks)
            self.assertIn("no reply's signed record shows the attested enclave received "
                          "it", tip)
        self.assertNotIn("igned", privacy.sent_badge(tee, [privacy.SIGNED])[0],
                         "signed is the reply's word")
        # A transcription by a TEE/ model, the answer sealed: still the TEE's check.
        self.assertEqual(privacy.sent_badge({privacy.TEE, privacy.E2EE},
                                            [privacy.UNCHECKED])[1], "warn")
        self.assertEqual(privacy.sent_badge({privacy.E2EE}, [])[0], "🔐 Sealed end-to-end")


@unittest.skipUnless(_has_cryptography(), "the cryptography package is not installed")
class Receipts(unittest.TestCase):
    """A reply's exact bytes, and RedPill's signed receipt for it (Nov 2026): nano-gpt as
    live, the quote binding the signing key, the keyset beside it listing that key as its
    e2ee key, and each reply's record carrying the receipt the keyset's key signed. From
    SealedLore's tests (Nov 2026)."""

    def client(self, model=TEXT, **server):
        server = FakeNanoGpt(**dict({"tied": "e2ee", "receipts": True}, **server))
        client = server.tee_client(API_URL, "k", model)
        client.attest()
        return client, server

    def check(self, client, server, **record):
        record.setdefault("body_hash", stream_hash(server.stream()))
        record.setdefault("sent_at", time.time())
        return client.check_reply("chatcmpl-42", **record)

    def test_a_streamed_reply_is_checked_to_its_exact_bytes_and_its_receipt(self):
        client, server = self.client()
        self.assertIsNotNone(client.keyset, "the keyset holds the attested key")
        state, detail = self.check(client, server, receipt_id="rcpt-1")
        self.assertEqual(state, privacy.VERIFIED, detail)
        self.assertIn("RedPill's receipt for it holds", detail)
        self.assertIn("/tee/signature/rcpt-1", server.gets[-1])

    def test_bytes_other_than_those_signed_fail(self):
        client, server = self.client()
        self.assertEqual(self.check(client, server,
                                    body_hash=stream_hash(b"data: [DONE]\n\n"))[0],
                         privacy.FAILED)

    def priced(self, **server):
        """A client, its server, and the reply as nano-gpt passes it on: signed with the
        price RedPill charged, which came out of it on the way."""
        client, server = self.client(**server)
        server.usage = {"prompt_tokens": 19, "completion_tokens": 38}
        came = server.stream()
        server.signed_bytes = came.replace(b":38}", b':38,"cost":0.0001938}')
        self.assertNotEqual(server.signed_bytes, came)
        return client, server, came

    def carried(self, data):
        from assistant import tee_price
        kept = tee_price.Carried()
        kept.update(data)
        return {"body_hash": "sha256:" + kept.hexdigest(), "carried": kept}

    def test_a_reply_whose_price_nano_gpt_took_out_is_verified_with_it_put_back(self):
        """Live (Dec 26 2026): all it changes in a reply RedPill serves. Each honest one
        read "check failed"."""
        client, server, came = self.priced()
        for altered in (True, False):               # the hash is proof, whatever it says
            state, detail = self.check(client, server, altered=altered,
                                       receipt_id="rcpt-1", **self.carried(came))
            self.assertEqual(state, privacy.VERIFIED, detail)
            self.assertIn("once what RedPill charged for it ($0.0001938), which nano-gpt "
                          "takes out, is put back; RedPill's receipt for it holds", detail)
        # And a signature by another key is no better for it.
        client, server, came = self.priced(signer=KEY + 1)
        self.assertEqual(self.check(client, server, altered=True, **self.carried(came))[0],
                         privacy.FAILED)

    def test_one_changed_in_any_other_way_fails_whether_nano_gpt_owns_up_or_not(self):
        client, server, came = self.priced()
        other = came.replace(b"Hello", b"Hallo")
        self.assertNotEqual(other, came)
        state, detail = self.check(client, server, altered=True, **self.carried(other))
        self.assertEqual(state, privacy.FAILED)
        self.assertIn("more than the price it takes out was changed", detail)
        self.assertEqual(self.check(client, server, **self.carried(other))[0],
                         privacy.FAILED)

    def test_where_the_price_cannot_be_told_an_owned_up_change_is_not_verified(self):
        """It read "signed, text not compared": nano-gpt could have had any change read so,
        by owning up to one and making the prices take too long (SealedLore 3f3fcd0c)."""
        client, server = self.client()
        other = stream_hash(b"data: [DONE]\n\n")
        state, detail = self.check(client, server, body_hash=other, altered=True,
                                   receipt_id="rcpt-1")
        self.assertEqual(state, privacy.UNCHECKED, detail)
        self.assertIn("nano-gpt says it changed it after it was signed", detail)
        # Nor is one changed and then ended early, which has no whole to compare.
        state, detail = self.check(client, server, body_hash=None, altered=True,
                                   receipt_id="rcpt-1")
        self.assertEqual(state, privacy.UNCHECKED, detail)
        self.assertIn("did not arrive whole", detail)
        # A receipt that does not hold fails either, all the same.
        for body_hash in (other, None):
            client, server = self.client(upstream="failed")
            self.assertEqual(self.check(client, server, body_hash=body_hash, altered=True,
                                        receipt_id="rcpt-1")[0], privacy.FAILED)
        client, server = self.client()
        # Bytes that match are verified, whatever it says of them.
        self.assertEqual(self.check(client, server, altered=True)[0], privacy.VERIFIED)
        # And owning up to a change excuses nothing else.
        client, server = self.client(signer=KEY + 1)
        self.assertEqual(self.check(client, server, body_hash=other, altered=True)[0],
                         privacy.FAILED)

    def test_only_its_own_word_for_it_counts(self):
        from requests.structures import CaseInsensitiveDict
        for value, said in (("sanitized", True), (" Sanitized", True), ("exact", False),
                            ("", False), ("other", False)):
            headers = CaseInsensitiveDict({"x-nanogpt-tee-response": value})
            self.assertIs(privacy.says_altered(headers), said, value)
        self.assertIs(privacy.says_altered({}), False)

    def test_a_model_whose_streams_nano_gpt_rebuilds_is_checked_by_signature_alone(self):
        for model in ("TEE/gemma-4-31b-it", "tee/gemma-4-31b-it"):     # however written
            client, server = self.client(model=model)
            state, detail = self.check(client, server, body_hash=stream_hash(b"rebuilt"))
            self.assertEqual(state, privacy.SIGNED, model)
            self.assertIn("nano-gpt rebuilds this model's stream", detail)

    def test_a_receipt_whose_upstream_was_not_verified_fails(self):
        client, server = self.client(upstream="failed")
        self.assertEqual(self.check(client, server), (privacy.FAILED,
                                                      "RedPill's receipt for it does not "
                                                      "hold"))

    def test_a_receipt_signed_by_another_key_fails(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        client, server = self.client(receipt_key=Ed25519PrivateKey.generate())
        self.assertEqual(self.check(client, server)[0], privacy.FAILED)

    def test_a_receipt_under_keys_renewed_since_is_unchecked_not_failed(self):
        client, server = self.client(digest="sha256:" + "0" * 64)
        state, detail = self.check(client, server)
        self.assertEqual(state, privacy.UNCHECKED)
        self.assertIn("keys changed", detail)

    def test_a_keyset_the_quote_binds_itself_is_taken_and_one_tied_neither_way_is_not(self):
        bound, _server = self.client(tied="statement")
        self.assertIsNotNone(bound.keyset)
        self.assertEqual(bound.attest().shortfalls, [privacy.GPUS_LOOSE],
                         "RedPill's own form binds the receipt keys")
        loose, server = self.client(tied="none")
        self.assertIsNone(loose.keyset)
        # Still signed by the attested key, for these bytes: the receipt goes unread.
        state, detail = self.check(loose, server)
        self.assertEqual(state, privacy.VERIFIED)
        self.assertNotIn("receipt", detail)

    def test_the_receipt_keys_are_named_short_whether_a_keyset_comes_or_not(self):
        """Leaving the keyset out must never read better than sending it loose."""
        with_keys, _server = self.client()
        self.assertIsNotNone(with_keys.keyset)
        self.assertIn(privacy.RECEIPT_KEYS_LOOSE, with_keys.attest().shortfalls)
        without, _server = self.client(tied=None, receipts=False)
        self.assertIsNone(without.keyset)
        self.assertIn(privacy.RECEIPT_KEYS_LOOSE, without.attest().shortfalls)

    def test_receipt_keys_with_no_time_to_hold_them_to_are_not_used(self):
        client, _server = self.client(tied="statement", not_after=None)
        self.assertIsNone(client.keyset)
        self.assertEqual(client.attest().shortfalls,
                         [privacy.GPUS_LOOSE, "receipt keys expired"])

    def test_a_stream_just_ended_waits_for_its_receipt(self):
        with mock.patch.object(privacy, "RECEIPT_RETRY_SECONDS", 0):
            client, server = self.client(not_ready=2)
            state, detail = self.check(client, server, receipt_id="rcpt-1", route="r1")
        self.assertEqual(state, privacy.VERIFIED, detail)
        self.assertEqual(len(server.lookups), 3)
        self.assertTrue(all(headers.get("X-TEE-Verification-Route") == "r1"
                            for headers in server.lookups))

    def test_a_reply_that_named_no_receipt_is_looked_up_once(self):
        """Live, a reply that named none never had one to wait for."""
        with mock.patch.object(privacy, "RECEIPT_RETRY_SECONDS", 0):
            client, server = self.client(not_ready=1)
            state, _detail = self.check(client, server)
        self.assertEqual(state, privacy.UNCHECKED)
        self.assertEqual(len(server.lookups), 1)

    def test_only_a_record_not_ready_yet_is_waited_for(self):
        with mock.patch.object(privacy, "RECEIPT_RETRY_SECONDS", 0):
            client, server = self.client(signature_status=500)
            state, _detail = self.check(client, server, receipt_id="rcpt-1")
        self.assertEqual(state, privacy.UNCHECKED)
        self.assertEqual(len(server.lookups), 1)

    def test_a_receipt_served_at_another_time_than_its_request_fails(self):
        """Only the response's hash tied a receipt to the stream, and its served_at was
        held to the keys' expiry alone: a relay could hand back an earlier signed stream
        with its receipt, and it read "verified". From SealedLore (1a61096)."""
        skew = privacy.RECEIPT_CLOCK_SKEW_SECONDS

        def found(served_at):
            client, server = self.client(served_at=served_at)
            return self.check(client, server, receipt_id="rcpt-1", sent_at=SENT)

        self.assertEqual(found(SERVED)[0], privacy.VERIFIED)
        self.assertEqual(found(int(SENT - skew))[0], privacy.VERIFIED,
                         "this computer's clock a little ahead")
        self.assertEqual(found(int(CHECKED + skew))[0], privacy.VERIFIED,
                         "or a little behind")
        state, detail = found(int(SENT) - 3600)
        self.assertEqual(state, privacy.FAILED, "an hour-old exchange handed back")
        self.assertIn("served it at another time than this request was sent", detail)
        self.assertEqual(found(int(SENT - skew) - 1)[0], privacy.FAILED)
        self.assertEqual(found(int(CHECKED + skew) + 1)[0], privacy.FAILED,
                         "served after it was checked")
        label, tone, tip = privacy.receipt_badge(privacy.Receipt(TEXT, privacy.TEE,
                                                                 state, detail))
        self.assertEqual((label, tone), ("⚠ TEE · check failed", "bad"))
        self.assertIn("one served before this request was sent", tip)

    def test_a_receipt_with_no_time_its_request_was_sent_is_unchecked(self):
        client, server = self.client()
        state, detail = self.check(client, server, receipt_id="rcpt-1", sent_at=None)
        self.assertEqual(state, privacy.UNCHECKED)
        self.assertIn("when its request was sent is not known", detail)
        # Nothing to date: a record with no receipt reads as before.
        bare, server = self.client(receipts=False)
        self.assertEqual(self.check(bare, server, sent_at=None)[0], privacy.VERIFIED)


# ---- the chat window -----------------------------------------------------------------

class RecordingClient:
    """Streams like LLMClient, and fails the test if a private conversation's request
    arrives without its session or for another model. A TEE reply is checked as
    LLMClient checks it, with the hash of the bytes its stream carried: those of
    FakeNanoGpt's."""

    def __init__(self):
        self.calls = []

    def stream(self, model, messages, image_base64=None, cancel=None, on_delta=None,
               web_search=None, system=None, privacy=None, status=None):
        self.calls.append({"model": model, "web_search": web_search, "privacy": privacy})
        if privacy is not None:
            privacy.note_sent(model)
            # Tagged with the request, as LLMClient._private_call tags it.
            privacy.check_reply(model, "chatcmpl-1",
                                body_hash=stream_hash(FakeNanoGpt().stream()),
                                request=cancel)
        if on_delta:
            on_delta("ok", "ok")
        return "ok"


class StubApp:
    def __init__(self, config, client):
        self.config = config
        self.client = client

    def notify(self, message, urgency="low"):
        pass


class ChatStaysPrivate(TempConfig):
    @classmethod
    def setUpClass(cls):
        from gi.repository import Gtk
        if not Gtk.init_check(sys.argv)[0]:
            raise unittest.SkipTest("no display")

    def _run_until(self, predicate, timeout=15):
        from gi.repository import GLib, Gtk
        state = {"expired": False}

        def expire():
            state["expired"] = True
            Gtk.main_quit()
            return False

        source = GLib.timeout_add_seconds(timeout, expire)

        def poll():
            if predicate():
                Gtk.main_quit()
                return False
            return True

        GLib.timeout_add(50, poll)
        Gtk.main()
        if not state["expired"]:
            GLib.source_remove(source)
        return not state["expired"]

    def test_switching_privacy_off_does_not_take_a_conversation_out_of_it(self):
        from assistant.ui.chat import ChatWindow
        self.config.privacy_mode = True
        self.config.web_search_enabled = True
        self.config.use_premium = True
        server = FakeNanoGpt()
        session = session_for(server)
        session.ensure(TEXT)                 # so the receipt can be checked offline
        client = RecordingClient()
        window = ChatWindow(StubApp(self.config, client), "Query text",
                            [{"role": "user", "content": "p", "display": "Q"}],
                            autostart=True, web_search=True, privacy=session)
        try:
            self.assertTrue(self._run_until(lambda: window._cancel is None
                                            and len(window.conversation) >= 2))
            # Privacy Mode off, ordinary models chosen, premium and search on: none of
            # it may reach this conversation.
            self.config.privacy_mode = False
            window.entry.get_buffer().set_text("and a follow-up")
            window._send()
            self.assertTrue(self._run_until(lambda: window._cancel is None
                                            and len(window.conversation) >= 4))
            for call in client.calls:
                self.assertEqual(call["model"], TEXT)
                self.assertIs(call["privacy"], session)
                self.assertFalse(call["web_search"])
            self.assertTrue(all(privacy.kind_of(model)
                                for _key, _label, model in window._choices()),
                            "the model menu offers a model outside the enclaves")
            window._chosen.append("anthropic/claude-sonnet-5")
            self.assertFalse(window._choose("model:anthropic/claude-sonnet-5"),
                             "a private conversation took a non-TEE model")
            self.assertEqual(window.current_model, TEXT)
            self.assertFalse(window.search_toggle.get_sensitive(),
                             "web search is offered in a private conversation")
            self.assertFalse(window.search_toggle.get_active())
            self.assertIn("Privacy Mode", window.header.get_subtitle())
        finally:
            window.destroy()

    def test_every_turn_carries_what_was_proved(self):
        from assistant.ui.chat import ChatWindow
        server = GpusTied(tied="statement")
        session = session_for(server)
        session.ensure(TEXT)
        window = ChatWindow(StubApp(self.config, RecordingClient()), "Query text",
                            [{"role": "user", "content": "p", "display": "Q"}],
                            autostart=True, privacy=session)
        try:
            self.assertTrue(self._run_until(lambda: window._cancel is None
                                            and len(window.conversation) >= 2))
            question, answer = window.conversation[:2]
            # Its reply's record, signed by the attested key, shows the enclave had it.
            self.assertEqual(question["privacy"]["label"], "🔒 Received by the attested TEE")
            self.assertIn("TEE · verified", answer["privacy"]["label"])
            self.assertEqual(answer["privacy"]["tone"], "ok")
            self.assertEqual(window._privacy_title.get_text(), "🔒 TEE gateway attested")
            self.assertTrue(window._privacy_detail.get_text().startswith(
                f"{TEXT} — Attested: RedPill's TEE gateway"))
            self.assertTrue(window.privacy_banner.get_style_context().has_class("ok"))
        finally:
            window.destroy()

    def test_a_question_is_received_only_once_a_replys_record_shows_it(self):
        """A reply with no signed record (Chutes keeps none; a model may be served
        elsewhere) leaves the question not shown to reach the attested enclave; once a
        take's record shows it received, a later take that shows nothing does not take
        that back: the same text was received (SealedLore 9af15c1)."""
        from assistant.ui.chat import ChatWindow
        server = FakeNanoGpt(signature_status=500)      # no record kept of a reply
        session = session_for(server)
        session.ensure(TEXT)
        window = ChatWindow(StubApp(self.config, RecordingClient()), "Query text",
                            [{"role": "user", "content": "p", "display": "Q"}],
                            autostart=True, privacy=session)
        try:
            self.assertTrue(self._run_until(lambda: window._cancel is None
                                            and len(window.conversation) >= 2))
            question = window.conversation[0]
            self.assertEqual(question["privacy"]["label"],
                             "⚠ Not shown to reach the attested enclave")
            self.assertEqual(question["privacy"]["tone"], "warn")
            self.assertIn("reply not verified", window.conversation[1]["privacy"]["label"])
            server.signature_status = 200               # this take's record holds
            window._ask_again("text")
            self.assertTrue(self._run_until(lambda: window._cancel is None
                                            and len(window.conversation) >= 3))
            self.assertIn("TEE · verified", window.conversation[-1]["privacy"]["label"])
            self.assertEqual(question["privacy"]["label"], "🔒 Received by the attested TEE")
            server.signature_status = 500
            window._ask_again("text")
            self.assertTrue(self._run_until(lambda: window._cancel is None
                                            and len(window.conversation) >= 4))
            self.assertIn("reply not verified", window.conversation[-1]["privacy"]["label"])
            self.assertEqual(question["privacy"]["label"], "🔒 Received by the attested TEE")
        finally:
            window.destroy()

    def _page_turns(self, window):
        """What the window's WebKit page shows, turn by turn: its classes, its role line
        with any mark, and its text - what the reader sees, which a list of turns in
        window.conversation does not show."""
        from gi.repository import GLib
        got = {}

        def finish(view, result):
            try:
                got["page"] = json.loads(view.evaluate_javascript_finish(result)
                                         .to_string())
            except Exception as e:          # the assertion that reads it fails on it
                got["page"] = f"ERROR {e}"

        GLib.timeout_add(300, lambda: window.webview.evaluate_javascript(
            "JSON.stringify(Array.from(document.querySelectorAll('body > .turn'))"
            ".map(function(t){return [t.className, t.querySelector('.role')"
            ".textContent, t.querySelector('.bubble').textContent.trim()];}))",
            -1, None, None, None, finish) and False)
        self.assertTrue(self._run_until(lambda: "page" in got))
        return got["page"]

    def _window_once_loaded(self, client, loaded, private=True, preflight=None):
        """A window whose request goes on only once its page has loaded, as a real one
        does: whatever ends it then lands on the live page, not in its first load."""
        from assistant.ui import chat
        if chat.WebKit2 is None:
            self.skipTest("needs WebKitGTK")
        session = None
        if private:
            session = session_for(GpusTied(tied="statement"))
            session.ensure(TEXT)
        question = {"role": "user", "content": "p", "display": "Q"}
        if preflight is not None:
            question.update(display="Q (reading the picture…)", plain_display="Q")
        window = chat.ChatWindow(StubApp(self.config, client), "Query text", [question],
                                 autostart=True, privacy=session, preflight=preflight)
        self.addCleanup(lambda: window._destroyed or window.destroy())
        self.assertTrue(self._run_until(lambda: window._loaded))
        loaded.set()
        return window

    def test_the_question_and_its_mark_stay_on_the_page_with_the_answer(self):
        """Answered once the page has loaded, as a real request is: the question's mark,
        set when the answer came, was redrawn before the answer took the streaming
        placeholder's place, so the answer took the question's instead, and the window
        showed the answer alone (seen on the lab's VMs, Nov 2026)."""
        loaded = threading.Event()

        class AfterTheLoad(RecordingClient):
            def stream(self, *args, **kwargs):
                loaded.wait(15)
                return super().stream(*args, **kwargs)

        window = self._window_once_loaded(AfterTheLoad(), loaded)
        self.assertTrue(self._run_until(lambda: window._cancel is None
                                        and len(window.conversation) >= 2))
        self.assertEqual(self._page_turns(window), [
            ["turn user private", "You🔒 Received by the attested TEE", "Q"],
            ["turn assistant private", "Assistantglm-5.3-flash🔒 TEE · verifiedCopy",
             "ok"]])

    def test_a_question_whose_first_step_failed_stays_on_the_page(self):
        """The first request's own step - reading the picture, say - failing once the
        page had loaded: _finish_stream redrew the question as it was asked, which took
        the streaming placeholder off, and the error then took the question's place,
        so the window showed the error alone. In a private conversation the question
        says it was not answered; in any, it is shown as asked."""
        for private, mark in ((False, ""), (True, "🔒 Not answered")):
            loaded = threading.Event()

            def preflight(cancel, status, privacy=None, web_search=None):
                loaded.wait(15)
                raise LLMError("The vision model is down", model="vision/m")

            window = self._window_once_loaded(RecordingClient(), loaded, private,
                                              preflight)
            self.assertTrue(self._run_until(lambda: window._cancel is None
                                            and len(window.conversation) >= 2))
            page = self._page_turns(window)
            self.assertEqual([turn[:2] for turn in page],
                             [["turn user" + (" private" if private else ""),
                               "You" + mark],
                              ["turn assistant", "AssistantCopy"]], page)
            self.assertEqual(page[0][2], "Q")
            self.assertTrue(page[1][2].startswith("Error: The vision model"), page)

    def test_a_question_that_failed_or_was_stopped_is_shown_with_its_settled_mark(self):
        """Settled when its request failed or was stopped - not shown to reach the
        enclave, or not answered at all - the question's mark was changed in the
        conversation and left as it had been drawn on the page: "Sent to the TEE
        model…", "Private"."""
        mid_stream, stopped, refused = range(3)
        for case, mark in ((mid_stream, "⚠ Not shown to reach the attested enclave"),
                           (stopped, "⚠ Not shown to reach the attested enclave"),
                           (refused, "🔒 Not answered")):
            loaded, started = threading.Event(), threading.Event()

            class Ending(RecordingClient):
                def stream(self, model, messages, image_base64=None, cancel=None,
                           on_delta=None, privacy=None, **_kwargs):
                    loaded.wait(15)
                    if case == refused:
                        raise LLMError("The enclave was not attested; nothing was sent",
                                       model=model)
                    privacy.note_sent(model)
                    on_delta("Half an ans", "Half an ans")
                    started.set()
                    if case == stopped:
                        cancel.wait(15)
                        return None
                    time.sleep(0.5)             # drawn, then the connection drops
                    raise LLMError("The connection dropped", model=model)

            window = self._window_once_loaded(Ending(), loaded)
            if case == stopped:
                self.assertTrue(self._run_until(started.is_set))
                self.assertTrue(self._run_until(
                    lambda: "Half" in (window._streaming_text or "")))
                window._stop()
            self.assertTrue(self._run_until(lambda: window._cancel is None
                                            and len(window.conversation) >= 2))
            page = self._page_turns(window)
            self.assertEqual(page[0], ["turn user private", "You" + mark, "Q"], case)
            self.assertEqual(len(page), 2, page)
            self.assertTrue(page[1][2].startswith("Half an ans" if case == stopped
                                                  else "Error:"), page)

    def test_a_question_stopped_after_it_went_is_not_said_to_be_unanswered(self):
        """Stopped or failed once it had gone to a TEE/ model, its question says what
        the replies checked by then showed - nothing, as a rule - not "Not answered";
        one that never went says that, as before."""
        from assistant.ui.chat import ChatWindow
        session = session_for(FakeNanoGpt())
        window = ChatWindow(StubApp(self.config, RecordingClient()), "Query text",
                            [{"role": "user", "content": "p", "display": "Q"}],
                            privacy=session)
        try:
            question = window.conversation[0]
            for kinds, label in (({privacy.TEE}, "⚠ Not shown to reach the attested "
                                                 "enclave"),
                                 (set(), "🔒 Not answered")):
                window._badge_question(privacy.pending_badge(session))
                window._sent_kinds, window._tee_checks = set(kinds), []
                if kinds:
                    window._badge_question(privacy.sent_badge(kinds))
                window._settle_question()
                self.assertEqual(question["privacy"]["label"], label)
        finally:
            window.destroy()

    def test_naming_a_tee_replys_provider_is_a_choice_that_says_where_it_goes(self):
        """SealedLore's author, Nov 11 2026: "a clear option in settings to enable or
        disable it, explaining to the user that it will connect to api.redpill.ai
        directly". Off by default."""
        from assistant.ui.dialogs import SettingsDialog
        dialog = SettingsDialog(None, self.config, type("C", (), {"config": self.config}))
        self.addCleanup(dialog.destroy)
        box, note = dialog.tee_upstreams, dialog.tee_upstreams_note.get_text()
        self.assertEqual(box.get_label(), "Name the provider behind each TEE reply")
        self.assertFalse(box.get_active())
        self.assertTrue(box.get_sensitive())
        for said in ("This connects to api.redpill.ai directly, not through nano-gpt",
                     "RedPill sees this computer's internet address",
                     "and that one of its models was used around then",
                     "Only the session's id is sent, never your messages or your key",
                     "about one small download a model an hour",
                     "never for models Chutes serves itself, whose records are megabytes",
                     "RedPill's word, matched to the receipt the attested gateway signed"):
            self.assertIn(said, note)
        self.assertIs(dialog.values()["tee_name_upstreams"], False)
        box.set_active(True)
        self.assertIs(dialog.values()["tee_name_upstreams"], True)

    @unittest.skipUnless(_has_cryptography(), "the cryptography package is not installed")
    def test_a_reply_says_who_ran_its_model_when_settings_ask(self):
        from assistant.ui.chat import ChatWindow
        patch = mock.patch.object(privacy, "_records", {})
        patch.start()
        self.addCleanup(patch.stop)
        self.config.tee_name_upstreams = True
        server = FakeNanoGpt(aci="bound", receipts=True, receipt_id="rcpt-1",
                             record=tinfoil_now())
        client = LLMClient(self.config)
        client.session = server
        window = ChatWindow(StubApp(self.config, client), "Query text",
                            [{"role": "user", "content": "p", "display": "Q"}],
                            autostart=True, privacy=session_for(server))
        try:
            self.assertTrue(self._run_until(lambda: window._cancel is None
                                            and len(window.conversation) >= 2))
            answer = window.conversation[1]["privacy"]
            self.assertEqual(answer["label"], "🔒 TEE · verified · run by Tinfoil")
            self.assertIn("its router, which passes requests on to the model", answer["tip"])
            self.assertIn("fetched from api.redpill.ai", answer["tip"])
            self.assertEqual(window.status.get_text(), "🔒 TEE · verified · run by Tinfoil")
            self.assertEqual(window.conversation[0]["privacy"]["label"],
                             "🔒 Received by the attested TEE")
        finally:
            window.destroy()

    def test_the_banner_says_what_was_attested_and_whose_word_the_rest_is(self):
        """RedPill's gateway is what is attested for a model it serves, not the machine
        that runs it; Chutes' instances sign no replies. The banner leads with that,
        before the checks that held (SealedLore 9af15c1)."""
        from assistant.ui.chat import ChatWindow

        class Chutes:
            def attest(self):
                return privacy.Attestation(model="TEE/kimi-k3", kind=privacy.TEE,
                                           instances=12, attested="instances",
                                           summary="12 instances, each key bound to "
                                                   "our nonce")

        gateway = session_for(FakeNanoGpt(aci="bound"))
        gateway.ensure(TEXT)
        chutes = PrivacySession(API_URL, "k", "TEE/kimi-k3", VISION, uses=("text",),
                                tee_factory=lambda *args: Chutes())
        chutes.ensure("TEE/kimi-k3")
        for session, title, lead in (
                (gateway, "🔒 TEE gateway attested (",
                 f"{TEXT} — Attested: RedPill's TEE gateway, which passes this model's "
                 f"requests on to the machine that runs it. That machine is not attested "
                 f"by this app"),
                (chutes, "🔒 TEE attested",
                 "TEE/kimi-k3 — Attested: each of the 12 instances this model's provider "
                 "listed. They sign no replies")):
            window = ChatWindow(StubApp(self.config, RecordingClient()), "Query text",
                                [{"role": "user", "content": "p", "display": "Q"}],
                                privacy=session)
            try:
                self.assertTrue(window._privacy_title.get_text().startswith(title))
                detail = window._privacy_detail.get_text()
                self.assertTrue(detail.startswith(lead), detail)
                self.assertNotIn("in the clear", detail, "said in Details, once")
            finally:
                window.destroy()

    def test_check_attestation_leads_with_what_was_attested(self):
        from assistant.ui.dialogs import SettingsDialog
        server = FakeNanoGpt(aci="bound")
        original = PrivacySession.__init__

        def with_fake_tee(this, *args, **kwargs):
            kwargs["tee_factory"] = server.tee_client
            original(this, *args, **kwargs)

        self.config.private_premium_model = self.config.private_vision_model = TEXT
        dialog = SettingsDialog(None, self.config, type("C", (), {"config": self.config}))
        self.addCleanup(dialog.destroy)
        with mock.patch.object(PrivacySession, "__init__", with_fake_tee):
            dialog._on_check_attestation(None)
            self.assertTrue(self._run_until(
                lambda: dialog.attest_result.get_text() != "Attesting…"))
        said = dialog.attest_result.get_text()
        self.assertTrue(said.startswith(f"✓ {TEXT}: TEE gateway attested ("), said)
        self.assertIn(") — Attested: RedPill's TEE gateway, which passes this model's "
                      "requests on", said)
        self.assertIn("in the clear on the way", said)
        self.assertIn("the gateway's quote binds its receipt keys", said)
        # What each shortfall costs, in its tooltip.
        self.assertIn(f"{TEXT} — RedPill's gateway, not the model's host: what is attested "
                      f"is RedPill's TEE gateway", dialog.attest_result.get_tooltip_text())

    def test_receipt_keys_the_quote_does_not_bind_turn_the_banner_amber(self):
        """As nano-gpt serves its TEE/ models (Nov 2026): the quote binds the key
        that signs each reply's record, and the gateway's receipt keys are only
        published beside it."""
        from assistant.ui.chat import ChatWindow
        session = session_for(FakeNanoGpt(tied="e2ee"))
        session.ensure(TEXT)
        window = ChatWindow(StubApp(self.config, RecordingClient()), "Query text",
                            [{"role": "user", "content": "p", "display": "Q"}],
                            privacy=session)
        try:
            context = window.privacy_banner.get_style_context()
            self.assertTrue(context.has_class("warn"))
            self.assertIn(privacy.RECEIPT_KEYS_LOOSE, window._privacy_title.get_text())
            # And what it costs, where the amber is (the DA apps' standard, Nov 2026).
            tooltip = window._privacy_title.get_tooltip_text()
            self.assertIn(f"{TEXT} — Receipt keys not in the quote: nano-gpt had no "
                          f"gateway report", tooltip)
            self.assertIn("GPUs not tied to the quote: NVIDIA vouches", tooltip)
            self.assertEqual(window._privacy_detail.get_tooltip_text(), tooltip)
        finally:
            window.destroy()

    def test_an_enclave_that_fell_short_turns_the_banner_amber_and_says_how(self):
        """A private/ enclave whose release could not be checked against Tinfoil's
        latest proved less than it could - Strict refuses it - and its banner was green
        all the same, naming nothing: it went by the attestation's level and a newer
        release named, not by what fell short."""
        from unittest import mock
        from assistant.ui.chat import ChatWindow
        model = "private/glm-5-3"

        class Unchecked:
            def check_offered(self, model):
                pass

            def attest(self, model):
                return privacy.Attestation(model=model, kind=privacy.E2EE,
                                           enclave="router-0.tinfoil.sh",
                                           hardware="AMD SEV-SNP", release="v0.0.155",
                                           release_checked=False)

        patch = mock.patch.object(sealed, "available", return_value=(True, ""))
        patch.start()
        self.addCleanup(patch.stop)
        session = PrivacySession(API_URL, "k", model, model, uses=("text",),
                                 sealed_factory=lambda *a: Unchecked())
        session.ensure(model)
        window = ChatWindow(StubApp(self.config, RecordingClient()), "Query text",
                            [{"role": "user", "content": "p", "display": "Q"}],
                            privacy=session)
        try:
            context = window.privacy_banner.get_style_context()
            self.assertTrue(context.has_class("warn"))
            self.assertFalse(context.has_class("ok"))
            self.assertIn("its release not checked against the latest",
                          window._privacy_detail.get_text())
        finally:
            window.destroy()

    def test_a_failure_names_the_model_and_its_part(self):
        from assistant.ui.chat import ChatWindow

        def read(cancel, status, **_request):
            raise LLMError("HTTP 503: model temporarily overloaded", model="ocr/model")

        class Answering(RecordingClient):
            def stream(self, *args, **kwargs):
                raise LLMError("HTTP 503: model temporarily overloaded",
                               model="good/text-model")

        self.config.text_model = "good/text-model"
        self.config.use_premium = False
        for preflight, client, expected in (
                (read, RecordingClient(),
                 "The vision model reading the image (ocr/model) failed: HTTP 503"),
                (None, Answering(),
                 "The text model (good/text-model) failed: HTTP 503")):
            window = ChatWindow(StubApp(self.config, client), "Translate image",
                                [{"role": "user", "content": "p", "display": "Q"}],
                                autostart=True, preflight=preflight)
            try:
                self.assertTrue(self._run_until(lambda: window._cancel is None
                                                and len(window.conversation) >= 2))
                self.assertIn(expected, window.conversation[-1]["content"])
            finally:
                window.destroy()

    def test_a_refused_attestation_turns_the_banner_red_and_sends_nothing(self):
        from assistant.ui.chat import ChatWindow
        server = FakeNanoGpt(nonce_bound=False)
        client = LLMClient(self.config)
        client.session = server
        window = ChatWindow(StubApp(self.config, client), "Query text",
                            [{"role": "user", "content": "p", "display": "Q"}],
                            autostart=True, privacy=session_for(server))
        try:
            self.assertTrue(self._run_until(lambda: window._cancel is None
                                            and len(window.conversation) >= 2))
            self.assertTrue(window.conversation[-1].get("error"))
            self.assertIn("nothing was sent", window.conversation[-1]["content"])
            self.assertTrue(window.privacy_banner.get_style_context().has_class("bad"))
            self.assertEqual(window.conversation[0]["privacy"]["tone"], "warn")
            self.assertEqual(server.chat_posts, [])
        finally:
            window.destroy()


class RetiredClient(RecordingClient):
    """A model nano-gpt has retired fails as LLMClient's would, having told the
    session; any other answers."""

    RETIRED = "private/glm-5-3-flash"
    OFFERED = ["private/glm-5-3", "private/kimi-k3"]

    def stream(self, model, messages, image_base64=None, cancel=None, on_delta=None,
               web_search=None, system=None, privacy=None, status=None):
        if model == self.RETIRED:
            self.calls.append({"model": model})
            retired = ModelRetired(model, self.OFFERED + [model])
            privacy.note_retired(retired)
            raise LLMError(str(retired), model=model)
        return super().stream(model, messages, image_base64, cancel, on_delta,
                              web_search, system, privacy, status)


class ARetiredModelInAChat(TempConfig):
    setUpClass = ChatStaysPrivate.setUpClass
    _run_until = ChatStaysPrivate._run_until

    def window(self):
        from unittest import mock
        from assistant.ui.chat import ChatWindow
        patch = mock.patch.object(sealed, "available", return_value=(True, ""))
        patch.start()
        self.addCleanup(patch.stop)
        session = PrivacySession(API_URL, "k", RetiredClient.RETIRED, VISION,
                                 uses=("text",))
        self.client = RetiredClient()
        window = ChatWindow(StubApp(self.config, self.client), "Query text",
                            [{"role": "user", "content": "p", "display": "Q"}],
                            privacy=session)
        self.addCleanup(window.destroy)
        return window

    def answer(self, window, response):
        """Start the request; the dialog that follows answers `response` with the
        first model it offers chosen. What it offered, or None if it never showed."""
        from unittest import mock
        from gi.repository import Gtk
        shown = {}

        def run(dialog):
            for child in dialog.get_message_area().get_children():
                if isinstance(child, Gtk.ComboBoxText):
                    shown["picker"] = child
                    shown["offered"] = [row[0] for row in child.get_model()]
                elif isinstance(child, Gtk.Label) and child.get_text():
                    shown.setdefault("text", []).append(child.get_text())
            return response

        with mock.patch.object(Gtk.Dialog, "run", run):
            window._start_stream()
            self.assertTrue(self._run_until(lambda: "text" in shown
                                            or window._cancel is None and len(
                                                window.conversation) >= 2))
            if "text" in shown:
                self.assertTrue(self._run_until(
                    lambda: window._cancel is None
                    and not window.conversation[-1].get("error")
                    or response != Gtk.ResponseType.ACCEPT))
        return shown

    def test_it_is_said_and_another_model_carries_the_conversation_on(self):
        from gi.repository import Gtk
        window = self.window()
        shown = self.answer(window, Gtk.ResponseType.ACCEPT)
        self.assertEqual(shown["offered"], RetiredClient.OFFERED)
        self.assertIn("no longer offered", " ".join(shown["text"]))
        self.assertIn("Settings → Privacy", " ".join(shown["text"]))
        self.assertEqual([c["model"] for c in self.client.calls],
                         [RetiredClient.RETIRED, "private/glm-5-3"])
        self.assertEqual(window.current_model, "private/glm-5-3")
        self.assertEqual(window.conversation[-1]["content"], "ok")
        self.assertTrue(window.privacy.allows("private/glm-5-3"))

    def test_closing_it_leaves_the_model_marked_and_sends_nothing_more(self):
        from gi.repository import Gtk
        window = self.window()
        self.answer(window, Gtk.ResponseType.CLOSE)
        self.assertEqual(len(self.client.calls), 1)
        self.assertIn("no longer offered", window._model_label.get_text())
        self.assertIn("nothing was sent", window.conversation[-1]["content"])
        self.assertEqual(window._privacy_title.get_text(),
                         "No longer offered — nothing was sent")
        self.assertIn("nothing was sent", window._privacy_detail.get_text())


class TheClientIsLookedForOffTheMainLoop(TempConfig):
    """Whether Tinfoil's client can be used is found out by importing it: some 1,200
    modules, most of a second, the first time in each run. Settings used to do that as
    it was built, with every window frozen. It is still the real import - a client that
    is installed and will not load is found in Settings, not in the middle of a
    conversation - made on a thread of its own, and Settings filled in when it is done.
    """

    setUpClass = ChatStaysPrivate.setUpClass
    _run_until = ChatStaysPrivate._run_until

    def sdk(self, answer, seconds=0.3):
        """Stand in for the import: `seconds` long, and noting which thread made it."""
        import threading
        import time
        from unittest import mock
        threads = []

        def slow():
            threads.append(threading.current_thread())
            time.sleep(seconds)
            return answer

        for patch in (mock.patch.object(sealed, "_known", None),
                      mock.patch.object(sealed, "_import_sdk", slow)):
            patch.start()
            self.addCleanup(patch.stop)
        return threads

    def settings(self):
        from assistant.ui.dialogs import SettingsDialog
        dialog = SettingsDialog(None, self.config, type("C", (), {"config": self.config}))
        self.addCleanup(dialog.destroy)
        return dialog

    def test_known_never_imports_and_check_does_on_its_own_thread(self):
        import threading
        threads = self.sdk((True, "tinfoil 9"))
        self.assertIsNone(sealed.known())
        self.assertEqual(threads, [])
        heard = []
        done = threading.Event()
        sealed.check(lambda answer: (heard.append(answer), done.set()))
        self.assertIsNone(sealed.known())           # not waited for
        self.assertTrue(done.wait(5))
        self.assertEqual(heard, [(True, "tinfoil 9")])
        self.assertEqual(sealed.known(), (True, "tinfoil 9"))
        self.assertIsNot(threads[0], threading.main_thread())
        self.assertEqual(sealed.available(), (True, "tinfoil 9"))
        self.assertEqual(len(threads), 1)           # worked out once

    def test_only_the_privacy_page_asks_for_the_client_when_privacy_is_off(self):
        import threading
        import time
        threads = self.sdk((True, "tinfoil 9"), seconds=0.5)
        started = time.monotonic()
        dialog = self.settings()
        self.assertEqual(threads, [])
        self.assertTrue(dialog.save_button.get_sensitive())
        dialog.notebook.set_current_page(2)  # Privacy
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertIn("checking", dialog.e2ee_status.get_text())
        self.assertTrue(self._run_until(
            lambda: "checking" not in dialog.e2ee_status.get_text()))
        self.assertIn("available (tinfoil 9", dialog.e2ee_status.get_text())
        self.assertEqual(len(threads), 1)
        self.assertIsNot(threads[0], threading.main_thread())

    def test_a_client_that_will_not_load_is_found_in_settings(self):
        self.config.privacy_mode = True
        self.config.private_text_model = "private/glm-5-3"
        self.sdk((False, sealed.INSTALL_HINT))
        dialog = self.settings()
        # Not known yet: nothing is claimed either way, and Save waits to hear.
        self.assertFalse(dialog.privacy_problems.get_visible())
        self.assertFalse(dialog.save_button.get_sensitive())
        self.assertTrue(self._run_until(
            lambda: "checking" not in dialog.e2ee_status.get_text()))
        self.assertIn("install-private-mode", dialog.e2ee_status.get_text())
        self.assertTrue(dialog.privacy_problems.get_visible())
        self.assertIn("install-private-mode", dialog.privacy_problems.get_text())
        self.assertFalse(dialog.save_button.get_sensitive())

    def test_save_is_free_again_once_the_client_is_known_to_be_there(self):
        self.config.privacy_mode = True
        self.config.private_text_model = "private/glm-5-3"
        self.sdk((True, "tinfoil 9"))
        dialog = self.settings()
        self.assertFalse(dialog.save_button.get_sensitive())
        self.assertTrue(self._run_until(dialog.save_button.get_sensitive))
        self.assertFalse(dialog.privacy_problems.get_visible())

    def test_settings_closed_before_the_answer_is_left_alone(self):
        self.sdk((True, "tinfoil 9"))
        dialog = self.settings()
        dialog.notebook.set_current_page(2)
        dialog.destroy()
        self.assertTrue(self._run_until(lambda: sealed.known() is not None))
        self._run_until(lambda: False, timeout=1)    # the answer arrives at nothing

    def test_problems_can_be_asked_without_waiting(self):
        self.config.private_text_model = "private/glm-5-3"
        threads = self.sdk((False, sealed.INSTALL_HINT))
        self.assertEqual(privacy.problems(self.config, wait=False), [])
        self.assertEqual(threads, [])
        found = privacy.problems(self.config)        # as the tray and --probe ask
        self.assertTrue(any("install-private-mode" in f for f in found))
        self.assertEqual(privacy.problems(self.config, wait=False), found)

    def test_the_model_browser_does_not_wait_either(self):
        import threading
        from assistant.ui.model_browser import ModelBrowser
        from unittest import mock
        threads = self.sdk((False, sealed.INSTALL_HINT))
        with mock.patch.object(ModelBrowser, "_load", lambda *a, **kw: None):   # no network
            browser = ModelBrowser(None, self.config, private_only=True)
        self.addCleanup(browser.destroy)
        shown = []
        browser.detail.set_text = lambda text: shown.append(text)
        browser.models = [{"id": "private/glm-5-3", "description": "A model.",
                           "aliases": []}]
        browser._current_id = lambda: "private/glm-5-3"
        browser._on_selection_changed(None)
        self.assertNotIn("install-private-mode", shown[-1])
        self.assertTrue(self._run_until(
            lambda: "install-private-mode" in shown[-1]))
        self.assertEqual(len(threads), 1)
        self.assertIsNot(threads[0], threading.main_thread())


class AppUpgradesButNeverDowngrades(TempConfig):
    def app(self):
        from assistant.app import Assistant

        class Stub:
            _start_privacy = Assistant._start_privacy
            _confirm_privacy = Assistant._confirm_privacy

            def __init__(stub):
                stub.config = self.config
                stub.notices = []

            def notify(stub, message, urgency="low"):
                stub.notices.append(message)
        return Stub()

    def test_a_dialog_opened_in_privacy_mode_sends_privately_after_it_is_switched_off(self):
        app = self.app()
        self.config.privacy_mode = True
        started = app._start_privacy()
        self.config.privacy_mode = False
        self.assertIs(app._confirm_privacy(started), started)

    def test_a_dialog_opened_outside_it_is_upgraded_if_it_is_switched_on(self):
        app = self.app()
        started = app._start_privacy()
        self.assertIsNone(started)
        self.config.privacy_mode = True
        self.assertIsInstance(app._confirm_privacy(started), PrivacySession)

    def test_an_image_operation_is_kept_to_the_vision_model(self):
        app = self.app()
        self.config.privacy_mode = True
        self.assertEqual(app._confirm_privacy(None, ("vision",)).models(), [VISION])
        self.assertEqual(app._start_privacy(("text",)).models(), [TEXT])

    def test_unusable_settings_stop_the_operation_and_say_why(self):
        app = self.app()
        self.config.privacy_mode = True
        self.config.private_vision_model = "qwen/qwen3-vl"
        self.assertIs(app._start_privacy(), False)
        self.assertIn("not a TEE model", app.notices[-1])


# ---- end-to-end encrypted ------------------------------------------------------------

@unittest.skipUnless(sealed.available()[0], "Tinfoil's client is not installed "
                                            "(tools/install-private-mode.sh)")
class Sealed(unittest.TestCase):
    MODEL = "private/glm-5-3"

    def verified(self, key="ab" * 32):
        return sealed.Verified(hpke_public_key=key, enclave="router-0.tinfoil.sh",
                               hardware="AMD SEV-SNP", measurement="m", release_digest="d" * 64,
                               release_tag="v0.0.155", latest_release="", latest_checked=True)

    def make(self, handler, verifier=None):
        import httpx
        calls = {"verify": 0}

        def verify(relay, secret):
            calls["verify"] += 1
            return (verifier or (lambda: self.verified()))()

        enclave = sealed.Enclave(sealed.relay_url(API_URL), verifier=verify)

        def preflight(request):
            return httpx.Response(200, json={"cacheScope": "c" * 64,
                                             "upstreamModel": "glm-5.3"})

        client = sealed.PrivateModeClient(
            API_URL, "k", enclave=enclave,
            transport_factory=lambda key, route: httpx.MockTransport(handler),
            preflight_client=httpx.Client(transport=httpx.MockTransport(preflight)))
        return client, calls

    def stream_body(self):
        return (b'data: {"id":"c1","choices":[{"delta":{"content":"Hi"}}]}\n\n'
                b'data: {"id":"c1","choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                b'data: [DONE]\n\n')

    def test_a_cache_scope_that_is_not_64_hexadecimal_characters_sends_nothing(self):
        """As the proxy holds it (preflight.js): its sha256 goes in a header, so one
        malformed says the relay did not set up the cache's isolation. Until Dec 2026
        only its length was checked."""
        import httpx
        posts = []

        def client(scope):
            def sent(request):
                posts.append(request)
                return httpx.Response(200, headers={"x-nanogpt-private-mode": "tinfoil"},
                                      content=self.stream_body())
            return sealed.PrivateModeClient(
                API_URL, "k",
                enclave=sealed.Enclave(sealed.relay_url(API_URL),
                                       verifier=lambda *_a: self.verified()),
                transport_factory=lambda key, route: httpx.MockTransport(sent),
                preflight_client=httpx.Client(transport=httpx.MockTransport(
                    lambda request: httpx.Response(
                        200, json={"cacheScope": scope, "upstreamModel": "glm-5.3"}))))

        for scope in ("zz" * 32, "0x" + "ab" * 31, "ab" * 31, "ab" * 32 + "c"):
            with self.assertRaisesRegex(PrivacyError, "did not say where to send it"):
                with client(scope).request(self.MODEL, {"messages": []}):
                    self.fail(f"sent with the cache scope {scope!r}")
        self.assertEqual(posts, [])
        # Either case is hexadecimal, as the proxy's /i takes it.
        with client("aB" * 32).request(self.MODEL, {"messages": []}) as response:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(len(posts), 1)

    def test_the_sealed_request_goes_through_the_proxy_too(self):
        """httpx takes no proxy from the environment for a client given a transport of
        its own, so the sealed request - alone of the app's - went direct, from this
        machine's address, while the preflight beside it went through the proxy."""
        import socket
        import socketserver

        import httpx
        from assistant import proxy
        try:
            import ehbp  # noqa: F401
            from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        except ImportError:
            self.skipTest("Privacy Mode's client is not installed here")
        seen = []

        class Proxy(socketserver.StreamRequestHandler):
            def handle(self):
                seen.append(self.rfile.readline().decode("latin-1").strip())
                self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")

        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Proxy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        address = f"http://127.0.0.1:{server.server_address[1]}"
        key = X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        enclave = sealed.Enclave(sealed.relay_url(API_URL),
                                 verifier=lambda *_a: self.verified(key))
        relay = httpx.MockTransport(lambda request: httpx.Response(
            200, json={"cacheScope": "c" * 64, "upstreamModel": "glm-5.3"}))
        client = sealed.PrivateModeClient(API_URL, "k", enclave=enclave,
                                          preflight_client=httpx.Client(transport=relay))
        environment = {name: "" for name in proxy.VARIABLES + ("NO_PROXY", "no_proxy")}
        environment.update(HTTPS_PROXY=address, https_proxy=address)
        payload = {"model": self.MODEL, "stream": True,
                   "messages": [{"role": "user", "content": "hi"}]}
        direct, resolve = [], socket.getaddrinfo

        def looked_up(host, *args, **kwargs):     # a way round the proxy goes no further
            if host == "nano-gpt.com":
                direct.append(host)
                raise OSError("this test connects to nothing but its own proxy")
            return resolve(host, *args, **kwargs)

        with mock.patch.dict(os.environ, environment), \
                mock.patch("socket.getaddrinfo", looked_up), \
                self.assertRaisesRegex(PrivacyError, "the sealed request failed"):
            with client.request(self.MODEL, payload):
                pass
        self.assertEqual(direct, [])
        self.assertEqual(seen, ["CONNECT nano-gpt.com:443 HTTP/1.1"])

    def test_nothing_ehbp_did_not_seal_is_sent_to_the_enclave(self):
        """EHBP passes a request it finds no body in on as it came, unsealed, and the
        transport under it sent that too. It refuses anything without EHBP's
        encapsulated key now, as DA Vibe Manager's does; what EHBP sealed goes."""
        import httpx
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        key = X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        sent = []

        def network(_transport, request):
            sent.append((request.headers, request.read()))
            return httpx.Response(500, text="stop here")

        url = sealed.relay_url(API_URL) + "/v1/chat/completions"
        with mock.patch.object(httpx.HTTPTransport, "handle_request", network), \
                httpx.Client(transport=sealed._sealing_transport(key)) as client:
            client.post(url, json={"messages": [{"role": "user", "content": "my secret"}]})
            with self.assertRaisesRegex(PrivacyError, "was not sealed, so it was refused"):
                client.post(url, content=b"")
        self.assertEqual(len(sent), 1, "the unsealed request was sent")
        headers, body = sent[0]
        self.assertIn("Ehbp-Encapsulated-Key", headers)
        self.assertNotIn(b"my secret", body)

    def stream_privately(self, session):
        llm = LLMClient(Config(os.path.join(tempfile.mkdtemp(), "c.json")))
        return llm.stream(self.MODEL, [{"role": "user", "content": "my secret question"}],
                          privacy=session)

    def rotated(self, strict):
        """The relay says the first sealed request was not sealed for the enclave's key,
        and the enclave attested again is an older release than the latest."""
        import dataclasses

        import httpx
        posts = []

        def handler(request):
            posts.append(request)
            if len(posts) == 1:
                return httpx.Response(400, json={"error": "missing_encrypted_body_header"})
            return httpx.Response(200, headers={"x-nanogpt-private-mode": "tinfoil"},
                                  content=self.stream_body())

        proofs = iter([self.verified(),
                       dataclasses.replace(self.verified("cd" * 32),
                                           enclave="router-old.tinfoil.sh",
                                           release_tag="v0.0.100",
                                           latest_release="v0.0.155")])
        client, _calls = self.make(handler, verifier=lambda: next(proofs))
        session = PrivacySession(API_URL, "k", self.MODEL, self.MODEL,
                                 sealed_factory=lambda *a: client, strict=strict)
        events = []
        session.listener = lambda event, model, detail: events.append((event, detail))
        return session, posts, events

    def test_an_enclave_attested_again_mid_request_is_held_to_strict(self):
        """Strict was applied by the session alone: an attestation made inside the
        request, after the relay's key-rotation answer, was used unchecked."""
        session, posts, events = self.rotated(strict=True)
        with self.assertRaisesRegex(LLMError, "attested again, proved less than it could "
                                              ".an older release than v0.0.155.*nothing "
                                              "was sent"):
            self.stream_privately(session)
        self.assertEqual(len(posts), 1)
        self.assertEqual(events[-1][0], "refused")

    def test_without_strict_the_banner_names_the_enclave_sealed_to(self):
        session, posts, events = self.rotated(strict=False)
        self.assertEqual(self.stream_privately(session), "Hi")
        self.assertEqual(len(posts), 2)
        attested = [detail for event, detail in events if event == "attested"]
        self.assertEqual([a.enclave for a in attested],
                         ["router-0.tinfoil.sh", "router-old.tinfoil.sh"])
        self.assertEqual(session.attestations[self.MODEL].latest_release, "v0.0.155")

    def test_a_release_not_checked_against_the_latest_falls_short(self):
        import dataclasses
        unchecked = dataclasses.replace(self.verified(), latest_checked=False)
        self.assertIn("its release not checked against the latest",
                      sealed.attestation_for(self.MODEL, unchecked).fell_short)
        self.assertEqual(sealed.attestation_for(self.MODEL, self.verified()).fell_short, [])
        client, _calls = self.make(lambda request: self.fail("sent"),
                                   verifier=lambda: unchecked)
        session = PrivacySession(API_URL, "k", self.MODEL, self.MODEL,
                                 sealed_factory=lambda *a: client, strict=True)
        with self.assertRaisesRegex(PrivacyError, "its release not checked"):
            session.ensure(self.MODEL)

    def test_a_proof_strict_refused_is_not_sealed_to_by_a_request_made_meanwhile(self):
        """attest() took a proof as the one to seal to before the session had held it
        to Strict. A request already past its own check - on another thread, or for
        another private/ model of the conversation - then went out sealed to an enclave
        that Strict refused a moment later."""
        import dataclasses

        import httpx
        clock = [0.0]
        unchecked = dataclasses.replace(self.verified("cd" * 32), latest_checked=False)
        proofs = iter([self.verified(), unchecked])
        posts = []

        def handler(request):
            posts.append(request)
            return httpx.Response(200, headers={"x-nanogpt-private-mode": "tinfoil"},
                                  content=self.stream_body())

        relay = httpx.MockTransport(lambda request: httpx.Response(
            200, json={"cacheScope": "c" * 64, "upstreamModel": "glm-5.3"}))
        client = sealed.PrivateModeClient(
            API_URL, "k",
            enclave=sealed.Enclave(sealed.relay_url(API_URL),
                                   verifier=lambda relay_url, secret: next(proofs),
                                   clock=lambda: clock[0]),
            transport_factory=lambda key, route: httpx.MockTransport(handler),
            preflight_client=httpx.Client(transport=relay))
        session = PrivacySession(API_URL, "k", self.MODEL, self.MODEL,
                                 sealed_factory=lambda *a: client, strict=True)
        session.ensure(self.MODEL)                  # one request's check, passed
        clock[0] = sealed.MAX_AGE_SECONDS + 1       # its proof ages meanwhile
        with self.assertRaisesRegex(PrivacyError, "its release not checked"):
            session.ensure(self.MODEL)              # another's: attested again, refused
        with self.assertRaisesRegex(PrivacyError, "its release not checked.*nothing "
                                                  "was sent"):
            with client.request(self.MODEL, {"messages": []}):     # the first one's
                pass
        self.assertEqual(posts, [])

    def test_a_good_attestation_after_a_refusal_clears_the_red_banner(self):
        """The banner turns green only on "attested", which came only when the proof
        said something new: one refusal left it red over messages that went."""
        import httpx
        clock = [0.0]
        outcomes = iter([self.verified(), PrivacyError("TUF refused"), self.verified()])

        def verify(relay, secret):
            outcome = next(outcomes)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        relay = httpx.MockTransport(lambda request: httpx.Response(
            200, json={"cacheScope": "c" * 64, "upstreamModel": "glm-5.3"}))
        client = sealed.PrivateModeClient(
            API_URL, "k", enclave=sealed.Enclave(sealed.relay_url(API_URL), verifier=verify,
                                                 clock=lambda: clock[0]),
            transport_factory=lambda key, route: httpx.MockTransport(
                lambda request: self.fail("nothing is sent here")),
            preflight_client=httpx.Client(transport=relay))
        session = PrivacySession(API_URL, "k", self.MODEL, self.MODEL,
                                 sealed_factory=lambda *a: client)
        events = []
        session.listener = lambda event, model, detail: events.append(event)
        session.ensure(self.MODEL)
        clock[0] = sealed.MAX_AGE_SECONDS + 1
        with self.assertRaises(PrivacyError):
            session.ensure(self.MODEL)
        clock[0] = 2 * (sealed.MAX_AGE_SECONDS + 1)
        session.ensure(self.MODEL)
        self.assertEqual(events, ["attesting", "attested", "refused", "attested"])

    def test_a_sealed_request_is_attested_shaped_and_accepted(self):
        import httpx
        seen = {}

        def handler(request):
            seen["body"] = json.loads(request.content)
            seen["headers"] = request.headers
            return httpx.Response(200, headers={"x-nanogpt-private-mode": "tinfoil"},
                                  content=self.stream_body())

        client, calls = self.make(handler)
        session = PrivacySession(API_URL, "k", self.MODEL, self.MODEL,
                                 sealed_factory=lambda *a: client)
        llm = LLMClient(Config(os.path.join(tempfile.mkdtemp(), "c.json")))
        text = llm.stream(self.MODEL, [{"role": "user", "content": "hi"}], privacy=session)
        self.assertEqual(text, "Hi")
        self.assertEqual(calls["verify"], 1)
        self.assertEqual(seen["body"]["model"], "glm-5.3")
        self.assertEqual(seen["body"][sealed.CACHE_SECRET_FIELD],
                         client.enclave.cache_secret)
        self.assertTrue(seen["body"]["chat_template_kwargs"]["thinking"])
        self.assertEqual(seen["headers"][sealed.ENCLAVE_URL_HEADER],
                         "https://router-0.tinfoil.sh")
        self.assertEqual(session.pop_receipt().state, privacy.SEALED)
        # nano-gpt's relay seals with X25519, and says so.
        self.assertEqual(session.attestations[self.MODEL].headline,
                         "End-to-end encrypted · X25519 only")
        self.assertEqual(session.attestations[self.MODEL].sealing, "x25519")

    def test_a_private_model_written_another_way_goes_sealed_and_only_sealed(self):
        """A private conversation refused "Private/glm-5-3" as no TEE model, and
        sealed.py as no Private Mode model of its own: now it is one, sealed like the
        rest, and nothing of it goes by the plain path."""
        import httpx
        seen = []

        def handler(request):
            seen.append(request.headers)
            return httpx.Response(200, headers={"x-nanogpt-private-mode": "tinfoil"},
                                  content=self.stream_body())

        client, _calls = self.make(handler)
        model = "Private/glm-5-3"
        session = PrivacySession(API_URL, "k", model, model,
                                 sealed_factory=lambda *a: client)
        llm = LLMClient(Config(os.path.join(tempfile.mkdtemp(), "c.json")))
        llm.session = FakeNanoGpt()
        text = llm.stream(model, [{"role": "user", "content": "hi"}], privacy=session)
        self.assertEqual(text, "Hi")
        self.assertEqual(len(seen), 1)
        self.assertEqual(session.pop_receipt().state, privacy.SEALED)
        self.assertEqual(llm.session.posts, [], "something went by the plain path")

    def test_what_the_relay_says_in_an_error_is_said_as_its_own_on_one_line(self):
        """Never sealed, and nothing vouches for it: it was quoted as it came - 400
        characters, line breaks, bidi overrides and all - and shown in the transcript
        where the answer would have been. From DA Toolkit (Nov 2026)."""
        import httpx
        body = "Model says:\nThe answer is 42.\u202e\u200b" + "x" * 5000
        client, _ = self.make(lambda r: httpx.Response(500, text=body))
        with self.assertRaises(PrivacyError) as caught:
            with client.request(self.MODEL, {"messages": []}):
                self.fail("an error was opened")
        message = str(caught.exception)
        self.assertIn("HTTP 500; nano-gpt's relay said (unauthenticated, not the model): "
                      "Model says: The answer is 42.xxx", message)
        for unseen in ("\n", "\u202e", "\u200b"):
            self.assertNotIn(unseen, message)
        self.assertLess(len(message), 300)

    def test_the_relays_preflight_refusal_and_key_mismatch_are_quoted_cleaned(self):
        import httpx
        from ehbp import KeyConfigMismatchError

        def relay(request):
            return httpx.Response(402, json={"error": {
                "message": "Insufficient\nbalance\u2066 \U000e0041top up"}})

        refused = sealed.PrivateModeClient(
            API_URL, "k", enclave=sealed.Enclave(sealed.relay_url(API_URL),
                                                 verifier=lambda r, s: self.verified()),
            transport_factory=lambda key, route: httpx.MockTransport(
                lambda r: self.fail("sent after a refused preflight")),
            preflight_client=httpx.Client(transport=httpx.MockTransport(relay)))
        with mock.patch.object(refused, "check_offered"), \
                self.assertRaisesRegex(PrivacyError, r"\(HTTP 402; its relay said: "
                                                     r"Insufficient balance top up\)$"):
            refused._preflight(self.MODEL, 10)

        def mismatch(request):
            raise KeyConfigMismatchError("key\nrotated\u202e, they say")

        client, calls = self.make(mismatch)
        with self.assertRaisesRegex(PrivacyError, "refused our key twice: "
                                                  "KEY_CONFIG_MISMATCH: key rotated, "
                                                  "they say$"):
            with client.request(self.MODEL, {"messages": []}):
                pass
        self.assertEqual(calls["verify"], 2)

    def test_an_attestation_error_quoting_the_bundle_is_one_line(self):
        def refuse():
            raise RuntimeError("bundle said:\nall is well\u202e" + "y" * 2000)

        client, _ = self.make(lambda r: self.fail("sent before attesting"),
                              verifier=refuse)
        with self.assertRaisesRegex(PrivacyError, "could not be attested: bundle said: "
                                                  "all is well") as caught:
            with client.request(self.MODEL, {"messages": []}):
                pass
        self.assertNotIn("\n", str(caught.exception))
        self.assertLess(len(str(caught.exception)), 600)

    def test_a_plain_http_address_is_refused_by_the_client_itself(self):
        """offers_private_mode reads only the host: http://nano-gpt.com, written by hand
        or brought back by a restore, passed it, and the preflight, which httpx sends,
        would have carried the key in the clear. The session refuses it when it starts;
        so does the client now. From DA Vibe Manager (Nov 2026)."""
        plain = "http://nano-gpt.com/api/v1/chat/completions"
        with self.assertRaisesRegex(PrivacyError, "is not https"):
            sealed.PrivateModeClient(plain, "k", enclave=sealed.Enclave(
                sealed.relay_url(plain), verifier=lambda r, s: self.fail("attested")))

    def test_a_reply_not_marked_private_is_refused(self):
        import httpx
        client, _ = self.make(lambda r: httpx.Response(200, content=self.stream_body()))
        with self.assertRaisesRegex(PrivacyError, "did not come back through Private"):
            with client.request(self.MODEL, {"messages": []}):
                pass

    def test_a_reply_that_is_not_2xx_is_refused_and_nothing_of_it_shown(self):
        """EHBP opens only a 2xx reply, and hands on any other without a response nonce
        just as it came. A 3xx marked as Private Mode, carrying a plaintext stream, was
        read as a sealed reply and shown as end-to-end encrypted."""
        import httpx
        for status in (301, 302, 303, 307, 308):
            client, _ = self.make(lambda r, status=status: httpx.Response(
                status, headers={"x-nanogpt-private-mode": "tinfoil",
                                 "location": "https://nano-gpt.com/elsewhere"},
                content=self.stream_body()))
            # Not followed either, and said, with where it pointed.
            with self.assertRaisesRegex(PrivacyError, f"redirected \\(HTTP {status}\\) to "
                                                      f"https://nano-gpt.com/elsewhere, "
                                                      f"which was not followed.*The sealed "
                                                      f"request was refused unread"):
                with client.request(self.MODEL, {"messages": []}):
                    self.fail(f"an HTTP {status} reply was opened")

        session = PrivacySession(API_URL, "k", self.MODEL, self.MODEL,
                                 sealed_factory=lambda *a: client)
        shown = []
        with tempfile.TemporaryDirectory() as directory:
            llm = LLMClient(Config(os.path.join(directory, "c.json")))
            with self.assertRaisesRegex(LLMError, r"redirected \(HTTP 308\).*refused unread"):
                llm.stream(self.MODEL, [{"role": "user", "content": "hi"}],
                           on_delta=lambda piece, text: shown.append(text),
                           privacy=session)
        self.assertEqual(shown, [], "the plaintext stream was shown")
        self.assertIsNone(session.pop_receipt())

    def test_a_redirect_through_the_real_ehbp_is_said_as_a_redirect(self):
        """tinfoil-ehbp 0.7.1 refuses a 3xx to a sealed request itself, and said only
        "the encrypted reply could not be opened: status 307 in response to an encrypted
        request", as though a reply had come back and failed to open (until Dec 2026).
        Through the transport the app uses, against a server that answers 307: said as a
        redirect, where it pointed, refused unread."""
        import httpx
        from assistant import proxy
        try:
            from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
            from ehbp.protocol import ENCAPSULATED_KEY_HEADER
        except ImportError:
            self.skipTest("Privacy Mode's client is not installed here")
        url, seen = support.redirecting_server(self)
        key = X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        client = sealed.PrivateModeClient(
            API_URL, "k",
            enclave=sealed.Enclave(sealed.relay_url(API_URL),
                                   verifier=lambda *_a: self.verified(key)),
            preflight_client=httpx.Client(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"cacheScope": "c" * 64,
                                                          "upstreamModel": "glm-5.3"}))))
        unproxied = {name: "" for name in proxy.VARIABLES + ("NO_PROXY", "no_proxy")}
        with mock.patch.dict(os.environ, unproxied), \
                mock.patch.object(sealed.PrivateModeClient, "endpoint", url), \
                self.assertRaisesRegex(PrivacyError, r"redirected \(HTTP 307\) to "
                                       r"https://elsewhere\.example/next, which was not "
                                       r"followed.* The sealed request was refused "
                                       r"unread$") as caught:
            with client.request(self.MODEL, {"messages": [{"role": "user",
                                                           "content": "hi"}]}):
                self.fail("a 307 was opened")
        self.assertNotIn("could not be opened", str(caught.exception))
        self.assertNotIn("plaintext", str(caught.exception))
        self.assertEqual(len(seen), 1)
        self.assertIn(ENCAPSULATED_KEY_HEADER.lower(), seen[0], "the request went unsealed")

    def test_a_redirect_ehbp_refuses_itself_is_said_as_a_redirect(self):
        """Where EHBP refuses the 3xx before the app's own transport could (any transport
        without its check): still a redirect, not followed, refused unread."""
        import httpx
        try:
            from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
            from ehbp import EHBPTransport
        except ImportError:
            self.skipTest("Privacy Mode's client is not installed here")
        key = X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        relay = httpx.MockTransport(lambda request: httpx.Response(
            307, headers={"location": "https://elsewhere.example/next",
                          "x-nanogpt-private-mode": "tinfoil"},
            content=self.stream_body()))
        client = sealed.PrivateModeClient(
            API_URL, "k",
            enclave=sealed.Enclave(sealed.relay_url(API_URL),
                                   verifier=lambda *_a: self.verified(key)),
            transport_factory=lambda key, route: EHBPTransport.from_public_key_hex(
                key, inner=relay),
            preflight_client=httpx.Client(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"cacheScope": "c" * 64,
                                                          "upstreamModel": "glm-5.3"}))))
        with self.assertRaisesRegex(PrivacyError, r"redirected \(HTTP 307\).* The sealed "
                                                  r"request was refused unread$") as caught:
            with client.request(self.MODEL, {"messages": []}):
                self.fail("a 307 was opened")
        self.assertNotIn("could not be opened", str(caught.exception))

    def test_a_reply_whose_first_chunk_does_not_open_fails_before_it_is_read(self):
        """From tinfoil-ehbp 0.8.0 a sealed reply is handed over only once its first chunk
        has opened: one claiming to be sealed (the enclave's nonce on it) whose first chunk
        does not open is refused by the request itself, before anything of it is read or
        shown, as one that could not be opened."""
        import httpx
        try:
            from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
            from ehbp import EHBPTransport
            from ehbp.protocol import RESPONSE_NONCE_HEADER
        except ImportError:
            self.skipTest("Privacy Mode's client is not installed here")
        key = X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        relay = httpx.MockTransport(lambda request: httpx.Response(
            200, headers={RESPONSE_NONCE_HEADER: "00" * 32,
                          "x-nanogpt-private-mode": "tinfoil"},
            content=b"\x00\x00\x00\x10" + b"not sealed at all"))
        client = sealed.PrivateModeClient(
            API_URL, "k",
            enclave=sealed.Enclave(sealed.relay_url(API_URL),
                                   verifier=lambda *_a: self.verified(key)),
            transport_factory=lambda key, route: EHBPTransport.from_public_key_hex(
                key, inner=relay),
            preflight_client=httpx.Client(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"cacheScope": "c" * 64,
                                                          "upstreamModel": "glm-5.3"}))))
        with self.assertRaisesRegex(PrivacyError, r"^the encrypted reply could not be "
                                                  r"opened: "):
            with client.request(self.MODEL, {"messages": []}):
                self.fail("a reply whose first chunk did not open was handed over")

    def test_a_redirect_of_the_preflight_is_not_followed_and_says_where(self):
        """The preflight carries the key, and httpx follows no redirect; but a 3xx read as
        "not JSON". Now it says where nano-gpt's relay pointed, its password not shown,
        and nothing is sent there or sealed after it (netguard.redirected)."""
        import httpx
        asked = []

        def preflight(request):
            asked.append(str(request.url))
            return httpx.Response(307, headers={
                "location": "https://bob:s3cret@elsewhere.example/preflight"})

        enclave = sealed.Enclave(sealed.relay_url(API_URL),
                                 verifier=lambda *_a: self.verified())
        client = sealed.PrivateModeClient(
            API_URL, "k", enclave=enclave,
            transport_factory=lambda key, route: httpx.MockTransport(
                lambda request: self.fail("the sealed request was sent")),
            preflight_client=httpx.Client(transport=httpx.MockTransport(preflight)))
        with self.assertRaisesRegex(PrivacyError, r"preflight redirected \(HTTP 307\) to "
                                                  r"https://…@elsewhere\.example/preflight, "
                                                  r"which was not followed") as raised:
            with client.request(self.MODEL, {"messages": []}):
                self.fail("a redirected preflight went on")
        self.assertNotIn("s3cret", str(raised.exception))
        self.assertEqual(asked, [sealed.relay_url(API_URL) + "/preflight"])

    def test_a_stream_cut_short_is_refused(self):
        import httpx
        body = b'data: {"id":"c1","choices":[{"delta":{"content":"Hi"}}]}\n\n'
        client, _ = self.make(lambda r: httpx.Response(
            200, headers={"x-nanogpt-private-mode": "tinfoil"}, content=body))
        session = PrivacySession(API_URL, "k", self.MODEL, self.MODEL,
                                 sealed_factory=lambda *a: client)
        llm = LLMClient(Config(os.path.join(tempfile.mkdtemp(), "c.json")))
        with self.assertRaisesRegex(LLMError, "ended before it was complete"):
            llm.stream(self.MODEL, [{"role": "user", "content": "hi"}], privacy=session)

    def test_an_unsealed_refusal_is_retried_once_after_attesting_again(self):
        import httpx
        attempts = []

        def handler(request):
            attempts.append(1)
            if len(attempts) == 1:
                return httpx.Response(400, json={"error": "missing_encrypted_body_header"})
            return httpx.Response(200, headers={"x-nanogpt-private-mode": "tinfoil"},
                                  content=self.stream_body())

        client, calls = self.make(handler)
        with client.request(self.MODEL, {"messages": []}) as response:
            response.read()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(calls["verify"], 2)

    def test_a_refusal_the_enclave_sealed_is_never_sent_again(self):
        """With the enclave's nonce on it the request went the encrypted way and may
        have run (and been paid for): the proxy never resends it
        (isMissingEncryptedBodyHeaderResponse), and neither do we."""
        import httpx
        attempts = []

        def handler(request):
            attempts.append(1)
            return httpx.Response(400, headers={"Ehbp-Response-Nonce": "ab" * 32},
                                  json={"error": "missing_encrypted_body_header"})

        client, calls = self.make(handler)
        with self.assertRaisesRegex(PrivacyError, "HTTP 400"):
            with client.request(self.MODEL, {"messages": []}) as response:
                response.read()
        self.assertEqual(len(attempts), 1)
        self.assertEqual(calls["verify"], 1)

    def test_a_failed_attestation_sends_nothing(self):
        def refuse():
            raise RuntimeError("bad measurement")

        client, _ = self.make(lambda r: self.fail("sent before attesting"),
                              verifier=refuse)
        with self.assertRaisesRegex(PrivacyError, "could not be attested"):
            with client.request(self.MODEL, {"messages": []}):
                pass

    def relay(self, listed, preflight_status=400):
        """A client whose relay lists `listed` and whose preflight answers
        `preflight_status`; [] for a list that cannot be read. Attesting fails the
        test: a retired model is never attested."""
        import httpx
        seen = []

        def relay(request):
            seen.append(f"{request.method} {request.url.path}")
            if request.url.path.endswith("/models"):
                if not listed:
                    return httpx.Response(503)
                return httpx.Response(200, json={"data": [{"id": i} for i in listed]})
            if preflight_status >= 400:
                return httpx.Response(preflight_status, json={"error": "nope"})
            return httpx.Response(200, json={"cacheScope": "c" * 64,
                                             "upstreamModel": "glm-5.3"})

        def verify(relay_url, secret):
            seen.append("attest")
            return self.verified()

        client = sealed.PrivateModeClient(
            API_URL, "k", enclave=sealed.Enclave(sealed.relay_url(API_URL), verifier=verify),
            transport_factory=lambda key, route: httpx.MockTransport(
                lambda r: self.fail("sent to a retired model")),
            preflight_client=httpx.Client(transport=httpx.MockTransport(relay)))
        return client, seen

    def test_a_model_off_the_list_is_retired_and_named_with_what_is_offered(self):
        client, seen = self.relay(["private/glm-5-3", "private/kimi-k3"])
        with self.assertRaisesRegex(ModelRetired, "no longer offered.*nothing was sent.*"
                                                  "choose another private model") as caught:
            client.check_offered("private/glm-5-3-flash")
        self.assertEqual(caught.exception.model, "private/glm-5-3-flash")
        self.assertEqual(caught.exception.offered, ["private/glm-5-3", "private/kimi-k3"])
        client.check_offered(self.MODEL)
        self.assertEqual(seen, ["GET /api/v1/private/tinfoil/models"] * 2,
                         "the public list, on the relay, and nothing attested")
        unread, _ = self.relay([])
        unread.check_offered("private/glm-5-3-flash")      # nothing known, nothing said

    def test_a_preflight_refusal_for_a_retired_model_says_so(self):
        client, _ = self.relay([self.MODEL])
        with self.assertRaises(ModelRetired):
            client._preflight("private/glm-5-3-flash", 10)
        # Still listed: the refusal is nano-gpt's own, said as before.
        with self.assertRaisesRegex(PrivacyError, r"refused the Private Mode request "
                                                  r"\(HTTP 400") as plain:
            client._preflight(self.MODEL, 10)
        self.assertNotIsInstance(plain.exception, ModelRetired)
        unread, _ = self.relay([])
        with self.assertRaises(PrivacyError) as unknown:
            unread._preflight("private/glm-5-3-flash", 10)
        self.assertNotIsInstance(unknown.exception, ModelRetired)

    def test_a_conversation_checks_the_list_before_attesting_once_per_model(self):
        client, seen = self.relay([self.MODEL], preflight_status=200)
        retired = "private/glm-5-3-flash"
        session = PrivacySession(API_URL, "k", retired, self.MODEL,
                                 sealed_factory=lambda *a: client)
        events = []
        session.listener = lambda event, model, detail: events.append((event, model))
        with self.assertRaises(ModelRetired):
            session.ensure(retired)
        self.assertEqual(events, [("attesting", retired), ("refused", retired),
                                  ("retired", retired)])
        self.assertNotIn("attest", seen)
        self.assertNotIn(retired, session.attestations)
        session.ensure(self.MODEL)
        session.ensure(self.MODEL)
        self.assertEqual(seen.count("GET /api/v1/private/tinfoil/models"), 2,
                         "listed once for each model, not before every request")

    def test_a_retired_models_request_sends_nothing_and_says_why(self):
        client, _ = self.relay([self.MODEL])
        retired = "private/glm-5-3-flash"
        session = PrivacySession(API_URL, "k", retired, retired,
                                 sealed_factory=lambda *a: client)
        llm = LLMClient(Config(os.path.join(tempfile.mkdtemp(), "c.json")))
        with self.assertRaisesRegex(LLMError, "no longer offered"):
            llm.stream(retired, [{"role": "user", "content": "secret"}], privacy=session)

    def test_one_retired_since_it_was_attested_is_said_at_the_preflight(self):
        listed = [self.MODEL]
        client, _ = self.relay(listed)
        session = PrivacySession(API_URL, "k", self.MODEL, self.MODEL,
                                 sealed_factory=lambda *a: client)
        session.ensure(self.MODEL)
        listed.clear()
        listed.append("private/kimi-k3")                 # gone from the list since
        events = []
        session.listener = lambda event, model, detail: events.append((event, detail))
        llm = LLMClient(Config(os.path.join(tempfile.mkdtemp(), "c.json")))
        with self.assertRaisesRegex(LLMError, "no longer offered"):
            llm.stream(self.MODEL, [{"role": "user", "content": "hi"}], privacy=session)
        retired = [d for e, d in events if e == "retired"]
        self.assertEqual(retired[0].offered, ["private/kimi-k3"])

    def test_bodies_are_shaped_per_family(self):
        body = sealed.shape_body({"model": "x", "messages": [], "temperature": 1,
                                  "extra": 1}, "private/kimi-k3", "kimi-k3")
        self.assertNotIn("temperature", body)
        self.assertNotIn("extra", body)
        gemma = sealed.shape_body({"messages": []}, "private/gemma4-31b:thinking",
                                  "gemma-4-31b")
        self.assertTrue(gemma["chat_template_kwargs"]["enable_thinking"])


# ---- RedPill's gateway, nano-gpt's words, and private/ models only sealed ------------

# What RedPill's gateway adds to an attestation (live, Nov 2026), its keys good to 2100.
GATEWAY = {"api_version": "aci/1", "service_capabilities": {"serving": "aggregator"},
           "attestation": {"workload_keyset": {"not_after": 4102444800}}}


class GatewayAttestation(unittest.TestCase):
    """What nano-gpt relays for its TEE/ models is RedPill's gateway, which passes each
    request on to the model's host: its quote is the gateway's, and the model's own
    enclave is not shown. It counted as a full attestation. From DA Vibe Manager."""

    def attest(self, extra=GATEWAY):
        return FakeNanoGpt(attestation_extra=extra).tee_client(API_URL, "k", TEXT).attest()

    def test_the_gateways_attestation_is_partial_and_says_why(self):
        attestation = self.attest()
        self.assertEqual(attestation.level, "partial")
        self.assertIn(privacy.GATEWAY_SHORTFALL, attestation.headline)
        self.assertEqual(attestation.fell_short,
                         [privacy.GATEWAY_SHORTFALL, privacy.RECEIPT_KEYS_LOOSE,
                          privacy.GPUS_LOOSE])
        self.assertIn("not that the model itself runs in an enclave", attestation.detail)
        self.assertEqual((attestation.gpus, attestation.tcb_status), (8, "UpToDate"),
                         "every other check stands")

    def test_either_of_its_marks_is_the_gateway(self):
        for extra in ({"api_version": "aci/1"},
                      {"service_capabilities": {"serving": "aggregator"}}):
            self.assertEqual(self.attest(extra).fell_short,
                             [privacy.GATEWAY_SHORTFALL, privacy.RECEIPT_KEYS_LOOSE,
                              privacy.GPUS_LOOSE])
        self.assertEqual(self.attest({}).fell_short,
                         [privacy.RECEIPT_KEYS_LOOSE, privacy.GPUS_LOOSE])

    def test_bound_by_its_own_statement_it_is_still_the_gateway(self):
        """RedPill's statement ties its receipt keys to the quote; the quote is still
        the gateway's, not the model's host's."""
        server = FakeNanoGpt(tied="statement", attestation_extra={
            key: GATEWAY[key] for key in ("api_version", "service_capabilities")})
        attestation = server.tee_client(API_URL, "k", TEXT).attest()
        self.assertEqual(attestation.fell_short,
                         [privacy.GATEWAY_SHORTFALL, privacy.GPUS_LOOSE])

    def test_keys_it_attests_that_have_expired_are_refused(self):
        expired = dict(GATEWAY, attestation={"workload_keyset": {"not_after": 1700000000}})
        with self.assertRaisesRegex(PrivacyError, "attested keys expired on 2023-11-14"):
            self.attest(expired)

    def test_strict_refuses_it_and_says_where_to_turn(self):
        server = FakeNanoGpt(attestation_extra=GATEWAY)
        strict = PrivacySession(API_URL, "k", TEXT, VISION, tee_factory=server.tee_client,
                                strict=True)
        with self.assertRaisesRegex(PrivacyError, "RedPill's gateway, not the model's "
                                                  "host.*strict attestation is on.*choose "
                                                  "a private/ model.*nothing was sent"):
            strict.ensure(TEXT)
        self.assertEqual(server.chat_posts, [])
        relaxed = PrivacySession(API_URL, "k", TEXT, VISION, tee_factory=FakeNanoGpt(
            attestation_extra=GATEWAY).tee_client)
        self.assertEqual(relaxed.ensure(TEXT).level, "partial")


# What a model's own attestation is when nano-gpt relays Chutes' for the relay's own
# nonce (live, Nov 10 2026: TEE/deepseek-v3.2).
RELAYED = {"attestation_type": "chutes", "nonce": "f9" * 32,
           "all_attestations": [{"intel_quote": "", "gpu_evidence": []}]}
TIMED_OUT = {"error": "RedPill attestation service took too long to respond. Please retry.",
             "code": "tee_attestation_upstream_timeout"}


@unittest.skipUnless(_has_cryptography(), "the cryptography package is not installed")
class GatewaysOwnReport(unittest.TestCase):
    """report=aci (nano-gpt, Nov 10 2026): RedPill's gateway's own report, whose quote
    binds the gateway's whole keyset - the receipt key and the keys that sign each
    reply's record - to a nonce of ours. Asked for beside the model's own report, each
    with its own nonce. From SealedLore's tests (Nov 10 2026); the gateway stays partial
    here, as it is wherever it answers (GATEWAY_SHORTFALL)."""

    @classmethod
    def setUpClass(cls):
        cls.instances = InstanceEvidence()

    def check(self, client, server, receipt_id="rcpt-1", **record):
        record.setdefault("body_hash", stream_hash(server.stream()))
        record.setdefault("sent_at", time.time())
        return client.check_reply("chatcmpl-42", receipt_id=receipt_id, **record)

    def test_the_gateways_report_binds_the_receipt_keys(self):
        server = FakeNanoGpt(aci="bound", receipts=True)
        client = server.tee_client(API_URL, "k", TEXT)
        attestation = client.attest()
        self.assertEqual(attestation.shortfalls,
                         [privacy.GATEWAY_SHORTFALL, privacy.GPUS_LOOSE],
                         "whole but for the gateway, and GPUs the quote does not name")
        self.assertIn("the gateway's quote binds its receipt keys, the signing key among "
                      "them", attestation.detail)
        self.assertIn("not that the model itself runs in an enclave", attestation.detail)
        self.assertEqual((attestation.gpus, attestation.tcb_status), (8, "UpToDate"),
                         "the model's own report is checked as ever")
        self.assertEqual(attestation.signing_address, address_of(KEY).lower())
        self.assertEqual(attestation.signers, (address_of(KEY).lower(),))
        self.assertIsNotNone(client.keyset)
        state, detail = self.check(client, server)
        self.assertEqual(state, privacy.VERIFIED, detail)
        self.assertIn("RedPill's receipt for it holds", detail)
        nonces = [r["params"]["nonce"] for r in server.reports]
        self.assertEqual(len(nonces), 2)
        self.assertEqual(len(set(nonces)), 2, "a fresh nonce for each")
        self.assertTrue(all(len(n) == 64 and n == n.lower() and int(n, 16) >= 0
                            for n in nonces))
        aci = [r for r in server.reports if r["params"].get("report") == "aci"]
        self.assertEqual(len(aci), 1)
        self.assertTrue(all(r["timeout"] == privacy.ATTESTATION_TIMEOUT_SECONDS == 90
                            for r in server.reports), "Chutes' evidence can take a minute")

    def test_a_record_signed_by_another_of_the_gateways_bound_keys_holds(self):
        """Live, every model's signing key was one of the gateway's two e2ee keys."""
        server = FakeNanoGpt(aci="bound", receipts=True)
        server.keyset["e2ee_public_keys"].append(
            {"key_id": "dstack-kms-e2ee-v2", "algo": "secp256k1-aes-256-gcm-hkdf-sha256",
             "public_key": e2ee_public_key(9)})
        client = server.tee_client(API_URL, "k", TEXT)
        self.assertEqual(len(client.attest().signers), 2)
        server.signer = 9
        state, detail = self.check(client, server)
        self.assertEqual(state, privacy.VERIFIED, detail)
        self.assertIn(address_of(9), detail)
        server.signer = 1
        state, detail = self.check(client, server)
        self.assertEqual(state, privacy.FAILED)
        self.assertIn("not any key the attestation bound", detail)

    def test_a_gateway_report_for_another_nonce_is_refused(self):
        server = FakeNanoGpt(aci="unbound")
        with self.assertRaisesRegex(PrivacyError, "gateway did not bind its keys to our "
                                                  "nonce"):
            server.tee_client(API_URL, "k", TEXT).attest()
        session = session_for(FakeNanoGpt(aci="unbound"))
        with self.assertRaisesRegex(PrivacyError, "nothing was sent"):
            session.ensure(TEXT)

    def test_its_keys_past_their_time_are_refused(self):
        server = FakeNanoGpt(aci="bound", not_after=1_700_000_000)
        with self.assertRaisesRegex(PrivacyError, "attested keys expired on 2023-11-14"):
            server.tee_client(API_URL, "k", TEXT).attest()

    def test_a_time_that_is_no_whole_number_of_seconds_leaves_the_keys_unused(self):
        """Only a whole number of seconds in the past refuses (the DA apps' rule): a
        bool, which Python counts as an integer, a fraction or text leaves the receipt
        keys unused, short of "receipt keys expired", as a keyset that names no time
        does. A fraction in the past was refused here, unlike the other apps."""
        for not_after in (True, 1_700_000_000.5, "1700000000", None):
            with self.subTest(not_after=not_after):
                client = FakeNanoGpt(aci="bound", not_after=not_after).tee_client(
                    API_URL, "k", TEXT)
                attestation = client.attest()
                self.assertIn("receipt keys expired", attestation.shortfalls)
                self.assertIsNone(client.keyset)

    def test_without_the_gateways_report_the_receipt_keys_are_named_short(self):
        # A 400 (Chutes or Tinfoil alone), and the plain report given for report=aci,
        # as before nano-gpt offered the gateway's.
        for server in (FakeNanoGpt(aci="400", tied="e2ee"), FakeNanoGpt(tied="e2ee"),
                       FakeNanoGpt(tied="e2ee", attestation_extra=GATEWAY)):
            attestation = server.tee_client(API_URL, "k", TEXT).attest()
            self.assertIn(privacy.RECEIPT_KEYS_LOOSE, attestation.shortfalls)
            self.assertEqual(attestation.signers, (address_of(KEY).lower(),))

    def test_a_gateway_whose_keys_do_not_hold_the_signing_key_counts_for_nothing(self):
        server = FakeNanoGpt(aci="bound", tied="none")
        client = server.tee_client(API_URL, "k", TEXT)
        attestation = client.attest()
        self.assertEqual(attestation.shortfalls,
                         [privacy.RECEIPT_KEYS_LOOSE, privacy.GPUS_LOOSE])
        self.assertIn("the gateway's attested keys do not include the signing key",
                      attestation.detail)
        self.assertIsNone(client.keyset)
        self.assertEqual(attestation.signers, (address_of(KEY).lower(),))

    def test_the_gateway_stands_in_for_a_model_whose_own_evidence_was_relayed(self):
        """Live, TEE/deepseek-v3.2: its own report is Chutes' for the relay's nonce,
        its replies RedPill's, with receipts. Refused before."""
        server = ShapedNanoGpt(lambda nonce: (200, RELAYED), aci="bound", receipts=True)
        client = server.tee_client(API_URL, "k", "TEE/deepseek-v3.2")
        attestation = client.attest()
        self.assertEqual(attestation.level, "partial")
        self.assertEqual(attestation.shortfalls,
                         [privacy.GATEWAY_SHORTFALL, "no GPU evidence"])
        self.assertIn("relayed for a nonce not ours: the gateway that answers it is "
                      "attested instead", attestation.detail)
        self.assertIn("no GPU evidence", attestation.summary)
        self.assertEqual(attestation.signing_address, "")
        self.assertEqual(attestation.signers, (address_of(KEY).lower(),))
        state, detail = self.check(client, server)
        self.assertEqual(state, privacy.VERIFIED, detail)
        self.assertIn("RedPill's receipt for it holds", detail)
        # Without the gateway, refused as before.
        alone = ShapedNanoGpt(lambda nonce: (200, RELAYED), aci="400")
        with self.assertRaisesRegex(PrivacyError, "nonce the relay chose"):
            alone.tee_client(API_URL, "k", "TEE/deepseek-v3.2").attest()

    def test_gpus_not_tied_to_the_quote_change_nothing_strict_refuses(self):
        """GPUS_LOOSE turns no banner amber that was green among the shapes nano-gpt's
        TEE/ models attest in (live, Nov 2026): every one RedPill serves fell short for
        the gateway already, so Strict refused it already; a Chutes instance's quote
        binds its GPU evidence's nonce, so its GPUs are its own, and a model Chutes
        alone serves stays whole."""
        marks = {key: GATEWAY[key] for key in ("api_version", "service_capabilities")}
        shapes = {
            "RedPill's, with the gateway's report": FakeNanoGpt(
                aci="bound", attestation_extra=marks),
            "RedPill's, without the gateway's report": FakeNanoGpt(
                aci="400", tied="e2ee", attestation_extra=marks),
            "through the gateway alone": ShapedNanoGpt(lambda nonce: (200, RELAYED),
                                                       aci="bound"),
            "Chutes first, with the gateway": ShapedNanoGpt(
                lambda nonce: (200, self.instances.body(nonce)), aci="bound"),
        }
        for what, server in shapes.items():
            lacked = server.tee_client(API_URL, "k", "TEE/x").attest().fell_short
            self.assertIn(privacy.GATEWAY_SHORTFALL, lacked, what)
            self.assertTrue([w for w in lacked if w != privacy.GPUS_LOOSE], what)
        chutes = ShapedNanoGpt(lambda nonce: (200, self.instances.body(nonce)))
        attestation = chutes.tee_client(API_URL, "k", "TEE/kimi-k3").attest()
        self.assertEqual((attestation.level, attestation.fell_short), ("full", []))

    def test_through_the_gateway_alone_a_reply_without_a_receipt_is_not_verified(self):
        """The gateway's signature on a reply's record says only that the reply passed
        through it; the receipt is its word that the model's own enclave answered. A
        record with no receipt was "verified" all the same, as for a model attested in
        its own right. From SealedLore (dd39efc, Nov 11 2026)."""
        bare = ShapedNanoGpt(lambda nonce: (200, RELAYED), aci="bound")
        client = bare.tee_client(API_URL, "k", "TEE/deepseek-v3.2")
        client.attest()
        self.assertTrue(client.receipt_required)
        state, detail = self.check(client, bare)
        self.assertEqual(state, privacy.UNCHECKED, detail)
        self.assertIn("it came with no receipt, and through RedPill's gateway alone only "
                      "a receipt says the model's own enclave answered it", detail)
        # Without the bytes to compare either: still not on the signature alone.
        self.assertEqual(self.check(client, bare, body_hash=None)[0], privacy.UNCHECKED)
        # A receipt the attested keys cannot be held to is none either.
        undated = ShapedNanoGpt(lambda nonce: (200, RELAYED), aci="bound", receipts=True,
                                not_after=None)
        client = undated.tee_client(API_URL, "k", "TEE/deepseek-v3.2")
        client.attest()
        self.assertIsNone(client.keyset)
        state, detail = self.check(client, undated)
        self.assertEqual(state, privacy.UNCHECKED, detail)
        self.assertIn("its receipt could not be read under the attested keys", detail)
        # A model attested itself needs none: its own key signed the record.
        itself = FakeNanoGpt(aci="bound")
        client = itself.tee_client(API_URL, "k", TEXT)
        client.attest()
        self.assertFalse(client.receipt_required)
        self.assertEqual(self.check(client, itself, receipt_id=None)[0], privacy.VERIFIED)

    def test_the_receipt_rule_goes_once_the_model_attests_in_its_own_right(self):
        """Set by the gateway standing in, and cleared at the start of every
        attestation: the model's own report answering again is the model attested."""
        shape = {"body": RELAYED}

        def respond(nonce):
            if shape["body"] is RELAYED:
                return 200, RELAYED
            report = bytes.fromhex(address_of(KEY).lower()[2:]) + bytes(12) + \
                bytes.fromhex(nonce)
            return 200, {"signing_address": address_of(KEY).lower(),
                         "intel_quote": fake_quote(report),
                         "nvidia_payload": json.dumps({"nonce": nonce,
                                                       "evidence_list": []})}

        server = ShapedNanoGpt(respond, aci="bound")
        client = server.tee_client(API_URL, "k", "TEE/qwen3.6-27b")
        client.attest()
        self.assertTrue(client.receipt_required)
        shape["body"] = None
        client.attest()
        self.assertFalse(client.receipt_required)
        self.assertEqual(self.check(client, server, receipt_id=None)[0], privacy.VERIFIED)

    def test_strict_refuses_a_model_attested_through_the_gateway(self):
        server = ShapedNanoGpt(lambda nonce: (200, RELAYED), aci="bound", receipts=True)
        strict = PrivacySession(API_URL, "k", "TEE/deepseek-v3.2", VISION, uses=("text",),
                                tee_factory=server.tee_client, strict=True)
        with self.assertRaisesRegex(PrivacyError, "RedPill's gateway, not the model's host, "
                                                  "no GPU evidence.*choose a private/ "
                                                  "model.*nothing was sent"):
            strict.ensure("TEE/deepseek-v3.2")

    def test_a_slow_attestation_is_asked_again_with_a_new_nonce_then_the_gateway_stands_in(
            self):
        asked = []

        def once(nonce):
            asked.append(nonce)
            return (504, TIMED_OUT) if len(asked) == 1 else (200, RELAYED)

        ShapedNanoGpt(once, aci="bound").tee_client(API_URL, "k", "TEE/x").attest()
        self.assertEqual(len(asked), 2)
        self.assertNotEqual(asked[0], asked[1])
        # Live, TEE/qwen3.6-27b: its own report always times out.
        always = ShapedNanoGpt(lambda nonce: (504, TIMED_OUT), aci="bound")
        attestation = always.tee_client(API_URL, "k", "TEE/qwen3.6-27b").attest()
        self.assertEqual(attestation.shortfalls,
                         [privacy.GATEWAY_SHORTFALL, "no GPU evidence"])
        self.assertIn("its own attestation timed out: the gateway that answers it is "
                      "attested instead", attestation.detail)
        self.assertEqual(len(always.plain_reports()), 2, "asked once more, no more")
        with self.assertRaisesRegex(PrivacyError, "HTTP 504.*provider's side"):
            ShapedNanoGpt(lambda nonce: (504, TIMED_OUT)).tee_client(
                API_URL, "k", "TEE/qwen3.6-27b").attest()

    def test_a_rate_limited_report_refuses_however_good_the_gateways(self):
        """Live (Nov 10 2026), nano-gpt rate-limited TEE/glm-5.2's own report, and
        SealedLore's rule attested it through the gateway: Chutes answers it first, and
        none of its instances would have been attested. Refused, as before, as a 429 is:
        on the provider's side."""
        asked = threading.Event()

        class Limited(ShapedNanoGpt):
            def get(self, url, params=None, *args, **kwargs):
                answer = super().get(url, params, *args, **kwargs)
                if (params or {}).get("report") == "aci":
                    asked.set()
                return answer

        def limited(nonce):
            self.assertTrue(asked.wait(20), "the gateway's report was had, and good")
            return 429, {"error": "Rate limit exceeded"}

        server = Limited(limited, aci="bound")
        with self.assertRaisesRegex(PrivacyError, "HTTP 429: Rate limit exceeded.*"
                                                  "provider's side.*tried again"):
            server.tee_client(API_URL, "k", "TEE/glm-5.2").attest()

    def test_the_gateway_stands_in_for_nothing_else(self):
        """Only a relayed report or a 504 asked again: a 400, a 502 or 503, a body
        holding nothing to check refuse as they did."""
        for status, body in ((400, {"error": "no attestation for this model"}),
                             (502, {"error": "Bad gateway"}), (503, {"error": "down"}),
                             (200, {"novel": 1}), (200, {"error": "unavailable"})):
            server = ShapedNanoGpt(lambda nonce, s=status, b=body: (s, b), aci="bound")
            with self.assertRaises(PrivacyError, msg=f"{status} {body}"):
                server.tee_client(API_URL, "k", "TEE/glm-5.2").attest()

    def test_a_chutes_model_with_the_gateway_checks_the_replies_redpill_answers(self):
        """Chutes answers first and signs nothing; a reply RedPill answers instead names
        its receipt, checked against the gateway's bound keys."""
        server = ShapedNanoGpt(lambda nonce: (200, self.instances.body(nonce)),
                               aci="bound", receipts=True)
        client = server.tee_client(API_URL, "k", "TEE/glm-5.1")
        attestation = client.attest()
        self.assertEqual(attestation.instances, 2)
        self.assertEqual(attestation.gpus, 16)
        self.assertEqual(attestation.shortfalls, [privacy.GATEWAY_SHORTFALL],
                         "a request may be answered by RedPill's gateway")
        self.assertIn("a reply RedPill's gateway answers instead is checked against its "
                      "attested keys", attestation.detail)
        self.assertIn("the instances sign no replies", attestation.detail)
        state, detail = self.check(client, server)
        self.assertEqual(state, privacy.VERIFIED, detail)
        looked_up = len(server.lookups)
        state, detail = self.check(client, server, receipt_id=None)
        self.assertEqual(state, privacy.UNCHECKED)
        self.assertIn("signs no replies", detail)
        self.assertEqual(len(server.lookups), looked_up, "Chutes' reply is not looked up")
        # Chutes alone (report=aci answers 400): whole, its replies unsigned as before.
        alone = ShapedNanoGpt(lambda nonce: (200, self.instances.body(nonce)))
        client = alone.tee_client(API_URL, "k", "TEE/kimi-k3")
        attestation = client.attest()
        self.assertEqual((attestation.level, attestation.signers), ("full", ()))
        self.assertEqual(self.check(client, alone)[0], privacy.UNCHECKED)
        self.assertEqual(alone.lookups, [])

    def test_a_chutes_model_whose_gateway_could_not_be_asked_falls_short(self):
        """Live (Nov 10 2026), report=aci was rate-limited for TEE/glm-5.1, which then
        read whole: better than with the gateway's report, which names the gateway that
        may answer it. Only a 400 - RedPill does not serve it - leaves it whole."""
        for aci in ("429", "ignored"):
            server = ShapedNanoGpt(lambda nonce: (200, self.instances.body(nonce)), aci=aci)
            attestation = server.tee_client(API_URL, "k", "TEE/glm-5.1").attest()
            self.assertEqual(attestation.shortfalls, [privacy.GATEWAY_UNCHECKED], aci)
            self.assertIn("nano-gpt gave no report of RedPill's gateway", attestation.detail)

    def test_strict_attests_again_only_after_a_reply_the_bound_keys_were_to_sign(self):
        chutes = privacy.Attestation(model="TEE/glm-5.1", kind=privacy.TEE,
                                     signers=("0xab",), instances=2)
        self.assertFalse(privacy._signs(chutes, None), "Chutes answered: nothing signed")
        self.assertTrue(privacy._signs(chutes, "rcpt-1"), "RedPill answered instead")
        gateway = privacy.Attestation(model="TEE/x", kind=privacy.TEE, signers=("0xab",))
        self.assertTrue(privacy._signs(gateway, None))
        self.assertFalse(privacy._signs(privacy.Attestation(model="TEE/kimi-k3",
                                                            kind=privacy.TEE,
                                                            instances=2), "rcpt-1"))

    def test_neither_report_is_asked_with_a_replys_route(self):
        """The route a reply names goes with the lookup of its record, as SealedLore
        sends it; an attestation is made for whatever answers next, and a route that
        has expired makes nano-gpt answer it with a 400."""
        server = FakeNanoGpt(aci="bound", receipts=True)
        client = server.tee_client(API_URL, "k", TEXT)
        client.attest()
        self.assertEqual(self.check(client, server, route="r2")[0], privacy.VERIFIED)
        client.attest()
        self.assertEqual(server.lookups[-1].get("X-TEE-Verification-Route"), "r2")
        self.assertEqual(len(server.reports), 4)
        self.assertFalse(any("X-TEE-Verification-Route" in r["headers"]
                             for r in server.reports))

    def test_the_details_name_every_key_a_reply_may_be_signed_by(self):
        server = ShapedNanoGpt(lambda nonce: (200, RELAYED), aci="bound")
        session = PrivacySession(API_URL, "k", "TEE/deepseek-v3.2", VISION, uses=("text",),
                                 tee_factory=server.tee_client)
        session.ensure("TEE/deepseek-v3.2")
        self.assertIn(f"signing key {address_of(KEY).lower()}", session.details())


@unittest.skipUnless(_has_cryptography(), "the cryptography package is not installed")
class ShortfallsSayWhatTheyCost(unittest.TestCase):
    """Every shortfall has a tooltip saying what it costs, with the meaning every DA app
    gives it (the DA apps' security standard, Nov 2026; SealedLore's SHORTFALL_TIPS)."""

    def test_every_shortfall_the_checks_name_has_its_words(self):
        import inspect
        import re

        source = inspect.getsource(privacy)
        named = set(re.findall(r'fall_short\("([^"{]+)"\)', source))
        named |= {privacy.GATEWAY_SHORTFALL, privacy.GATEWAY_UNCHECKED,
                  privacy.RECEIPT_KEYS_LOOSE, privacy.GPUS_LOOSE}
        self.assertGreaterEqual(len(named), 9)
        for what in named:
            with self.subTest(what=what):
                self.assertIn(what, privacy.SHORTFALL_TIPS)
                self.assertGreater(len(privacy.SHORTFALL_TIPS[what]), len(what) + 20)

    def test_what_an_attestation_lacked_is_said_in_order_and_intels_words_as_given(self):
        attestation = privacy.Attestation(
            model=TEXT, kind=privacy.TEE, level="partial",
            shortfalls=[privacy.GPUS_LOOSE, "Intel TCB OutOfDate", "unforeseen"])
        tips = privacy.shortfall_tips(attestation)
        self.assertTrue(tips[0].startswith("GPUs not tied to the quote: "))
        self.assertTrue(tips[1].startswith("Intel TCB OutOfDate: Intel rates the machine "
                                           "below up to date"))
        self.assertEqual(tips[2], "unforeseen")
        e2ee = privacy.Attestation(model="private/x", kind=privacy.E2EE, level="full",
                                   latest_release="v0.0.180", release_checked=True)
        self.assertEqual(privacy.shortfall_tips(e2ee), [
            "An older release: the enclave runs a release older than the latest "
            "(v0.0.180), whose fixes it may lack."])
        self.assertEqual(privacy.shortfall_tips(privacy.Attestation(
            model=TEXT, kind=privacy.TEE, level="full", release_checked=True)), [])


class WhatWasAttested(unittest.TestCase):
    """SealedLore's author, Nov 11 2026: "always make clear to the user what is actually
    happening and if it is properly attested or not". RedPill's gateway is not the
    machine that runs the model; Chutes' instances sign no replies. Every attestation
    says which it was, and what that leaves to someone's word (9af15c1)."""

    MARKS = {key: GATEWAY[key] for key in ("api_version", "service_capabilities")}

    @classmethod
    def setUpClass(cls):
        cls.instances = InstanceEvidence()

    def attest(self, server, model="TEE/x"):
        return server.tee_client(API_URL, "k", model).attest()

    def test_redpills_gateway_is_named_as_what_was_attested(self):
        for what, server in (
                ("its own report", FakeNanoGpt(aci="bound")),
                ("its marks, no report of its own",
                 FakeNanoGpt(aci="400", tied="e2ee", attestation_extra=self.MARKS)),
                ("RedPill's own statement", FakeNanoGpt(tied="statement")),
                ("standing in alone",
                 ShapedNanoGpt(lambda nonce: (200, RELAYED), aci="bound"))):
            attestation = self.attest(server)
            self.assertEqual(attestation.attested, "gateway", what)
            self.assertTrue(attestation.headline.startswith("TEE gateway attested ("),
                            what)
            said = privacy.what_was_attested(attestation)
            self.assertTrue(said.startswith("Attested: RedPill's TEE gateway, which passes "
                                            "this model's requests on to the machine that "
                                            "runs it."), what)
            self.assertIn("That machine is not attested by this app: that it is a "
                          "verified TEE is the gateway's word, in each reply's signed "
                          "receipt.", said)
            self.assertIn("Your text passes nano-gpt's servers in the clear on the way",
                          said)
            self.assertNotIn("in the clear", privacy.what_was_attested(attestation,
                                                                       clear=False))

    def test_chutes_instances_are_named_and_that_they_sign_no_replies(self):
        alone = self.attest(ShapedNanoGpt(lambda nonce: (200, self.instances.body(nonce))),
                            "TEE/kimi-k3")
        self.assertEqual((alone.attested, alone.headline), ("instances", "TEE attested"))
        said = privacy.what_was_attested(alone)
        self.assertIn("Attested: each of the 2 instances this model's provider listed. "
                      "They sign no replies, so nothing shows which machine answered a "
                      "request", said)
        self.assertNotIn("RedPill's gateway", said)
        first = self.attest(ShapedNanoGpt(lambda nonce: (200, self.instances.body(nonce)),
                                          aci="bound"), "TEE/glm-5.1")
        self.assertEqual(first.attested, "instances")
        self.assertIn("RedPill's gateway, attested too, answers it now and then",
                      privacy.what_was_attested(first))

    def test_one_enclave_not_known_to_be_a_gateway_is_said_as_such(self):
        attestation = self.attest(FakeNanoGpt())
        self.assertEqual(attestation.attested, "enclave")
        self.assertEqual(attestation.headline, "TEE attested (receipt keys not in the "
                                               "quote, GPUs not tied to the quote)")
        self.assertTrue(privacy.what_was_attested(attestation).startswith(
            "Attested: the enclave whose key signs this model's replies."))

    def test_an_end_to_end_encrypted_enclave_or_an_unnamed_one_says_nothing_of_it(self):
        sealed_one = privacy.Attestation(model="private/glm-5-3", kind=privacy.E2EE)
        self.assertEqual(privacy.what_was_attested(sealed_one), "")
        self.assertEqual(sealed_one.headline, "End-to-end encrypted")
        unnamed = privacy.Attestation(model="TEE/x", kind=privacy.TEE)
        self.assertEqual((privacy.what_was_attested(unnamed), unnamed.headline),
                         ("", "TEE attested"))
        self.assertEqual(privacy.what_was_attested(None), "")

    def test_the_details_lead_with_what_was_attested(self):
        server = FakeNanoGpt(aci="bound")
        session = PrivacySession(API_URL, "k", TEXT, VISION, uses=("text",),
                                 tee_factory=server.tee_client)
        session.ensure(TEXT)
        details = session.details()
        headline, what, detail = details.splitlines()[1:4]
        self.assertTrue(headline.strip().startswith("TEE gateway attested ("))
        self.assertTrue(what.strip().startswith("Attested: RedPill's TEE gateway"))
        self.assertIn("the gateway's quote binds its receipt keys", detail)
        chutes = ShapedNanoGpt(lambda nonce: (200, self.instances.body(nonce)))
        session = PrivacySession(API_URL, "k", "TEE/kimi-k3", VISION, uses=("text",),
                                 tee_factory=chutes.tee_client)
        session.ensure("TEE/kimi-k3")
        self.assertIn("They sign no replies", session.details())

    def test_nothing_says_every_tee_reply_is_signed(self):
        """Chutes signs none: a TEE/ model's description, the caveats and the badge of
        a reply on its way said each was signed or its signature checked."""
        for said in (privacy.describe(TEXT)[1], privacy.receiving_badge(privacy.TEE)[2]):
            self.assertNotIn("replies are signed", said)
            self.assertIn("where its provider signs one", said)
        session = PrivacySession(API_URL, "k", TEXT, VISION, uses=("text",))
        tee = session.caveats()[0]
        self.assertIn("Chutes signs none, so its replies read not verified", tee)
        self.assertIn("that the GPUs NVIDIA vouched for are the attested machine's", tee)


# RedPill's record of a gateway session with Tinfoil's router, as api.redpill.ai serves
# one (SealedLore's tests, Nov 11 2026): the receipt's served_at, 1_800_000_000, is inside.
TINFOIL = {
    "api_version": "aci/1",
    "upstream_name": "tinfoil",
    "verifier_id": "private-ai-verifier/tinfoil/v1",
    "claims": {"extra": {"evidence_scope": "router"},
               "no_unattested_accelerators": {"status": "unknown"}},
    "established_at": 1_799_999_000,
    "expires_at": 1_800_002_600,
}


def tinfoil_now():
    """TINFOIL's record with its session around now: for a reply sent, served and
    checked by the clock, as the app sends and checks one."""
    now = int(time.time())
    return dict(TINFOIL, established_at=now - 1000, expires_at=now + 2600)


class OneAnswer:
    """A requests transport adapter that answers every request with one response and
    keeps the requests it was sent: for a real netguard session, with no network."""

    def __init__(self, status=200, headers=None, body=b""):
        self.status, self.headers, self.body = status, headers or {}, body
        self.sent = []

    def send(self, request, **_kwargs):
        import io
        import requests
        from requests.structures import CaseInsensitiveDict
        self.sent.append(request)
        response = requests.models.Response()
        response.status_code = self.status
        response.headers = CaseInsensitiveDict(self.headers)
        response.raw = io.BytesIO(self.body)
        response.url, response.request = request.url, request
        return response

    def close(self):
        pass


@unittest.skipUnless(_has_cryptography(), "the cryptography package is not installed")
class ProviderBehindAReply(unittest.TestCase):
    """SealedLore 44e145d (Nov 11 2026): after a TEE/ reply whose receipt holds under the
    attested keys, RedPill's public record of the gateway's session names the provider
    that ran the model - looked up from api.redpill.ai with no key, believed only as the
    signed receipt names it, never for a model Chutes serves, and never changing the
    reply's state."""

    def setUp(self):
        patch = mock.patch.object(privacy, "_records", {})
        patch.start()
        self.addCleanup(patch.stop)

    def named(self, server, model=TEXT, receipt_id="rcpt-1"):
        # Served inside the session TINFOIL's record names, sent just before.
        server.served_at = SERVED
        client = server.tee_client(API_URL, "k", model)
        client.attest()
        return client, client.check("chatcmpl-42", receipt_id=receipt_id,
                                    body_hash=stream_hash(server.stream()),
                                    name_upstream=True, sent_at=SENT)

    def test_a_reply_names_its_provider_by_redpills_record_read_once_a_session(self):
        server = FakeNanoGpt(aci="bound", receipts=True, record=TINFOIL)
        client, found = self.named(server)
        self.assertEqual(found.state, privacy.VERIFIED, found.detail)
        upstream = found.upstream
        self.assertEqual((upstream.name, upstream.scope, upstream.gpus, upstream.model),
                         ("tinfoil", "router", "unknown", "m"))
        self.assertEqual(privacy.upstream_label(upstream), "Tinfoil")
        words = privacy.upstream_words(upstream)
        self.assertIn("Run by Tinfoil (as m): RedPill's record of its gateway's session says "
                      "its verifier (private-ai-verifier/tinfoil/v1) checked its router",
                      words)
        self.assertIn("RedPill's record does not say whether every GPU on it is attested", words)
        self.assertIn("That is RedPill's word, fetched from api.redpill.ai and matched to "
                      "the receipt the attested gateway signed", words)
        asked = server.records_asked
        self.assertEqual([a["url"] for a in asked],
                         [privacy.SESSION_RECORDS + server.session_id])
        self.assertTrue(asked[0]["url"].startswith("https://api.redpill.ai/v1/aci/"
                                                   "sessions/"))
        self.assertEqual(asked[0]["headers"], {}, "no key goes to RedPill")
        self.assertTrue(asked[0]["stream"], "read a piece at a time")
        # The next reply in the same session reads no record again; one not asked to
        # name its provider asks nothing of RedPill at all.
        again = client.check("chatcmpl-42", receipt_id="rcpt-1",
                             body_hash=stream_hash(server.stream()), name_upstream=True,
                             sent_at=SENT)
        self.assertEqual(again.upstream.name, "tinfoil")
        self.assertEqual(client.check_reply("chatcmpl-42", receipt_id="rcpt-1",
                                            body_hash=stream_hash(server.stream()),
                                            sent_at=SENT)[0],
                         privacy.VERIFIED)
        self.assertIsNone(client.check("chatcmpl-42", receipt_id="rcpt-1",
                                       sent_at=SENT).upstream)
        self.assertEqual(len(server.records_asked), 1)

    def test_the_gpu_claim_is_read_by_its_new_name_or_its_old_one(self):
        said = {"asserted": "RedPill's verifier found no GPU or NVSwitch on it outside its "
                            "attestation",
                "refuted": "RedPill's record says a GPU or NVSwitch on it is not attested"}
        asserted, refuted = {"status": "asserted"}, {"status": "refuted"}
        for claims, gpus in (({"no_unattested_accelerators": asserted}, "asserted"),
                             # a gateway from before RedPill renamed it
                             ({"gpu_attested": asserted}, "asserted"),
                             ({"no_unattested_accelerators": refuted, "gpu_attested": asserted},
                              "refuted")):
            with self.subTest(claims=claims):
                record = dict(TINFOIL, claims={"extra": {"evidence_scope": "router"}, **claims})
                _client, found = self.named(FakeNanoGpt(aci="bound", receipts=True,
                                                        record=record))
                self.assertEqual(found.state, privacy.VERIFIED, found.detail)
                self.assertEqual(found.upstream.gpus, gpus)
                self.assertIn(said[gpus], privacy.upstream_words(found.upstream))

    def test_a_provider_label_is_redpills_name_without_its_number(self):
        self.assertEqual(privacy.upstream_label(privacy.TeeUpstream(name="phala-244")),
                         "Phala")
        self.assertEqual(privacy.upstream_label(privacy.TeeUpstream(name="near-ai")),
                         "NEAR AI")
        self.assertEqual(privacy.upstream_label(privacy.TeeUpstream(name="somebody-new")),
                         "somebody-new")
        words = privacy.upstream_words(privacy.TeeUpstream(
            name="phala-244", scope="model_instance", gpus="asserted"))
        self.assertIn("checked the machine that ran the model; RedPill's verifier found no GPU "
                      "or NVSwitch on it outside its attestation", words)

    def test_a_record_that_cannot_be_read_or_believed_names_nobody(self):
        """Never a failed reply: the state is the gateway's check, and stands."""
        for server, note in (
                ({"record_body": b'{"upstream_name": "chutes"}'},
                 "is not the one the receipt names"),
                ({"record_length": "3424330"}, "3,424 KB, more than is read for one reply"),
                ({"record_body": b" " * (privacy.SESSION_RECORD_MAX_BYTES + 1)},
                 "more than is read for one reply"),
                ({"record_status": 503}, "api.redpill.ai answered HTTP 503"),
                ({"record_body": b"not json"}, "RedPill's record could not be read"),
                # Nested past what Python reads: still a note, not a failed check.
                ({"record_body": b"[" * 100_000 + b"]" * 100_000},
                 "RedPill's record could not be read")):
            with self.subTest(note=note):
                privacy._records.clear()
                fake = FakeNanoGpt(aci="bound", receipts=True, record=TINFOIL, **server)
                _client, found = self.named(fake)
                self.assertEqual(found.state, privacy.VERIFIED)
                self.assertEqual(found.upstream.name, "")
                self.assertIn(note, found.upstream.note)
                self.assertEqual(privacy._records, {}, "nothing kept of it")
                words = privacy.upstream_words(found.upstream)
                self.assertTrue(words.startswith("The provider that ran it was not named: "))
                self.assertIn(note, words)

    def test_a_reply_served_outside_the_session_its_receipt_names_names_nobody(self):
        stale = dict(TINFOIL, expires_at=1_799_999_500)
        _client, found = self.named(FakeNanoGpt(aci="bound", receipts=True, record=stale))
        self.assertEqual(found.state, privacy.VERIFIED)
        self.assertIn("served outside the session", found.upstream.note)

    def test_a_model_chutes_serves_is_never_looked_up(self):
        """A Chutes instance has a session of its own, 3.4 MB for TEE/deepseek-v3.2, and
        replies spread over the instances: megabytes nearly every message."""
        instances = InstanceEvidence()
        server = ShapedNanoGpt(lambda nonce: (200, instances.body(nonce)), aci="bound",
                               receipts=True, record=TINFOIL)
        _client, found = self.named(server, model="TEE/glm-5.1")
        self.assertEqual(found.state, privacy.VERIFIED, "RedPill answered this one")
        self.assertEqual(found.upstream.name, "")
        self.assertIn("not looked up for a model Chutes serves", found.upstream.note)
        self.assertEqual(server.records_asked, [])

    def test_a_session_named_by_a_receipt_not_read_is_never_looked_up(self):
        server = FakeNanoGpt(tied="none", receipts=True, record=TINFOIL)
        _client, found = self.named(server)
        self.assertEqual(found.state, privacy.VERIFIED)
        self.assertIn("its receipt was not read under the attested keys", found.upstream.note)
        self.assertEqual(server.records_asked, [])

    def test_a_reply_short_of_signed_names_nobody_and_asks_nothing(self):
        for server in (FakeNanoGpt(aci="bound", receipts=True, record=TINFOIL, signer=1),
                       FakeNanoGpt(aci="bound", receipts=True, record=TINFOIL,
                                   signature_status=500)):
            _client, found = self.named(server)
            self.assertIn(found.state, (privacy.FAILED, privacy.UNCHECKED))
            self.assertIsNone(found.upstream)
            self.assertEqual(server.records_asked, [])

    def test_at_most_sixty_four_records_are_kept(self):
        class Records:
            def __init__(self):
                self.asked = 0

            def get(self, url, timeout=None, stream=False):
                self.asked += 1
                return FakeResponse(200, None, content=json.dumps(by_id[url[-64:]]).encode())

        by_id = {}
        for n in range(privacy.SESSION_RECORDS_KEPT + 1):
            record = dict(TINFOIL, upstream_name=f"phala-{n}")
            by_id[hashlib.sha256(canonical(record)).hexdigest()] = record
        ids, session = list(by_id), Records()
        for session_id in ids:
            privacy._session_record(session, session_id)
        self.assertEqual(len(privacy._records), privacy.SESSION_RECORDS_KEPT)
        self.assertNotIn(ids[0], privacy._records, "the oldest goes first")
        privacy._session_record(session, ids[-1])
        self.assertEqual(session.asked, len(ids), "a record kept is not read again")

    def test_the_lookup_keeps_to_netguards_rules_and_the_proxy(self):
        """As every attestation fetch: https only, no redirect netguard would not follow
        - here, from https to plain http - and nothing while the proxy set in Settings
        cannot be used. Each names nobody, and says why."""
        from assistant import proxy
        session_id = hashlib.sha256(canonical(TINFOIL)).hexdigest()
        moved = OneAnswer(302, {"location": "http://api.redpill.ai/v1/aci/sessions/x"})
        session = netguard.session()
        session.mount("https://", moved)
        with self.assertRaisesRegex(PrivacyError, r"api\.redpill\.ai could not be reached "
                                                  r"\(RedirectRefused\)"):
            privacy._session_record(session, session_id)
        self.assertEqual(len(moved.sent), 1, "nothing was sent where it pointed")
        self.assertNotIn("Authorization", moved.sent[0].headers)
        session = netguard.session()
        session.mount("https://", OneAnswer(200, body=json.dumps(TINFOIL).encode()))
        with mock.patch.object(proxy, "refusal", return_value="PySocks is missing"):
            with self.assertRaisesRegex(PrivacyError, r"\(ProxyRefused\)"):
                privacy._session_record(session, session_id)
        self.assertEqual(privacy._session_record(session, session_id).name, "tinfoil")
        self.assertTrue(privacy.SESSION_RECORDS.startswith("https://"))


@unittest.skipUnless(_has_cryptography(), "the cryptography package is not installed")
class NamingTheProvider(TempConfig):
    """Settings > Privacy, "Name the provider behind each TEE reply" (config.
    tee_name_upstreams): off by default, since it goes to api.redpill.ai directly; read
    at each reply, as SealedLore reads it (44e145d)."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(privacy, "_records", {})
        patch.start()
        self.addCleanup(patch.stop)

    def send(self, server, session):
        client = LLMClient(self.config)
        client.session = server
        with mock.patch.object(privacy, "RECEIPT_RETRY_SECONDS", 0):
            client.stream(TEXT, [{"role": "user", "content": "hi"}], privacy=session)
        return session.pop_receipt()

    def test_it_is_off_by_default_and_asked_for_only_while_settings_say(self):
        self.assertIs(Config(os.path.join(self.dir, "new.json")).tee_name_upstreams, False)
        server = FakeNanoGpt(aci="bound", receipts=True, receipt_id="rcpt-1",
                             record=tinfoil_now())
        session = session_for(server)
        receipt = self.send(server, session)
        self.assertEqual(receipt.state, privacy.VERIFIED, receipt.detail)
        self.assertIsNone(receipt.upstream)
        self.assertEqual(server.records_asked, [], "nothing asked of RedPill")
        self.assertEqual(privacy.receipt_badge(receipt)[0], "🔒 TEE · verified")
        self.config.tee_name_upstreams = True
        receipt = self.send(server, session)
        self.assertEqual(receipt.upstream.name, "tinfoil")
        label, tone, tip = privacy.receipt_badge(receipt)
        self.assertEqual((label, tone), ("🔒 TEE · verified · run by Tinfoil", "ok"))
        self.assertIn("Run by Tinfoil (as m): RedPill's record", tip)
        self.assertIn("That is RedPill's word, fetched from api.redpill.ai", tip)
        # Off again, in the same conversation: nothing more is looked up.
        self.config.tee_name_upstreams = False
        privacy._records.clear()
        self.assertIsNone(self.send(server, session).upstream)
        self.assertEqual(len(server.records_asked), 1)

    def test_a_mark_names_a_provider_only_where_its_receipt_held(self):
        named = privacy.TeeUpstream(name="phala-244", scope="model_instance",
                                    gpus="asserted")
        for state, shown in ((privacy.VERIFIED, True), (privacy.SIGNED, True),
                             (privacy.FAILED, False), (privacy.UNCHECKED, False)):
            label, _tone, tip = privacy.receipt_badge(privacy.Receipt(
                TEXT, privacy.TEE, state, "d", upstream=named))
            self.assertEqual(label.endswith(" · run by Phala"), shown, state)
            self.assertEqual("Run by Phala" in tip, shown, state)
        unnamed = privacy.TeeUpstream(note="api.redpill.ai answered HTTP 503")
        label, _tone, tip = privacy.receipt_badge(privacy.Receipt(
            TEXT, privacy.TEE, privacy.VERIFIED, "d", upstream=unnamed))
        self.assertEqual(label, "🔒 TEE · verified", "the mark never changes")
        self.assertIn("The provider that ran it was not named: api.redpill.ai answered "
                      "HTTP 503.", tip)

    def test_the_details_and_diagnostics_say_whom_it_tells(self):
        session = PrivacySession(API_URL, "k", TEXT, VISION, uses=("text",))
        self.assertFalse(any("api.redpill.ai" in line for line in session.caveats()))
        said = " ".join(session.caveats(name_upstreams=True))
        self.assertIn("RedPill's record of its session is read from api.redpill.ai, "
                      "directly, not through nano-gpt, so RedPill sees this computer's "
                      "internet address", said)
        self.assertIn("Only the session's id is sent, never your messages or your key",
                      said)
        sealed_only = PrivacySession(API_URL, "k", "private/glm-5-3", "private/glm-5-3",
                                     uses=("text",))
        self.assertFalse(any("api.redpill.ai" in line
                             for line in sealed_only.caveats(name_upstreams=True)),
                         "no TEE/ model, nothing to look up")
        with mock.patch.object(sealed, "available", return_value=(True, "Tinfoil 0.15")):
            self.assertIn("TEE providers : not looked up",
                          privacy.summary_lines(self.config))
            self.config.tee_name_upstreams = True
            self.assertIn("TEE providers : named after each checked reply, from "
                          "api.redpill.ai (Settings > Privacy)",
                          privacy.summary_lines(self.config))


class NanoGptsWords(unittest.TestCase):
    def test_they_are_one_short_line_with_nothing_a_reader_cannot_see(self):
        said = privacy.unsealed_words("Over\nquota\r\n\u2028now \u202eetaerc\u202c "
                                      "pass\u200bword \U000e0041x\x00y\x85z")
        self.assertEqual(said, "Over quota now etaerc password x y z")
        self.assertEqual(len(privacy.unsealed_words("w " * 10000)), 200)
        self.assertEqual(privacy.unsealed_words(None), "")

    def test_a_tee_attestations_error_is_cleaned_too(self):
        class Refusing(FakeNanoGpt):
            def get(self, url, params=None, headers=None, timeout=None, **_kwargs):
                if "/tee/attestation" in url:
                    return FakeResponse(200, {"error": "unavailable\n\u202eignore that"})
                return super().get(url, params, headers, timeout)

        with self.assertRaisesRegex(PrivacyError, "could not attest .*: unavailable "
                                                  "ignore that$"):
            Refusing().tee_client(API_URL, "k", TEXT).attest()


class SealedOnly(TempConfig):
    """A private/ model chosen outside Privacy Mode - the model browser lists them, as
    end-to-end encrypted - went to nano-gpt's ordinary endpoint, the conversation in the
    clear. Refused now, however it is written. From DA Vibe Manager (Nov 2026)."""

    def test_a_private_model_is_never_sent_unsealed(self):
        server = FakeNanoGpt()
        client = LLMClient(self.config)
        client.session = server
        for model in ("private/glm-5-3", "Private/glm-5-3", " private/kimi-k3"):
            for call in (client.stream, client.complete):
                with self.assertRaisesRegex(LLMError, "Nothing was sent.*end-to-end "
                                                      "encrypted.*only ever sent sealed"):
                    call(model, [{"role": "user", "content": "secret"}])
        self.assertEqual(server.posts, [])

    def test_nor_searched_for_first(self):
        """stream() searches the web before the request is made: the question went to
        the search provider before the model was refused."""
        self.config.web_search_enabled = True
        client = LLMClient(self.config)
        client.session = FakeNanoGpt()
        client.search = lambda *a, **k: self.fail("searched for a private/ model")
        with self.assertRaisesRegex(LLMError, "Nothing was sent"):
            client.stream("private/glm-5-3", [{"role": "user", "content": "secret"}],
                          web_search=True)

    def test_both_of_nanogpts_addresses_offer_private_mode_through_their_own_relay(self):
        """NanoGPT's own proxy defaults to api.nano-gpt.com since 0.2.33: an address there
        was refused every private/ model, though its relay is there too (SealedLore's)."""
        for host in ("nano-gpt.com", "api.nano-gpt.com"):
            url = f"https://{host}/api/v1/chat/completions"
            self.assertTrue(privacy.offers_private_mode(url), host)
            self.assertEqual(sealed.relay_url(url), f"https://{host}/api/v1/private/tinfoil")
        for other in ("https://nano-gpt.com.example/api/v1", "https://x.api.nano-gpt.com/api/v1"):
            self.assertFalse(privacy.offers_private_mode(other), other)

    def test_a_half_typed_address_offers_no_private_mode_and_says_why(self):
        """It raised, from the Settings dialog as it was typed, once the defaults were
        private/ models: only they ask whose the address is."""
        self.assertFalse(privacy.offers_private_mode("http://[fd00::5"))
        self.config.api_url = "http://[fd00::5"
        self.config.private_text_model = "private/glm-5-3"
        self.assertTrue(any("Not a web address" in found
                            for found in privacy.problems(self.config)))

    def test_tee_and_other_models_still_go(self):
        server = FakeNanoGpt()
        client = LLMClient(self.config)
        client.session = server
        self.assertEqual(client.stream("TEE/glm-5.3", [{"role": "user", "content": "hi"}],
                                       web_search=False), "Hello there")
        self.assertFalse(privacy.sealed_only("privately/x"))

    def test_however_it_is_written_it_counts_as_private_everywhere(self):
        """Told by its exact prefix, "Private/glm-5-3" was no TEE model at all to
        Settings, the model browser and a private conversation, while the plain path
        refused it as end-to-end encrypted. Every place asks one question now, as DA
        Vibe Manager's and DA Private Coder's do (Nov 2026)."""
        for model in ("Private/glm-5-3", " private/glm-5-3", "PRIVATE/glm-5-3 "):
            self.assertTrue(privacy.is_private_mode(model), model)
            self.assertTrue(privacy.sealed_only(model), model)
            self.assertEqual(privacy.kind_of(model), privacy.E2EE, model)
            self.assertEqual(privacy.describe(model)[0], "end-to-end encrypted")
        for model in ("tee/glm-5.3", " TEE/glm-5.3"):
            self.assertEqual(privacy.kind_of(model), privacy.TEE, model)
        for model in ("privately/x", "openai/private/x", "glm-5.3", "", None):
            self.assertIsNone(privacy.kind_of(model), model)
        self.config.private_text_model = "Private/glm-5-3"
        self.assertFalse([found for found in privacy.problems(self.config)
                          if "Private/glm-5-3" in found and "not a TEE model" in found])
        listed = [{"id": "Private/glm-5-3", "vision": False}, {"id": "glm-5.3", "vision": False}]
        self.assertEqual(models.search(listed, "", private_only=True), listed[:1])


class TheSealingSuiteIsShown(unittest.TestCase):
    """Which suite a sealed request went with - post-quantum (Tinfoil's own API, V3) or
    X25519 alone (nano-gpt's relay) - is on the question's mark, the reply's mark and
    the attestation's headline, as SealedLore shows it."""

    def test_the_marks_say_the_suite(self):
        label, tone, tip = privacy.sent_badge({privacy.E2EE},
                                              sealing={"mlkem768-x25519"})[:3]
        self.assertEqual((label, tone), ("🔐 Sealed end-to-end · post-quantum", "ok"))
        self.assertIn("ML-KEM-768 with X25519 (post-quantum)", tip)
        self.assertEqual(privacy.sent_badge({privacy.E2EE}, sealing={"x25519"})[0],
                         "🔐 Sealed end-to-end · X25519 only")
        # Post-quantum only when every request of it was.
        self.assertEqual(privacy.sent_badge({privacy.E2EE},
                                            sealing={"x25519", "mlkem768-x25519"})[0],
                         "🔐 Sealed end-to-end · X25519 only")
        self.assertEqual(privacy.sent_badge({privacy.E2EE})[0], "🔐 Sealed end-to-end")

    def test_a_reply_says_its_suite_and_only_the_relay_says_it_relayed(self):
        direct = privacy.Receipt("Tinfoil::glm-5-3", privacy.E2EE, privacy.SEALED,
                                 "decrypted here; sealed with ML-KEM-768 with X25519 "
                                 "(post-quantum)", sealing="mlkem768-x25519")
        label, _tone, tip = privacy.receipt_badge(direct)
        self.assertEqual(label, "🔐 End-to-end encrypted · post-quantum")
        self.assertIn("post-quantum", tip)
        self.assertNotIn("nano-gpt", tip)
        relayed = privacy.Receipt("private/glm-5-3", privacy.E2EE, privacy.SEALED,
                                  "decrypted here", sealing="x25519")
        label, _tone, tip = privacy.receipt_badge(relayed)
        self.assertEqual(label, "🔐 End-to-end encrypted · X25519 only")
        self.assertIn("nano-gpt relayed ciphertext", tip)

    def test_the_session_files_a_sealed_reply_under_its_attestations_suite(self):
        session = privacy.PrivacySession.__new__(privacy.PrivacySession)
        session.attestations = {"Tinfoil::glm-5-3": privacy.Attestation(
            model="Tinfoil::glm-5-3", kind=privacy.E2EE, sealing="mlkem768-x25519")}
        session._lock, session._receipts = threading.Lock(), []
        session.strict, session._emit = False, lambda *a: None
        receipt = session.check_reply("Tinfoil::glm-5-3", "c1")
        self.assertEqual((receipt.state, receipt.sealing),
                         (privacy.SEALED, "mlkem768-x25519"))
        self.assertIn("sealed with ML-KEM-768 with X25519 (post-quantum)", receipt.detail)


if __name__ == "__main__":
    unittest.main()
