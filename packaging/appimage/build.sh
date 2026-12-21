#!/bin/bash
# Runs inside the build container (see Containerfile); started by packaging/build-appimage.sh.
#   build.sh build   /src.tar (the commit's files) -> /out/DA_Assistant-<version>-x86_64.AppImage
#   build.sh lock    re-resolve the *.lock files into /out (review, then commit them)
# Inputs are pinned (pins.sh, *.lock with hashes, packaging/private-mode.lock, packaging/ruffle.lock)
# and every timestamp is SOURCE_DATE_EPOCH, so the same commit gives the same AppImage, byte for byte.
set -euo pipefail
umask 022
export LC_ALL=C.UTF-8 TZ=UTC PYTHONHASHSEED=0 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore \
    PIP_CACHE_DIR=/cache/pip
: "${SOURCE_DATE_EPOCH:?}"

mode="${1:-build}"
W=/work
rm -rf "$W" && mkdir -p "$W/src" "$W/wheels" "$W/sdists" "$W/AppDir/usr"
tar -xf /src.tar -C "$W/src"
P="$W/src/packaging/appimage"
# shellcheck source=pins.sh
. "$P/pins.sh"

fetch() {  # url sha256 dest: download once into the cache, always verify
    local url=$1 sum=$2 dest=$3
    if [ ! -f "$dest" ] || ! echo "$sum  $dest" | sha256sum -c --quiet - 2>/dev/null; then
        # https only, redirects included: a hash proves what arrived, not who saw it asked for
        curl --proto '=https' --tlsv1.2 -fsSL --retry 3 -o "$dest.part" "$url"
        echo "$sum  $dest.part" | sha256sum -c --quiet -
        mv "$dest.part" "$dest"
    fi
}
mkdir -p /cache
fetch "$PBS_URL" "$PBS_SHA256" /cache/python.tar.gz
fetch "$RUNTIME_URL" "$RUNTIME_SHA256" /cache/runtime-x86_64

# a Python for building (with the build tools) and a clean copy that becomes the AppImage's
mkdir -p "$W/buildpy"
tar -xzf /cache/python.tar.gz -C "$W/buildpy" --strip-components=1 --no-same-owner
tar -xzf /cache/python.tar.gz -C "$W/AppDir/usr" --no-same-owner        # -> usr/python
"$W/buildpy/bin/python3" -m venv "$W/venv"
V="$W/venv/bin"
export PATH="$V:$PATH"      # meson and ninja for the source builds

