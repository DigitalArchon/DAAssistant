"""The scripts beside the app: what they take from the machine they run on.

tools/install-private-mode.sh checks the install it has just made by importing the app
from its checkout, which may be in any folder; packaging/build-appimage.sh finds the
host's CA bundle for the builder's apt, wherever the distribution keeps it. Neither is
run whole here - one installs from the network, the other builds with Podman - but the
parts of them that read the machine are.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (the suite's own cache, before the app is imported)

ROOT = Path(__file__).resolve().parent.parent


class TheInstallCheckTakesAnyFolder(unittest.TestCase):
    SCRIPT = (ROOT / "tools" / "install-private-mode.sh").read_text()

    def check(self):
        """The check's Python, and what it is given after it, as the script has them."""
        found = re.search(r"""if ! "\$PYTHON" -c '\n(.*?)' (.*?); then""", self.SCRIPT, re.S)
        self.assertIsNotNone(found, "the check is not where this test looks for it")
        return found.group(1), found.group(2)

    def test_the_folder_is_an_argument_not_code(self):
        code, given = self.check()
        self.assertNotIn("$ROOT", code)
        self.assertEqual(given, '"$ROOT"')
        self.assertIn("sys.argv[1]", code)

    def test_a_folder_with_quotes_in_its_name_is_checked(self):
        code, _given = self.check()
        parent = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, parent, True)
        folder = os.path.join(parent, "it's a \"checkout\"; print('injected')")
        os.makedirs(folder)
        os.symlink(ROOT / "assistant", os.path.join(folder, "assistant"))
        done = subprocess.run([sys.executable, "-B", "-c", code, folder],
                              capture_output=True, text=True, timeout=120,
                              cwd=parent)
        # Whether Tinfoil's client is installed here or not, the check ran and said so -
        # from the app in that folder, and nothing else ran.
        self.assertRegex(done.stdout, r"^(ok|FAILED): ", done.stderr)
        self.assertNotIn("injected", done.stdout)
        self.assertNotIn("SyntaxError", done.stderr)
        self.assertEqual(done.returncode, 0 if done.stdout.startswith("ok") else 1)


STAND_IN_PYTHON = r"""#!/bin/bash
# The Python the installer is given, for these tests: pip and the installer's two checks
# are played here; everything else is the real Python.
case "$1 $2 $3" in
  "-m pip --version") echo "pip (stand-in)"; exit 0 ;;
  "-m pip install")
    echo "pip $*" >> "$FAKE_LOG"
    [ -z "${FAKE_PIP_FAILS-}" ] || { echo "ERROR: refused (stand-in)" >&2; exit 1; }
    # Something else writing into a target while pip runs.
    [ -z "${FAKE_DURING_PIP-}" ] || { mkdir -p "$FAKE_DURING_PIP"; echo mine > "$FAKE_DURING_PIP/notes.txt"; }
    target="" lock=""
    while [ $# -gt 0 ]; do
      case "$1" in --target) target=$2; shift ;; -r) lock=$2; shift ;; esac; shift
    done
    case "$lock" in *tinfoil-v3.lock) names="tinfoil" ;; *) names="tinfoil cryptography" ;; esac
    mkdir -p "$target"
    for name in $names; do
      mkdir -p "$target/$name" "$target/$name-9.9.dist-info"
      echo new > "$target/$name/__init__.py"
      printf '%s/__init__.py,,\n%s-9.9.dist-info/RECORD,,\n' "$name" "$name" \
        > "$target/$name-9.9.dist-info/RECORD"
    done
    exit 0 ;;
esac
for arg; do
  case "$arg" in
    *sealed.available*)
      echo "check" >> "$FAKE_LOG"
      [ -z "${FAKE_CHECK_FAILS-}" ] || { echo "FAILED: stand-in"; exit 1; }
      echo "ok: stand-in"; exit 0 ;;
    *tinfoil_v3.verify*)
      echo "verify" >> "$FAKE_LOG"
      [ -z "${FAKE_VERIFY_FAILS-}" ] || { echo "FAILED: stand-in" >&2; exit 1; }
      echo "ok: stand-in"; exit 0 ;;
  esac
done
exec "$REAL_PYTHON" "$@"
"""

