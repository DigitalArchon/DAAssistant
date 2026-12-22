"""enc://, the address scheme for the encyclopedia DVD's pictures and animations.

Registered on a WebKit context of the app's own, which every view the app makes uses
(context()):

    enc://image/<id>          a picture, read from the DVD's IMAGE_DATA
    enc://flash/<name>.swf    a page that plays that animation with Ruffle
    enc://flash/ruffle/<file> Ruffle's own scripts and WebAssembly
    enc://flash/swf/<name>    the animation itself, for Ruffle to fetch, and any other
                              animation it loads by a relative address (SWF_FOLDER)

The Flash page, Ruffle and the animation share one origin, enc://flash, so Ruffle's
fetches are same-origin and need nothing relaxed. Films and sounds are not served
here: WebKit plays nothing from a custom scheme, and plays the DVD's files directly as
file:// addresses (see reference/encyclopedia_html.py).

Only what the DVD and Ruffle hold is served, by number or by a file name checked
against a pattern - never a path from the address.

Not WebKit's default context: WebKit frees that one from libc's exit handlers, after
Python has shut down, and freeing the Python handler registered on it then segfaulted
the process on every quit. A context of our own is freed while Python still runs.
"""

import html
import os
import re

from .. import disk, gtkcompat, paths
from gi.repository import Gio, GLib

from ..reference import ruffle
from ..reference.files import open_file

if gtkcompat.has_webkit():
    from gi.repository import WebKit2
else:  # pragma: no cover
    WebKit2 = None

SCHEME = "enc"
# Ruffle's WebAssembly, the one reply that carries its type as a header too (_finish)
WASM = "application/wasm"
_SWF = re.compile(r"^[\w-]+\.swf$", re.I)
# The most of an animation read: the DVD's are a few hundred kilobytes, and one read
# whole was any file at all of the size it had.
MAX_SWF = 64 * 1024 * 1024
# How long a picture or an animation is given to be read (_on_request).
REQUEST_SECONDS = disk.SHARE_SECONDS

_encyclopedia = None
_context = None         # GObject weak reference, owned by the live views


def install(encyclopedia):
    """Serve enc:// from `encyclopedia`, the latest one given. None changes nothing."""
    global _encyclopedia
    if encyclopedia is not None:
        _encyclopedia = encyclopedia


def webkit_folders():
    """Where WebKit keeps what it keeps for the app's views - the HSTS list, the salts of
    its media keys and of the pages' storage, its caches: the program's name under the
    user's data folder and cache folder, as its default website data manager has it
    ($XDG_DATA_HOME/da-assistant, $XDG_CACHE_HOME/da-assistant)."""
    name = GLib.get_prgname() or gtkcompat.PROGRAM
    return [os.path.join(GLib.get_user_data_dir(), name),
            os.path.join(GLib.get_user_cache_dir(), name)]


def context():
    """The WebKit context every view of the app's is made with, enc:// on it.

    The folders WebKit writes in for it are made the owner's alone first (paths.own_folder),
    as every folder of the app's own is: WebKit makes them with the umask's permissions
    (0775 or 0755), which left the data folder, and what WebKit keeps in it, open to
    every user of the computer."""
    # Each view owns the native context. Keeping a strong reference here kept
    # WebKit's network process running even after the last window closed. A
    # Python weakref would follow only the wrapper, which can go away sooner.
    global _context
    current = _context() if _context is not None else None
    if current is None and WebKit2 is not None:
        for folder in webkit_folders():
            paths.own_folder(folder)
        current = WebKit2.WebContext.new()
        current.register_uri_scheme(SCHEME, _on_request)
        security = current.get_security_manager()
        security.register_uri_scheme_as_secure(SCHEME)
        security.register_uri_scheme_as_cors_enabled(SCHEME)
        _context = current.weak_ref()
    return current


def resolve(uri, encyclopedia=None):
    """(bytes, MIME type) for an enc:// address, or None. Kept apart from WebKit so it
    can be tested on its own."""
    encyclopedia = encyclopedia or _encyclopedia
    if encyclopedia is None or not uri.startswith(f"{SCHEME}://"):
        return None
    path = uri[len(SCHEME) + 3:].split("?", 1)[0].split("#", 1)[0]
    kind, _, rest = path.partition("/")
    if kind == "image" and rest.isdigit():
        return encyclopedia.image(int(rest))
    if kind == "flash":
        if rest.startswith("ruffle/"):
            return ruffle.file(rest[len("ruffle/"):])
        if rest.startswith("swf/") and _SWF.match(rest[4:]):
            found = encyclopedia.media_path(rest[4:])
            if found:
                with open_file(found) as f:
                    data = f.read(MAX_SWF + 1)
                if len(data) > MAX_SWF:
                    return None         # no animation on the DVD is near this size
                return data, "application/x-shockwave-flash"
            return None
        if _SWF.match(rest):
            return flash_page(rest).encode("utf-8"), "text/html"
    return None