if [ "$mode" = lock ]; then
    # The resolver's own TLS trust while it reads PyPI: the container's CA store (the snapshot's
    # ca-certificates, which blacklists emSign ECC Root CA - G3 since 20260816ubuntu0.24.04.1),
    # never pip's vendored certifi, which pip reads beside the system store; pip 26.2.2
    # (lock-requirements.in) is the first with the root gone from its own copy too. The build
    # itself needs none of this: every package it installs is checked against the lock's hashes.
    export PIP_CERT=/etc/ssl/certs/ca-certificates.crt
    # pip-tools and everything it runs on, checked against their hashes as the build's own
    # tools are: what writes the locks is pinned like what the locks pin.
    "$V/pip" install -q --require-hashes --no-deps -r "$P/lock-requirements.lock"
    cd "$P"
    # pip-compile keeps the pins of a lock it is writing over: so a package added to a
    # .in file is locked without moving everything else to whatever is newest today.
    # UPGRADE=1 re-resolves the lot, the lock tools' own lock with them.
    for name in requirements build-requirements sdists lock-requirements; do
        if [ "${UPGRADE:-0}" != 1 ] && [ -f "$name.lock" ]; then
            cp "$name.lock" "/out/$name.lock"
        fi
        "$V/pip-compile" -q --generate-hashes --allow-unsafe --no-strip-extras \
            --output-file "/out/$name.lock" "$name.in"
    done
    sed -i "s#/out/#packaging/appimage/#g" /out/*.lock
    exit 0
fi

: "${VERSION:?}"
"$V/pip" install -q --require-hashes --no-deps -r "$P/build-requirements.lock"

# PyGObject and pycairo have no Linux wheels: build them from their pinned sources against the
# GLib 2.80 / girepository-2.0 headers. They load the host's GLib and GTK at run time.
fetch_sdists() {  # lock: fetch the pinned source archives from PyPI, checked against the lock
    "$W/buildpy/bin/python3" - "$W/sdists" "$1" <<'PY'
import hashlib, json, re, sys, urllib.request

class HttpsOnly(urllib.request.HTTPRedirectHandler):
    # what curl --proto '=https' does above: a redirect away from https is refused
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            sys.exit(f"{req.full_url} redirects to {newurl}, which is not https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def urlopen(url):
    if not url.startswith("https://"):
        sys.exit(f"{url} is not https")
    return urllib.request.build_opener(HttpsOnly).open(url)

dest, lockfile = sys.argv[1], sys.argv[2]
lock = open(lockfile).read()
for name, version, hashes in re.findall(r"^([\w.-]+)==([\w.]+)((?:\s*\\\s*--hash=sha256:\w+)+)", lock, re.M):
    meta = json.load(urlopen(f"https://pypi.org/pypi/{name}/{version}/json"))
    sdist = next(u for u in meta["urls"] if u["packagetype"] == "sdist")
    data = urlopen(sdist["url"]).read()
    if hashlib.sha256(data).hexdigest() not in re.findall(r"sha256:(\w+)", hashes):
        sys.exit(f"{sdist['filename']}: its hash isn't in {lockfile}")
    # saved under a normalised name, which the build steps below look for
    open(f"{dest}/{name.lower().replace('-', '_')}-{version}.tar.gz", "wb").write(data)
PY
}
fetch_sdists "$P/sdists.lock"
# Source paths end up in compiled code (__FILE__ in assertion messages), so each source is unpacked
# into a fixed directory (pip would use a random one) and the build path is mapped out entirely.
export CFLAGS="-ffile-prefix-map=$W/=" CXXFLAGS="-ffile-prefix-map=$W/="
unpack() {  # name -> fixed source directory
    mkdir -p "$W/srcs/$1"
    tar -xzf "$W/sdists/$1"-*.tar.gz -C "$W/srcs/$1" --strip-components=1 --no-same-owner
    echo "$W/srcs/$1"
}
build_sdist() {  # name: fixed source and build directories, stripped
    "$V/pip" wheel -q --no-build-isolation --no-deps -w "$W/wheels" \
        -Cbuild-dir="$W/build-$1" -Cinstall-args=--strip "$(unpack "$1")"
}
build_sdist pycairo
"$V/pip" install -q --no-deps "$W/wheels"/pycairo-*.whl     # PyGObject builds its cairo support against it
build_sdist pygobject

# the AppImage's Python: locked wheels only (hash-checked), then the two built here
PY="$W/AppDir/usr/python/bin/python3"
"$PY" -m pip install -q --no-compile --no-deps --require-hashes --only-binary :all: -r "$P/requirements.lock"
"$PY" -m pip install -q --no-compile --no-deps "$W/wheels"/*.whl
# The console scripts pip wrote for them (idna, keyring, pygmentize, ...) start
# #!/work/AppDir/usr/python/bin/python3, which is nowhere but in this container: on a
# user's machine they would run nothing, and they would carry the build path. The app
# runs none of them; python-build-standalone's own scripts start #!/bin/sh and stay.
for script in "$W"/AppDir/usr/python/bin/*; do
    if [ -f "$script" ] && [ ! -L "$script" ] && head -n1 "$script" | grep -q "^#!$W/"; then
        rm "$script"
    fi
done

# The app, as the source tree has it: run-assistant beside the package, which it puts on the path.
A="$W/AppDir/usr/lib/da-assistant"
mkdir -p "$A"
cp -r "$W/src/assistant" "$W/src/run-assistant" "$A/"
# Privacy Mode's end-to-end encryption client, beside the package where assistant/vendored.py
# looks first: wheels only, each checked against packaging/private-mode.lock. Its console
# scripts would only name the build's Python.
"$PY" -m pip install -q --no-compile --no-deps --require-hashes --only-binary :all: \
    --target "$A/private-mode" -r "$W/src/packaging/private-mode.lock"
rm -rf "$A/private-mode/bin"
# private-mode/ is ahead of site-packages on the path (assistant/vendored.py), so where
# both have a package its copy is the one imported. In 3.4.0 that put cryptography
# 50.0.1 (OpenSSL 4.0.2) in place of the 50.0.2 requirements.lock named, unseen; the
# two locks now agree (packaging/lock-private-mode.sh), and the build stops if not.
for site in "$W"/AppDir/usr/python/lib/python3.*/site-packages; do
    "$PY" - "$site" "$A/private-mode" <<'PY'
