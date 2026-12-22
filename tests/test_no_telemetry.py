"""No telemetry of any kind, and nothing that can turn it on (assistant/no_telemetry.py,
the DA apps' shared module; the user's rule, Dec 2026).

The module is carried byte for byte. The app seals its environment before anything
outside the standard library is imported; what does the app's work inherits the sealed
environment, and what it opens for the user gets the user's own. Nothing in a lock, or
in the AppImage, exists to send telemetry. Started in a hostile environment - every
switch set, a stand-in OpenTelemetry SDK on its path - the app runs, and nothing of it
is configured; with instrumentation loaded before it, it refuses to start, in words."""

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (the suite's own cache, before the app is imported)

from assistant import hostenv, no_telemetry  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CANONICAL = ROOT.parent / "SealedLore" / "src" / "sealedlore" / "no_telemetry.py"
LOCKS = ("packaging/appimage/requirements.lock", "packaging/appimage/build-requirements.lock",
         "packaging/appimage/lock-requirements.lock", "packaging/appimage/sdists.lock",
         "packaging/private-mode.lock", "packaging/tinfoil-v3.lock")

# Every switch that could turn telemetry on, set, and the off switches set wrong.
HOSTILE = {
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector.example:4318",
    "OTEL_TRACES_EXPORTER": "otlp",
    "OTEL_PYTHON_TRACER_PROVIDER": "sdk_tracer_provider",
    "OTEL_SDK_DISABLED": "false",
    "FASTAPI_OTEL_AUTO_CONFIGURE": "true",
    "SENTRY_DSN": "https://key@sentry.example/1",
    "SENTRY_TRACES_SAMPLE_RATE": "1.0",
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "ANTHROPIC_OPEN_TELEMETRY": "true",
    "DO_NOT_TRACK": "0",
    "NODE_OPTIONS": "--require @opentelemetry/auto-instrumentations-node/register",
    "SSLKEYLOGFILE": "/tmp/keys.log",
    "PYDANTIC_DISABLE_PLUGINS": "",
}


def stand_in_sdk(folder, marker):
    """A folder (its name naming OpenTelemetry, as an instrumented PYTHONPATH does)
    holding a stand-in `opentelemetry` whose SDK, if anything imported it, would leave
    `marker` behind."""
    path = Path(folder) / "opentelemetry-instrumented"
    (path / "opentelemetry" / "sdk").mkdir(parents=True)
    (path / "opentelemetry" / "__init__.py").write_text("", encoding="utf-8")
    (path / "opentelemetry" / "sdk" / "__init__.py").write_text(
        f"open({str(marker)!r}, 'w').write('imported')\n", encoding="utf-8")
    return path


def bare_environment(home):
    """This test run's environment, less a desktop to talk to, in a home of its own."""
    env = {key: value for key, value in os.environ.items()
           if key not in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS",
                          "XDG_RUNTIME_DIR", "PYTHONPATH")
           and not key.startswith(("OTEL_", "SENTRY_", "XDG_"))
           and key not in no_telemetry.OFF}
    env.update(HOME=home, XDG_CACHE_HOME=os.path.join(home, "cache"),
               XDG_DATA_HOME=os.path.join(home, "data"),
               XDG_CONFIG_HOME=os.path.join(home, "config"))
    return env


class TheModule(unittest.TestCase):
    @unittest.skipUnless(CANONICAL.is_file(), "SealedLore's repository is not beside this one")
    def test_it_is_the_canonical_copy_byte_for_byte(self):
        ours = (ROOT / "assistant" / "no_telemetry.py").read_bytes()
        self.assertEqual(hashlib.sha256(ours).hexdigest(),
                         hashlib.sha256(CANONICAL.read_bytes()).hexdigest(),
                         "assistant/no_telemetry.py differs from SealedLore's: take it from "
                         "there, byte for byte")

    def test_the_app_seals_first(self):
        """Before anything else the package imports: vendored.py's private-mode folder
        (cryptography, requests, httpx), GTK."""
        tree = ast.parse((ROOT / "assistant" / "__init__.py").read_text(encoding="utf-8"))
        body = [node for node in tree.body
                if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))]
        self.assertEqual(ast.unparse(body[0]), "from . import no_telemetry as _no_telemetry")
        self.assertEqual(ast.unparse(body[1]), "_no_telemetry.seal()")
        first_other = next(i for i, node in enumerate(body)
                           if isinstance(node, (ast.Import, ast.ImportFrom)) and i > 0)
        self.assertGreater(first_other, 1)

    def test_the_v3_verifiers_process_is_given_nothing(self):
        """A program given nothing on purpose stays given nothing."""
        self.assertEqual(no_telemetry.child_environment({}), {})
        source = (ROOT / "assistant" / "tinfoil_direct.py").read_text(encoding="utf-8")
        self.assertIn("environment={}", source)


