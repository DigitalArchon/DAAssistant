"""What every request says of the software that sends it: the app's fixed User-Agent
(services.USER_AGENT), never the library's (python-requests/2.34, python-httpx/0.28,
Python-urllib/3.12), and no header by which an SDK names itself or this computer
(X-Stainless-*). The DA apps send no telemetry of any kind, and headers that describe the
software count (the user's rule, Dec 2026).

Checked on the wire: each client sends to a server on this computer, which records every
request's headers as they arrived."""

import http.server
import json
import os
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (the suite's own cache, before the app is imported)

from assistant import netguard, proxy, sealed, services  # noqa: E402

STREAM = (b'data: {"id":"c1","choices":[{"delta":{"content":"OK"}}]}\n\n'
          b'data: {"id":"c1","choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
          b"data: [DONE]\n\n")
# Headers by which software names itself: never sent.
DESCRIBING = ("x-stainless-", "tinfoil-sdk")


def recording_server(test):
    """A server on 127.0.0.1 answering every request as its path asks, each request's
    headers recorded (lowercase names) with its method and path."""
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _answer(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            elif self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                while True:
                    size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                    if not size:
                        self.rfile.readline()
                        break
                    self.rfile.read(size)
                    self.rfile.readline()
            seen.append((self.command, self.path,
                         {name.lower(): value for name, value in self.headers.items()}))
            if self.path.endswith("/preflight"):
                body, kind = json.dumps({"cacheScope": "c" * 64,
                                         "upstreamModel": "glm-5.3"}).encode(), "application/json"
            elif self.path.endswith("/chat/completions"):
                body, kind = STREAM, "text/event-stream"
            elif self.path.endswith("/models"):
                body, kind = json.dumps({"data": [{"id": "glm-5-3", "type": "chat"}]}
                                        ).encode(), "application/json"
            else:
                body, kind = b'{"ok": true}', "application/json"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("x-nanogpt-private-mode", "tinfoil")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _answer

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return f"http://127.0.0.1:{server.server_address[1]}", seen


class WireCase(unittest.TestCase):
    def setUp(self):
        self.base, self.seen = recording_server(self)
        unproxied = {name: "" for name in proxy.VARIABLES + ("NO_PROXY", "no_proxy")}
        patcher = mock.patch.dict(os.environ, unproxied)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_plain(self, expected_requests=1):
        """Every request recorded said only the app's fixed User-Agent."""
        self.assertGreaterEqual(len(self.seen), expected_requests, self.seen)
        for method, path, headers in self.seen:
            with self.subTest(request=f"{method} {path}"):
                self.assertEqual(headers.get("user-agent"), services.USER_AGENT)
                self.assertFalse([name for name in headers
                                  if name.startswith(DESCRIBING)], headers)


class TheConstant(unittest.TestCase):
    def test_it_names_no_library_runtime_or_version(self):
        self.assertRegex(services.USER_AGENT, r"^[A-Za-z]+$")
        for word in ("python", "requests", "httpx", "urllib", "linux", "x86"):
            self.assertNotIn(word, services.USER_AGENT.lower())


class TheSharedClients(WireCase):
    """The modules DA Media Browser copies: Tinfoil's and nano-gpt's sealed clients (httpx,
    their own), Tinfoil's listing and V3 document, Chutes' and Anthropic's requests."""

    def verified(self):
        return sealed.Verified(hpke_public_key="ab" * 32, enclave="inference.tinfoil.sh",
                               hardware="AMD SEV-SNP", measurement="m", release_digest="d" * 64,
                               release_tag="v0.0.193", latest_release="", latest_checked=False,
                               tls_public_key="ef" * 32)

    def test_tinfoils_sealed_request_listing_and_document(self):
        import httpx
        from assistant import tinfoil_direct
        from assistant.tinfoil_direct import Listing, TinfoilDirectClient

        listing = Listing(self.base + "/v1", session=netguard.session())
        client = TinfoilDirectClient(
            services.TINFOIL_BASE_URL, "tk-test", key_saved_for=services.TINFOIL_KEY_ORIGIN,
            enclave=sealed.Enclave(self.base, verifier=lambda *_a: self.verified()),
            transport_factory=lambda key, route: httpx.HTTPTransport(), listing=listing)
        client.pin_for = lambda host, proof: (lambda name, info: None)    # no TLS here
        with mock.patch.object(TinfoilDirectClient, "endpoint",
                               self.base + "/v1/chat/completions"):
            with client.request("glm-5-3", {"messages": [{"role": "user", "content": "hi"}]}):
                pass
        tinfoil_direct.fetch_document(self.base + "/.well-known/tinfoil-attestation?nonce=00",
                                      session=netguard.session())
        self.assertEqual([path for _method, path, _headers in self.seen],
                         ["/v1/models", "/v1/chat/completions",
                          "/.well-known/tinfoil-attestation?nonce=00"])
        self.assert_plain(3)

    def test_nanogpts_preflight_and_sealed_request(self):
        import httpx
        client = sealed.PrivateModeClient(
            "https://nano-gpt.com/api/v1", "k",
            enclave=sealed.Enclave(self.base + sealed.RELAY_PATH,
                                   verifier=lambda *_a: self.verified()),
            transport_factory=lambda key, route: httpx.HTTPTransport())
        with client.request("private/glm-5-3", {"messages": [{"role": "user",
                                                              "content": "hi"}]}):
            pass
        self.assertEqual([path for _method, path, _headers in self.seen],
                         [sealed.RELAY_PATH + "/preflight",
                          sealed.RELAY_PATH + "/v1/chat/completions"])
        self.assert_plain(2)

    def test_anthropics_and_chutes_requests(self):
        from assistant import chutes
        from assistant.anthropic import AnthropicClient
        AnthropicClient(self.base, "sk-test", session=netguard.session()).models()
        chutes._public_json(netguard.session(), self.base + "/v1/models", "Chutes' list")
        self.assert_plain(2)


class TheAppsOwnClients(WireCase):
    """netguard's sessions, which every other request of the app's goes through: the
    model lists, the chat (OpenAI-compatible, OpenRouter, Ollama), the web search,
    Intel's, NVIDIA's and nano-gpt's TEE checks, RedPill's records."""

    def test_netguards_sessions(self):
        for follow in (False, True):
            with netguard.session(follow=follow) as session:
                session.get(self.base + "/v1/models", timeout=10)
                session.post(self.base + "/v1/chat/completions", data=b"{}", timeout=10,
                             headers={"Authorization": "Bearer k"})
        self.assert_plain(4)

    def test_the_chat_and_its_model_list(self):
        from assistant.config import Config
        from assistant.llm import LLMClient

        client = LLMClient(Config(os.path.join(support.CACHE, "headers-config.json")))
        client.session.get(self.base + "/v1/models", timeout=10)
        response = client.session.post(self.base + "/v1/chat/completions", json={},
                                       timeout=10)
        response.close()
        self.assert_plain(2)

    def test_no_request_is_made_but_through_these(self):
        """No module of the app's opens a URL with another client: urllib, http.client,
        urllib3, a bare requests or httpx client, each with its own User-Agent."""
        import ast
        from pathlib import Path

        root = Path(netguard.__file__).resolve().parent
        built = {"httpx.Client": [], "httpx.AsyncClient": [], "requests.Session": []}
        for path in sorted(root.rglob("*.py")):
            where = path.relative_to(root).as_posix()
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                name = ast.unparse(node.func)
                self.assertNotRegex(
                    name, r"(urllib\.request\.(urlopen|build_opener|Request)|"
                          r"http\.client\.HTTPS?Connection|urllib3\.(PoolManager|request)|"
                          r"requests\.(get|post|put|delete|request|head))$",
                    f"{where}:{node.lineno} opens a URL around the app's clients")
                if name in built:
                    keywords = {keyword.arg for keyword in node.keywords}
                    built[name].append((where, "headers" in keywords))
        # requests sessions only in netguard (which sets the User-Agent), httpx clients only
        # in the sealed clients, each given the app's headers.
        self.assertEqual({where for where, _ in built["requests.Session"]}, set())
        self.assertEqual(built["httpx.AsyncClient"], [])
        self.assertEqual({where for where, _ in built["httpx.Client"]},
                         {"sealed.py", "tinfoil_direct.py"})
        self.assertTrue(all(given for _where, given in built["httpx.Client"]),
                        built["httpx.Client"])


def tinfoils_client():
    try:
        import tinfoil  # noqa: F401
        import tuf  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipUnless(tinfoils_client(), "Tinfoil's client is not installed here "
                                        "(tools/install-private-mode.sh)")
class TheSdkGuard(WireCase):
    """What Tinfoil's SDK and sigstore fetch themselves, for nano-gpt's relay's
    attestation, through sdk_guard (SealedLore's canonical guard), given the app's
    User-Agent by sealed.guard_sdk_requests: requests' python-requests/<version>, tinfoil's
    Tinfoil-SDK and Tinfoil-SDK-Version, and TUF's sigstore-python/<version>
    python-tuf/<version> never leave."""

    def test_the_sdks_requests_say_only_the_apps_name(self):
        from assistant import sdk_guard
        session_class = sdk_guard._session_class(netguard.is_local,
                                                 user_agent=services.USER_AGENT)
        with session_class() as session:
            session.post(self.base + "/attestation", json={}, timeout=10,
                         headers={"Tinfoil-SDK": "tinfoil-python",
                                  "Tinfoil-SDK-Version": "0.15.0",
                                  "X-Stainless-OS": "Linux"})
        self.assert_plain(1)

    def test_sigstores_trust_root_fetch_says_only_the_apps_name(self):
        from assistant import sdk_guard
        fetcher = sdk_guard._fetcher_class(netguard.is_local, user_agent=services.USER_AGENT)(
            app_user_agent="sigstore-python/4.5.1")
        self.assertTrue(b"".join(fetcher.fetch(self.base + "/14.root.json")))
        self.assert_plain(1)

    def test_the_real_sdk_and_sigstore_guarded_as_the_app_guards_them(self):
        """tinfoil and sigstore themselves, guarded by sealed.guard_sdk_requests, in a
        process of their own: the SDK's bundle fetch and sigstore's trust root refresh,
        each as it reaches urllib3's connection pools."""
        import subprocess
        import tempfile
        script = """
import io, os, sys
sys.path[:0] = [sys.argv[1], *sys.argv[2:]]
import platformdirs, urllib3
home = os.environ["TUF_HOME"]
platformdirs.user_data_dir = lambda name=None, *a, **k: os.path.join(home, "data", name)
platformdirs.user_cache_dir = lambda name=None, *a, **k: os.path.join(home, "cache", name)
heads = []
def urlopen(pool, method, url, **kw):
    whole = url if "://" in url else f"{pool.scheme}://{pool.host}{url}"
    heads.append((whole, dict(kw.get("headers") or {})))
    return urllib3.HTTPResponse(body=io.BytesIO(b"{}"), status=404, headers={},
                                preload_content=False, request_url=whole)
urllib3.connectionpool.HTTPConnectionPool.urlopen = urlopen
from assistant import sealed, services
from tinfoil.attestation.bundle import fetch_bundle_from
sealed.guard_sdk_requests()
try:
    fetch_bundle_from("https://atc.example", enclave="inference.example")
except Exception:
    pass
from sigstore.verify import Verifier
try:
    Verifier.production()
except Exception:
    pass
assert len(heads) >= 2 and any("atc.example" in url for url, _ in heads), heads
for url, headers in heads:
    agent = {k.lower(): v for k, v in headers.items()}.get("user-agent")
    assert agent == services.USER_AGENT, (url, headers)
    named = [k for k in headers if k.lower().startswith(("tinfoil-sdk", "x-stainless"))]
    assert not named, (url, headers)
print("named", len(heads))
"""
        home = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, home, ignore_errors=True)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        done = subprocess.run([sys.executable, "-I", "-c", script, root,
                               *sealed.client_folders()],
                              env={"TUF_HOME": home, "PATH": os.environ.get("PATH", "")},
                              capture_output=True, text=True, timeout=120)
        self.assertTrue(done.stdout.startswith("named "), done.stdout + done.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