import pathlib, re, sys

def versions(folder):
    found = {}
    for info in pathlib.Path(folder).glob("*.dist-info"):
        name, _, version = info.name[:-len(".dist-info")].rpartition("-")
        found[re.sub(r"[-_.]+", "-", name).lower()] = version
    return found

site, private = versions(sys.argv[1]), versions(sys.argv[2])
apart = sorted(f"{name} {site[name]} (requirements.lock) vs {private[name]} "
               f"(private-mode.lock)" for name in site.keys() & private.keys()
               if site[name] != private[name])
if apart:
    sys.exit("private-mode/ would shadow the app's own packages at other versions: "
             + "; ".join(apart))
PY
done
# Tinfoil's V3 verifier, which Tinfoil's own API is attested with: tinfoil 0.16.1 alone,
# by hash from packaging/tinfoil-v3.lock, in a folder of its own beside the client's,
# where AppRun points the app (DA_ASSISTANT_TINFOIL_V3). It cannot share a process with
# the tinfoil 0.15.0 nano-gpt's relay needs (above): its verifier runs in a process of
# its own on private-mode/'s packages (assistant/tinfoil_v3.py).
T="$A/tinfoil-v3"
"$PY" -m pip install -q --no-compile --no-deps --require-hashes --only-binary :all: \
    --target "$T" -r "$W/src/packaging/tinfoil-v3.lock"
rm -rf "$T/bin"
# The build stops unless that folder holds tinfoil 0.16.1 and nothing else, and what it
# asks for is in private-mode/ (or the image's own site-packages) at a version it takes.
"$V/python" - "$T" "$A/private-mode" "$W"/AppDir/usr/python/lib/python3.*/site-packages <<'PY'
import importlib.metadata as md
import pathlib
import re
import sys

from packaging.requirements import Requirement

folder, packages = pathlib.Path(sys.argv[1]), sys.argv[2:]
held = sorted(p.name for p in folder.iterdir())
if held != ["tinfoil", "tinfoil-0.16.1.dist-info"]:
    sys.exit(f"the V3 verifier's folder holds {held}, not tinfoil 0.16.1 alone")
have = {}
for path in reversed(packages):     # private-mode/ ahead of site-packages, as at run time
    for dist in md.distributions(path=[path]):
        have[re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower()] = dist.version
(dist,) = md.distributions(path=[str(folder)])
for text in dist.requires or []:
    wanted = Requirement(text)
    if wanted.marker and not wanted.marker.evaluate({"extra": ""}):
        continue
    name = re.sub(r"[-_.]+", "-", wanted.name).lower()
    if name not in have or not wanted.specifier.contains(have[name], prereleases=True):
        sys.exit(f"tinfoil 0.16.1 needs {wanted}; the image has {name} {have.get(name)}")