# A mv that cannot put a new install in place (a full disk, say): any staging folder.
FAILING_MV = r"""#!/bin/bash
n=$#
for ((i = 1; i < n; i++)); do
  case "$(basename -- "${!i}")" in *.new|*.new.*) exit 1 ;; esac
done
exec /bin/mv "$@"
"""


class TheInstallReplacesOnlyWhatItMade(unittest.TestCase):
    """tools/install-private-mode.sh, run whole with a stand-in for pip and its checks.
    It removed its folders with rm -rf whatever they held, staged in a fixed ".new"
    folder beside them that it emptied first, and took the old install away before the
    new one was in place: a folder of the user's at either name was deleted, and a
    failed swap or check left no install at all."""

    def setUp(self):
        self.top = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.top, True)
        self.bin = self.top / "bin"
        self.bin.mkdir()
        python = self.bin / "python"
        python.write_text(STAND_IN_PYTHON)
        python.chmod(0o755)
        self.data = self.top / "data" / "da-assistant"
        self.data.mkdir(parents=True)
        self.pm, self.v3 = self.data / "private-mode", self.data / "tinfoil-v3"
        self.log = self.top / "log"
        self.log.touch()
        self.env = dict(os.environ, XDG_DATA_HOME=str(self.top / "data"), PYTHON=str(python),
                        REAL_PYTHON=sys.executable, FAKE_LOG=str(self.log))

    def run_script(self, *args, **env):
        done = subprocess.run(["bash", str(ROOT / "tools" / "install-private-mode.sh"), *args],
                              capture_output=True, text=True, timeout=120,
                              env=dict(self.env, **env))
        return done

    def install(self, folder, names, mark="old", extras=True):
        """An install as pip --target leaves one, its files saying `mark`; with `extras`,
        the __pycache__ and bin that imports from it and pip leave."""
        for name in names:
            (folder / name).mkdir(parents=True)
            (folder / name / "__init__.py").write_text(mark)
            (folder / f"{name}-1.0.dist-info").mkdir()
            (folder / f"{name}-1.0.dist-info" / "RECORD").write_text(
                f"{name}/__init__.py,,\n{name}-1.0.dist-info/RECORD,,\n")
        if extras:
            (folder / "__pycache__").mkdir()        # what imports from it leave
            (folder / "bin").mkdir()

    def installed(self):
        self.install(self.pm, ("tinfoil", "cryptography"))
        self.install(self.v3, ("tinfoil",), extras=False)

    def mark(self, folder):
        return (folder / "tinfoil" / "__init__.py").read_text().strip()

    def mine(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "notes.txt").write_text("mine")
        return folder / "notes.txt"

    def beside(self):
        return sorted(p.name for p in self.data.iterdir())

    def test_remove_takes_its_own_installs(self):
        self.installed()
        done = self.run_script("--remove")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.beside(), [])

    def test_remove_leaves_a_folder_it_did_not_make(self):
        self.install(self.v3, ("tinfoil",), extras=False)
        for folder in (self.pm, self.v3):           # the user's, or theirs and an install
            with self.subTest(folder=folder.name):
                notes = self.mine(folder)
                done = self.run_script("--remove")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(str(folder), done.stderr)
                self.assertEqual(notes.read_text(), "mine")
                self.assertTrue((self.v3 / "tinfoil").is_dir())    # nothing removed at all
                notes.unlink()

    def test_an_install_does_not_replace_a_folder_it_did_not_make(self):
        self.install(self.v3, ("tinfoil",), extras=False)
        for folder in (self.pm, self.v3):
            with self.subTest(folder=folder.name):
                notes = self.mine(folder)
                done = self.run_script()
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(str(folder), done.stderr)
                self.assertEqual(notes.read_text(), "mine")
                self.assertNotIn("pip", self.log.read_text())    # refused before anything
                notes.unlink()

    def test_a_folder_that_changes_while_pip_runs_is_left_as_it_is_then(self):
        """Checked again just before the swap, as SealedLore's installer does: a folder
        that something else wrote into while pip ran is not replaced."""
        for folder, marks in ((self.pm, ("old", "old")), (self.v3, ("new", "old"))):
            with self.subTest(folder=folder.name):
                shutil.rmtree(self.data)
                self.data.mkdir()
                self.installed()
                done = self.run_script(FAKE_DURING_PIP=str(folder))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(str(folder), done.stderr)
                self.assertEqual((folder / "notes.txt").read_text().strip(), "mine")
                self.assertEqual((self.mark(self.pm), self.mark(self.v3)), marks)
                self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_a_verifier_folder_holds_tinfoil_alone(self):
        """The verifier's folder is replaced only if it holds a tinfoil package and its
        dist-info and nothing else, as SealedLore's installer has it: one that holds
        another package as well is someone else's."""
        self.install(self.pm, ("tinfoil", "cryptography"))
        self.install(self.v3, ("tinfoil", "cryptography"))
        done = self.run_script()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(str(self.v3), done.stderr)
        self.assertNotIn("pip", self.log.read_text())
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("old", "old"))

    def test_folders_beside_it_are_left_alone(self):
        self.installed()
        kept = [self.mine(self.data / "private-mode.new"), self.mine(self.data / "tinfoil-v3.new")]
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([k.read_text() for k in kept], ["mine", "mine"])
        self.assertEqual(self.beside(), ["private-mode", "private-mode.new", "tinfoil-v3",
                                         "tinfoil-v3.new"])

    def test_a_good_install_takes_the_old_ones_place_and_leaves_nothing_beside(self):
        self.installed()
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("new", "new"))
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_a_first_install_goes_in_where_nothing_was(self):
        self.pm.mkdir()                             # an empty folder is nothing to keep
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("new", "new"))
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_the_old_install_stays_when_pip_fails(self):
        self.installed()
        done = self.run_script(FAKE_PIP_FAILS="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("old", "old"))
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_the_old_install_stays_when_the_new_one_fails_its_check(self):
        self.installed()
        done = self.run_script(FAKE_CHECK_FAILS="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("old", "old"))
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_the_old_verifier_stays_when_the_new_one_does_not_verify(self):
        self.installed()
        done = self.run_script(FAKE_VERIFY_FAILS="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.mark(self.v3), "old")
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_the_old_install_is_put_back_when_the_new_one_cannot_be_put_in_place(self):
        self.installed()
        mv = self.bin / "mv"
        mv.write_text(FAILING_MV)
        mv.chmod(0o755)
        done = self.run_script(PATH=f"{self.bin}:{os.environ['PATH']}")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("old", "old"))
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])