def _on_request(request):
    """WebKit's request for an enc:// address, asked on the main loop: answered from a
    thread of its own (offloop.run), as the DVD's pictures and animations are read from
    its copy, which may be on a share - each was read on the main loop, and the first
    picture on a share that had gone froze the app for good. One that has not answered
    in disk.SHARE_SECONDS is answered "not found", and what it brings later let go of."""
    from .. import offloop
    uri = request.get_uri()

    def failed(error):
        print(f"[enc] {uri}: {error}")    # an unreadable DVD must not take the view down
        _finish(request, uri, None)

    offloop.run(lambda: resolve(uri), lambda found: _finish(request, uri, found), failed,
                seconds=REQUEST_SECONDS, what="The encyclopedia's DVD folder",
                name="da-assistant-enc")


def _finish(request, uri, found):
    """Answers the request, or fails it: one left unanswered leaves its page waiting."""
    try:
        if found is None:
            _fail(request, uri, "Not found")
            return
        data, mime = found
        if mime == WASM and _finish_with_header(request, uri, data, mime):
            return
        request.finish(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data)),
                       len(data), mime)
    except Exception as e:  # noqa: BLE001 - its view closed meanwhile, say
        print(f"[enc] {uri} not answered: {e!r}")
        try:
            _fail(request, uri, "Not answered")
        except Exception:  # noqa: BLE001 - nothing more can be done for it
            pass


def _fail(request, uri, what):
    request.finish_error(GLib.Error.new_literal(
        Gio.io_error_quark(), f"{what}: {uri}", int(Gio.IOErrorEnum.NOT_FOUND)))


def _finish_with_header(request, uri, data, mime):
    """Answers with the type in a header too, where this WebKitGTK and libsoup can: True
    if it did. Where they can't (an older one, or an API missing), False, and the
    request is answered as every other is, with the type alone."""
    finish_with_response = getattr(request, "finish_with_response", None)
    if not callable(finish_with_response):
        return False
    try:
        response = _with_content_type(
            Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data)), len(data), mime)
        finish_with_response(response)
        return True
    except Exception as e:  # noqa: BLE001 - answered without it, below
        print(f"[enc] {uri}: answered without a Content-Type header ({e!r})")
        return False


def _with_content_type(stream, length, mime):
    """A reply that carries its type as a Content-Type header too. A reply finished
    with a type alone shows fetch() none, and WebAssembly's streaming compile refuses
    any reply without "application/wasm" there: Ruffle then fell back to reading its
    14 MB module whole before compiling it. Only Ruffle's WebAssembly is answered so;
    every other reply is as it was. (URISchemeResponse: WebKitGTK 2.36.)"""
    import gi
    gi.require_version("Soup", "3.0" if gi.get_required_version("WebKit2") == "4.1"
                       else "2.4")
    from gi.repository import Soup
    response = WebKit2.URISchemeResponse.new(stream, length)
    response.set_content_type(mime)
    headers = Soup.MessageHeaders.new(Soup.MessageHeadersType.RESPONSE)
    headers.append("Content-Type", mime)
    response.set_http_headers(headers)
    return response


# The folder an animation is served from, and the base its relative addresses resolve
# against: on the DVD an animation and what it loads lie in one folder, and Ruffle would
# otherwise take the page's address, enc://flash/<name>.swf, so that "child.swf" asked for
# enc://flash/child.swf - the player page for an animation of that name, not the animation.
SWF_FOLDER = "enc://flash/swf/"

FLASH_CSP = ("default-src 'none'; script-src enc: 'unsafe-inline' 'wasm-unsafe-eval'; "
             "connect-src enc:; img-src enc: data: blob:; media-src enc: blob:; "
             "style-src 'unsafe-inline'; worker-src blob:")


def flash_page(name):
    """A page that plays `name` with Ruffle, or says how to install it."""
    if ruffle.location() is None:
        body = ("<p>Flash animations are played with Ruffle, which is not installed.</p>"
                "<p>Run <code>tools/install-ruffle.sh</code> from the assistant's folder, "
                "then open the animation again.</p>")
        return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><style>"
                f"body{{font:15px system-ui;margin:3em;color:#ccc;background:#222}}"
                f"</style></head><body>{body}</body></html>")
    swf = html.escape(f"{SWF_FOLDER}{name}")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{FLASH_CSP}">
<style>
html, body {{ margin: 0; height: 100%; background: #202124; overflow: hidden; }}
#player {{ position: fixed; top: 0; left: 0; width: 100vw; height: 100vh; }}
#player > * {{ display: block; width: 100vw; height: 100vh; }}
</style>
<script src="enc://flash/ruffle/ruffle.js"></script></head>
<body><div id="player"></div><script>
window.RufflePlayer = window.RufflePlayer || {{}};
window.RufflePlayer.config = {{
  autoplay: "on", unmuteOverlay: "hidden", splashScreen: false, letterbox: "on",
  contextMenu: "rightClickOnly", showSwfDownload: false, logLevel: "warn",
  openUrlMode: "deny", allowNetworking: "none"
}};
var player = window.RufflePlayer.newest().createPlayer();
document.getElementById("player").appendChild(player);
player.load({{ url: "{swf}", base: "{SWF_FOLDER}" }});
</script></body></html>"""