print("tinfoil 0.16.1 alone, what it asks for in the image")
PY
# And it runs as the app runs it: the image's own Python, the app's own runner, the
# folder above and private-mode/ after it, verifying the recorded V3 document as of when
# it was received; its post-quantum key loads with the bundled cryptography; and the
# client's own tinfoil is still the relay's 0.15.0. (What it compiles here is removed
# with every other __pycache__ below, before the image's bytecode is made.)
"$PY" -I -B - "$A" "$T" "$W/src/tests/data/tinfoil" <<'PY'
import datetime as dt
import importlib.metadata as md
import json
import pathlib
import sys

sys.path.insert(0, sys.argv[1])
from assistant import sealed, tinfoil_v3  # noqa: E402

folder, data = sys.argv[2], pathlib.Path(sys.argv[3])
record = json.loads((data / "v3_capture.json").read_text(encoding="utf-8"))
facts = tinfoil_v3.verify((data / "v3_document.json").read_bytes(),
                          bytes.fromhex(record["nonce"]), folder,
                          paths=sealed.client_folders(),
                          at=dt.datetime.fromisoformat(record["received_at"]))
key, suite = tinfoil_v3.sealing_key(facts)
if suite != tinfoil_v3.MLKEM768_X25519:
    sys.exit(f"the recorded document's key seals with {suite}, not post-quantum")
if md.version("tinfoil") != "0.15.0":
    sys.exit(f"the client's own tinfoil is {md.version('tinfoil')}, not the relay's 0.15.0")
print(f"V3 verifier: {facts.code_tag} on {facts.hardware}, sealed {suite}")
PY
# Ruffle, for the encyclopedia DVD's Flash animations; checked against packaging/ruffle.lock
"$W/src/tools/install-ruffle.sh" --to "$A/ruffle" >/dev/null
"$PY" -m pip uninstall -q -y pip                  # nothing is installed at run time
# Pillow's font module (PIL/_imagingft) is the only thing that loads the FreeType, HarfBuzz
# and Brotli it bundles (FreeType reads WOFF2 fonts with Brotli), and nothing here draws text
# with Pillow. Brotli 1.2.0 has CVE-2026-111497, an out-of-bounds write in its decoder (Oct
# 2026), and Pillow 13.0.0 is the newest, so the font module and those libraries are left out.
# Pillow still imports, reads and writes every format, and ImageFont.load_default() falls back
# to its built-in bitmap font. Take this out once a Pillow release bundles Brotli 1.2.1.
for site in "$W"/AppDir/usr/python/lib/python3.*/site-packages; do
    rm -f "$site"/PIL/_imagingft.*.so "$site"/pillow.libs/libfreetype-*.so* \
        "$site"/pillow.libs/libharfbuzz-*.so* "$site"/pillow.libs/libbrotli*.so*
done
left="$(find "$W/AppDir" -type f -name '*.so*' -exec readelf -d {} + 2>/dev/null \
    | grep -E 'NEEDED.*\[lib(freetype|harfbuzz|brotlidec|brotlicommon)-[0-9a-f]{8}\.' || true)"
if [ -n "$left" ]; then
    echo "Something still needs the libraries left out with Pillow's font module:" >&2
    echo "$left" >&2
    exit 1
fi

# Fallbacks for what a host may lack, one directory each, used only where the host has none
# (assistant/bundle.py; the host's own always win):
F="$W/AppDir/usr/lib/fallback"
L=/usr/lib/x86_64-linux-gnu
# - girepository-2.0, which PyGObject is built against: Debian and Ubuntu package it apart from GLib
install -D -m 644 "$(readlink -f $L/libgirepository-2.0.so.0)" "$F/libgirepository-2.0.so.0"
# - typelibs: GLib's own and the base ones GTK's refer to (Debian and Arch ship them apart), GTK's
#   own (Debian ships them apart, and not every KDE install has them), the tray indicator's and
#   libnotify's
for pkg in gir1.2-glib-2.0 gir1.2-freedesktop gir1.2-gtk-3.0 gir1.2-gdkpixbuf-2.0 gir1.2-pango-1.0 \
           gir1.2-harfbuzz-0.0 gir1.2-atk-1.0 gir1.2-ayatanaappindicator3-0.1 gir1.2-notify-0.7; do
    for t in $(dpkg -L "$pkg" | grep '\.typelib$'); do
        install -D -m 644 "$t" "$F/typelibs/$(basename "$t" .typelib)/$(basename "$t")"
    done