class TheInstallTakesNothingFromThisMachinesPip(unittest.TestCase):
    """pip ran with this machine's settings: PIP_INDEX_URL, PIP_TRUSTED_HOST or a
    pip.conf naming another index, or plain http, applied to the install. The hashes
    held what was installed to the lock; where it came from, and how, was the
    machine's to say. As SealedLore's build installs (Nov 2026)."""

    SCRIPT = (ROOT / "tools" / "install-private-mode.sh").read_text()

    def installs(self):
        """Its two pip installs: Privacy Mode's client, then Tinfoil's V3 verifier."""
        joined = re.sub(r"\\\n\s*", " ", self.SCRIPT)
        found = [line.strip() for line in joined.splitlines()
                 if re.search(r"-m pip install\b", line) and not line.lstrip().startswith("#")]
        self.assertEqual(len(found), 2, found)
        return found

    def install(self):
        return self.installs()[0]

    def test_it_runs_isolated_with_no_config_file_and_by_hash(self):
        for command, lock in zip(self.installs(), ('-r "$LOCK"', '-r "$V3_LOCK"')):
            self.assertTrue(command.startswith('PIP_CONFIG_FILE=/dev/null "$PYTHON" -m pip '),
                            command)
            for option in ("--isolated", "--require-hashes", "--only-binary :all:",
                           "--no-deps", lock):
                self.assertIn(option, command)
            for option in ("--index-url", "--extra-index-url", "--trusted-host",
                           "--find-links"):
                self.assertNotIn(option, command)

    def test_so_pip_reads_none_of_this_machines_settings(self):
        """What pip reads, asked of pip itself with the script's settings: nothing,
        with an index and an insecure host in the environment and a config file named."""
        try:
            import pip  # noqa: F401
        except ImportError:
            self.skipTest("pip is not installed here")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        config = Path(folder, "pip.conf")
        config.write_text("[global]\nindex-url = http://index.example/simple\n")
        environment = dict(os.environ, PIP_INDEX_URL="http://index.example/simple",
                           PIP_TRUSTED_HOST="index.example", PIP_CONFIG_FILE=str(config),
                           HOME=folder, XDG_CONFIG_HOME=folder)
        seen = subprocess.run([sys.executable, "-m", "pip", "config", "list"],
                              capture_output=True, text=True, timeout=60, env=environment)
        self.assertIn("index.example", seen.stdout)     # as it was
        environment["PIP_CONFIG_FILE"] = "/dev/null"
        seen = subprocess.run([sys.executable, "-m", "pip", "--isolated", "config", "list"],
                              capture_output=True, text=True, timeout=60, env=environment)
        self.assertEqual(seen.returncode, 0, seen.stderr)
        self.assertNotIn("index.example", seen.stdout)