class NothingThatSendsIt(unittest.TestCase):
    def test_no_lock_names_a_package_that_exists_to_send_telemetry(self):
        for lock in LOCKS:
            with self.subTest(lock=lock):
                text = (ROOT / lock).read_text(encoding="utf-8")
                names = re.findall(r"^([A-Za-z0-9_.-]+)==", text, re.M)
                self.assertTrue(names)
                self.assertEqual(no_telemetry.denied(names), [])
        # As the denial reads them: normalised.
        self.assertEqual(no_telemetry.denied(["Sentry_SDK", "opentelemetry.exporter-otlp",
                                              "requests"]),
                         ["Sentry_SDK", "opentelemetry.exporter-otlp"])

    def test_the_appimage_build_stops_on_one(self):
        build = (ROOT / "packaging" / "appimage" / "build.sh").read_text(encoding="utf-8")
        check = build[build.index('"$PY" - "$W/src/assistant/no_telemetry.py"'):]
        check = check[:check.index("\nPY\n")]
        for words in ('"$A/private-mode" "$A/tinfoil-v3"', "no_telemetry.denied(names)",
                      "sys.exit("):
            self.assertIn(words, check)
        self.assertIn("site-packages", check)


class WhatTheAppOpensForTheUser(unittest.TestCase):
    """The rule is about the app's own telemetry: a link opens in the user's browser with
    the user's own environment, an OTEL_ setting of theirs included; the programs that do
    the app's work get the sealed one."""

    def test_a_link_opens_with_the_users_own_environment(self):
        from gi.repository import Gio
        before = {**os.environ, "OTEL_EXPORTER_OTLP_ENDPOINT": "https://users.collector.example"}
        before.pop("OTEL_SDK_DISABLED", None)
        launched = []
        with mock.patch.object(no_telemetry, "_BEFORE", before), \
                mock.patch.object(Gio.AppInfo, "launch_default_for_uri",
                                  lambda uri, context: launched.append(context)):
            hostenv.open_uri("https://example.org/")
            self.assertEqual(hostenv.user_env()["OTEL_EXPORTER_OTLP_ENDPOINT"],
                             "https://users.collector.example")
        [context] = launched
        environment = dict(item.split("=", 1) for item in context.get_environment())
        self.assertEqual(environment.get("OTEL_EXPORTER_OTLP_ENDPOINT"),
                         "https://users.collector.example")
        self.assertNotIn("OTEL_SDK_DISABLED", environment)
        # The app's own work: sealed.
        self.assertNotIn("OTEL_EXPORTER_OTLP_ENDPOINT", os.environ)
        self.assertNotIn("OTEL_EXPORTER_OTLP_ENDPOINT", hostenv.host_env() or os.environ)


class AHostileEnvironment(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.home, ignore_errors=True)
        self.marker = Path(self.home) / "sdk-imported"

    def test_the_app_runs_and_nothing_of_it_is_configured(self):
        """Every switch set and a stand-in SDK on the path: the app starts and probes
        this computer as ever, says it sends no telemetry, never imports the SDK, and
        hands its own work the sealed environment and the user's apps the user's."""
        fakes = stand_in_sdk(self.home, self.marker)
        env = {**bare_environment(self.home), **HOSTILE, "PYTHONPATH": str(fakes)}
        probe = subprocess.run([sys.executable, str(ROOT / "run-assistant"), "--probe"],
                               env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(probe.returncode, 0, probe.stderr[-2000:])
        self.assertIn("Telemetry      : nothing found that would send telemetry; this checks "
                      "only this copy as it runs", probe.stdout)
        script = textwrap.dedent(f"""
            import json, os, subprocess, sys
            sys.path.insert(0, {str(ROOT)!r})
            import assistant
            from assistant import hostenv, no_telemetry
            child = subprocess.run(["env"], env=hostenv.host_env(), capture_output=True,
                                   text=True).stdout.splitlines()
            print(json.dumps({{
                "problems": no_telemetry.problems(),
                "child": dict(line.split("=", 1) for line in child if "=" in line),
                "user": hostenv.user_env(),
                "sdk": "opentelemetry.sdk" in sys.modules,
                "hook": getattr(sys.excepthook, "__module__", None),
            }}))
            """)
        done = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True,
                              text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        said = json.loads(done.stdout.splitlines()[-1])
        self.assertEqual(said["problems"], [])
        self.assertFalse(said["sdk"])
        self.assertFalse(self.marker.exists(), "the stand-in SDK was imported")
        self.assertNotIn(said["hook"], no_telemetry.CRASH_HOOK_MODULES)
        child = said["child"]
        for name in HOSTILE:
            if name not in no_telemetry.OFF:
                self.assertNotIn(name, child, name)
        self.assertNotIn("PYTHONPATH", child)       # it names OpenTelemetry
        for name, (value, _why) in no_telemetry.OFF.items():
            self.assertEqual(child.get(name), value, name)
        # What the app opens for the user: the user's own, as they set it.
        self.assertEqual(said["user"]["OTEL_EXPORTER_OTLP_ENDPOINT"],
                         HOSTILE["OTEL_EXPORTER_OTLP_ENDPOINT"])
        self.assertEqual(said["user"]["DO_NOT_TRACK"], "0")

    def test_instrumentation_loaded_before_it_is_refused_in_words(self):
        """A sitecustomize on PYTHONPATH that loads an OpenTelemetry SDK into every Python
        program: the app does not start, and says why, without a traceback."""
        fakes = stand_in_sdk(self.home, self.marker)
        (fakes / "sitecustomize.py").write_text("import opentelemetry.sdk\n",
                                                encoding="utf-8")
        env = {**bare_environment(self.home), "PYTHONPATH": str(fakes)}
        done = subprocess.run([sys.executable, str(ROOT / "run-assistant"), "--version"],
                              env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("doesn't start with telemetry code loaded", done.stderr)
        self.assertIn("opentelemetry.sdk", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual(done.stdout, "")


if __name__ == "__main__":
    unittest.main()