done
# - the libraries behind the last two typelibs, by soname, in the order they load
for so in libayatana-ido3-0.4.so.0 libdbusmenu-glib.so.4 libdbusmenu-gtk3.so.4 \
          libayatana-indicator3.so.7 libayatana-appindicator3.so.1 libnotify.so.4; do
    install -D -m 644 "$(readlink -f "$L/$so")" "$F/libs/$so"
done

# Licences, in usr/share/licenses/da-assistant: DA Assistant's; the bundled Python's, the
# runtime's, those of the libraries built into each, and tinfoil-ehbp's, from
# packaging/licenses, whose SOURCES says where each came from; pycairo's, from its sdist,
# since the wheel built from it carries none; and the copyright file of each Ubuntu package
# a fallback came from, with where their source is. Every other Python package carries its
# licence in its dist-info (checked below), and Ruffle its LICENSE files.
D="$W/AppDir/usr/share/licenses/da-assistant"
install -D -m 644 "$W/src/LICENSE" "$D/LICENSE"
cp -r "$W/src/packaging/licenses/." "$D/"
install -D -m 644 -t "$D/pycairo" "$W/srcs/pycairo/COPYING" "$W/srcs/pycairo/COPYING-LGPL-2.1" \
    "$W/srcs/pycairo/COPYING-MPL-1.1"
packages="$(find "$F" -type f -printf '%f\n' | while read -r f; do
                dpkg -S "*/$f" | cut -d: -f1 | tr "," " "; done | sort -u)"
for pkg in $packages; do
    install -D -m 644 "/usr/share/doc/$pkg/copyright" "$D/fallbacks/$pkg.copyright"
done
# The GPL and LGPL ask that whoever gets these binaries can get their source: it is in the
# snapshot of the archive the build installed them from, which is named here, beside them.
{
    printf '%s\n' \
        "The fallback libraries and typelibs in usr/lib/fallback are these packages of Ubuntu" \
        "24.04, as the Ubuntu archive had them at $APT_SNAPSHOT. Their source is in the same" \
        "snapshot of the archive:" \
        "" \
        "  https://snapshot.ubuntu.com/ubuntu/$APT_SNAPSHOT/" \
        "  suites noble, noble-updates and noble-security; components main and universe" \
        "" \
        "On a system with apt, a file in /etc/apt/sources.list.d ending .sources holding" \
        "" \
        "  Types: deb-src" \
        "  URIs: https://snapshot.ubuntu.com/ubuntu/$APT_SNAPSHOT/" \
        "  Suites: noble noble-updates noble-security" \
        "  Components: main universe" \
        "  Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg" \
        "" \
        "then apt-get update, and apt-get source <source package>=<version> fetches one." \
        "Each package's copyright file is beside this one, as <package>.copyright." \
        ""
    printf '%-34s %-26s %s\n' "package" "version" "source package and version"
    for pkg in $packages; do
        dpkg-query -W -f='${Package}\t${Version}\t${source:Package} ${source:Version}\n' "$pkg"
    done | sort | while IFS=$'\t' read -r name version source; do
        printf '%-34s %-26s %s\n' "$name" "$version" "$source"
    done
} > "$D/fallbacks/SOURCES"
# Every Python package in the image carries its licence: in its dist-info, or, where its
# wheel has none, in a folder of its name above.
"$PY" - "$D" "$W"/AppDir/usr/python/lib/python3.*/site-packages "$A/private-mode" "$A/tinfoil-v3" <<'PY'
import pathlib, re, sys