class TheBuildFindsTheHostsCaBundle(unittest.TestCase):
    WRAPPER = (ROOT / "packaging" / "build-appimage.sh").read_text()
    APPRUN = (ROOT / "packaging" / "appimage" / "AppRun").read_text()

    def lookup(self, *candidates):
        """host_ca_bundle, as the script defines it, given `candidates`."""
        found = re.search(r"^host_ca_bundle\(\) \{\n.*?^\}\n", self.WRAPPER, re.S | re.M)
        self.assertIsNotNone(found, "the lookup is not where this test looks for it")
        return subprocess.run(["bash", "-c", found.group(0) + 'host_ca_bundle "$@"',
                               "bash", *candidates],
                              capture_output=True, text=True, timeout=30)

    def test_it_looks_wherever_apprun_looks(self):
        listed = re.search(r"^CA_BUNDLES=\((.*?)\)", self.WRAPPER, re.S | re.M).group(1)
        wrapper = listed.split()
        apprun = [path for path in re.findall(r"(/etc/\S+)", self.APPRUN)
                  if path.endswith((".crt", ".pem"))]
        self.assertTrue(apprun)
        self.assertEqual(wrapper, apprun)
        for path in ("/etc/ssl/ca-bundle.pem", "/etc/pki/tls/cert.pem"):
            self.assertIn(path, wrapper)

    def test_the_first_there_is_used(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        bundle = os.path.join(folder, "ca-bundle.pem")
        Path(bundle).write_text("certificates")
        done = self.lookup(os.path.join(folder, "missing.crt"), bundle,
                           os.path.join(folder, "also-missing.pem"))
        self.assertEqual((done.returncode, done.stdout), (0, bundle + "\n"))

    def test_none_there_is_said_plainly(self):
        done = self.lookup("/nonexistent/one.crt", "/nonexistent/two.pem")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stdout, "")
        self.assertIn("No CA bundle on this machine", done.stderr)
        self.assertIn("/nonexistent/one.crt /nonexistent/two.pem", done.stderr)
        self.assertIn("ca-certificates", done.stderr)

    def test_it_is_looked_for_only_to_make_the_builder(self):
        made = self.WRAPPER.index('if ! podman image exists "$TAG"; then')
        self.assertGreater(self.WRAPPER.index('ca="$(host_ca_bundle "${CA_BUNDLES[@]}")"'),
                           made)
        self.assertNotRegex(self.WRAPPER, r"(?m)^for ca in ")


if __name__ == "__main__":
    unittest.main()