licenses, folders = pathlib.Path(sys.argv[1]), sys.argv[2:]
bare = []
for folder in folders:
    for info in sorted(pathlib.Path(folder).glob("*.dist-info")):
        name = re.sub(r"[-_.]+", "-", info.name[:-len(".dist-info")].rpartition("-")[0]).lower()
        carried = [path for path in info.rglob("*") if path.is_file()
                   and re.match(r"(LICEN[CS]E|COPYING|NOTICE)", path.name, re.I)]
        if not carried and not (licenses / name).is_dir():
            bare.append(info.name)
if bare:
    sys.exit("No licence in the image for " + ", ".join(bare) + ": add it to "
             "packaging/licenses, and say in its SOURCES where it came from")
PY

# Nothing in the image exists to send telemetry: the build stops naming any distribution
# the app's own no_telemetry.denied() refuses (OpenTelemetry's SDK and exporters, Sentry's,
# and the rest), wherever it was installed.
"$PY" - "$W/src/assistant/no_telemetry.py" "$W"/AppDir/usr/python/lib/python3.*/site-packages \
    "$A/private-mode" "$A/tinfoil-v3" <<'PY'
import importlib.metadata as md
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("no_telemetry", sys.argv[1])
no_telemetry = sys.modules["no_telemetry"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(no_telemetry)
names = {dist.metadata["Name"] for dist in md.distributions(path=sys.argv[2:])}
found = no_telemetry.denied(names)
if found:
    sys.exit("The image would carry what exists to send telemetry: " + ", ".join(found))
print(f"no telemetry package among {len(names)} distributions")
PY

find "$W/AppDir" -name direct_url.json -delete    # build paths
find "$W/AppDir" -name __pycache__ -type d -prune -exec rm -rf {} +
# Bytecode that stores the source's hash where its date would go, unchecked: Python loads it
# without looking at the source again, which on a read-only mount nobody can change, and it
# comes out the same from every build. -s/-p name each source as it is inside the image
# (/usr/python/lib/...), not as it is here (/work/AppDir/...); Python puts the true path
# in when it loads a module. -B, or the interpreter running compileall writes the modules
# it imports itself first, dated, and compileall takes those 42 for done.
"$PY" -B -m compileall -q -j1 --invalidation-mode unchecked-hash -s "$W/AppDir" -p / \
    "$W/AppDir/usr/python/lib" "$A" >/dev/null

# AppDir layout (AppImage spec): entry point, desktop entry, icon, AppStream metadata
APP_ID="$(sed -n 's/^APP_ID = "\(.*\)"/\1/p' "$W/src/assistant/__init__.py")"
DATE="$(date -u -d "@$SOURCE_DATE_EPOCH" +%F)"
install -m 755 "$P/AppRun" "$W/AppDir/AppRun"
grep -v '^X-AppImage-' "$P/da-assistant.desktop" > "$W/AppDir/da-assistant.desktop"
printf '%s\n' "X-AppImage-Name=DA Assistant" "X-AppImage-Version=$VERSION" "X-AppImage-Arch=x86_64" \
    >> "$W/AppDir/da-assistant.desktop"
desktop-file-validate "$W/AppDir/da-assistant.desktop"
install -d "$W/AppDir/usr/share/applications"
ln -s ../../../da-assistant.desktop "$W/AppDir/usr/share/applications/da-assistant.desktop"
# The icons the app itself uses (packaging/make-icon.py), rather than a second rendering of them.
cp -r "$W/src/assistant/data/icons" "$W/AppDir/usr/share/"
install -m 644 "$W/src/assistant/data/icons/hicolor/256x256/apps/da-assistant.png" "$W/AppDir/"
ln -s da-assistant.png "$W/AppDir/.DirIcon"
install -d "$W/AppDir/usr/share/metainfo"
cat > "$W/AppDir/usr/share/metainfo/$APP_ID.metainfo.xml" <<XML
<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>$APP_ID</id>
  <name>DA Assistant</name>
  <summary>Translate and ask about what is on the screen or the clipboard</summary>
  <metadata_license>CC0-1.0</metadata_license>
  <project_license>GPL-3.0-or-later</project_license>
  <developer id="au.com.digitalarchon">
    <name>Digital Archon</name>
  </developer>
  <description>
    <p>
      A system-tray assistant that translates and answers questions about a screen
      region or the clipboard, using NanoGPT, OpenRouter, an Ollama server of your own,
      or any other OpenAI-compatible chat API.
    </p>
    <ul>
      <li>Translation, OCR and questions, from the tray or a global shortcut</li>
      <li>Answers that stream into a chat window, with follow-up questions</li>
      <li>Privacy Mode: only models in an attested trusted execution environment</li>
      <li>Your own dictionaries, read in place, and actions of your own</li>
    </ul>
  </description>
  <launchable type="desktop-id">da-assistant.desktop</launchable>
  <url type="homepage">https://github.com/DigitalArchon/DAAssistant</url>
  <url type="bugtracker">https://github.com/DigitalArchon/DAAssistant/issues</url>
  <url type="vcs-browser">https://github.com/DigitalArchon/DAAssistant</url>
  <categories>
    <category>Utility</category>
  </categories>
  <keywords>
    <keyword>translate</keyword>
    <keyword>OCR</keyword>
    <keyword>LLM</keyword>
    <keyword>screenshot</keyword>
    <keyword>clipboard</keyword>
  </keywords>
  <content_rating type="oars-1.1"/>
  <releases>
    <release version="$VERSION" date="$DATE"/>
  </releases>
</component>
XML
grep -qx "X-AppImage-Version=$VERSION" "$W/AppDir/da-assistant.desktop"

# Nothing in the image may name the folder it was built in: a path there leads nowhere on a
# user's machine. (Wheels built elsewhere may name their own build folders; this is ours.)
if named="$(grep -rlaF "$W/AppDir" "$W/AppDir")"; then
    echo "These name the build folder $W/AppDir:" >&2
    echo "$named" >&2
    exit 1
fi

chmod -R u+rwX,go+rX,go-w "$W/AppDir"
find "$W/AppDir" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
# (mksquashfs takes every timestamp from SOURCE_DATE_EPOCH by itself)
mksquashfs "$W/AppDir" "$W/app.squashfs" -quiet -noappend -root-owned -no-xattrs \
    -comp zstd -Xcompression-level 19 -b 1M

NAME="DA_Assistant-$VERSION-x86_64.AppImage"
# Update information, in the runtime's .upd_info section where AppImageUpdate, Gear
# Lever and AppImageLauncher read it: the newest GitHub release's .zsync, made below,
# from which an updater fetches only the blocks that changed. Reading it is theirs to
# do, when asked; the app itself never looks for updates.
UPDATE_INFO="gh-releases-zsync|DigitalArchon|DAAssistant|latest|DA_Assistant-*-x86_64.AppImage.zsync"
cp /cache/runtime-x86_64 "$W/runtime"
"$W/buildpy/bin/python3" - "$W/runtime" "$UPDATE_INFO" <<'PY'
import re, subprocess, sys
path, info = sys.argv[1], sys.argv[2].encode()
sections = subprocess.run(["readelf", "-SW", path], capture_output=True, text=True,
                          check=True).stdout
found = re.search(r"\.upd_info\s+PROGBITS\s+[0-9a-f]+\s+([0-9a-f]+)\s+([0-9a-f]+)",
                  sections)
offset, size = int(found.group(1), 16), int(found.group(2), 16)
if len(info) >= size:
    sys.exit("update information too long for .upd_info")
with open(path, "r+b") as runtime:
    runtime.seek(offset)
    runtime.write(info + b"\0" * (size - len(info)))
PY
cat "$W/runtime" "$W/app.squashfs" > "/out/$NAME"
chmod 755 "/out/$NAME"
touch -d "@$SOURCE_DATE_EPOCH" "/out/$NAME"      # zsyncmake writes the file's mtime
(cd /out && zsyncmake -u "$NAME" -o "$NAME.zsync" "$NAME" >/dev/null)
(cd /out && sha256sum "$NAME" > "$NAME.sha256" && cat "$NAME.sha256")
