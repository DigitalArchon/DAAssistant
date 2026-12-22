"""The encyclopedia's Flash animations: an animation that loads another by a relative
address gets it from the folder it was served from, as on the DVD; and Ruffle's
WebAssembly is answered so that it compiles as it arrives.

The animations here are made up on the spot (AVM1, SWF 8): a parent that draws a blue
square and loads "child.swf" into _level1 by a relative address, and a child that draws
a green one. No DVD content belongs in this repository.

Ruffle itself is not part of the suite (it is a 29 MB download): the window is tried
with a stand-in for Ruffle that resolves the child's address the way Ruffle does, and,
when DA_ASSISTANT_TEST_RUFFLE names a folder holding a real Ruffle (as
tools/install-ruffle.sh --to DIR leaves it), with that Ruffle playing the pair.
"""

import os
import shutil
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (the suite's own cache, before the app is imported)

from assistant import gtkcompat  # noqa: E402,F401
from gi.repository import Gtk  # noqa: E402,F401

from assistant import collector  # noqa: E402

# Windows are made and closed here while enc:// requests are answered on worker threads.
collector.install()

from assistant.reference import ruffle  # noqa: E402
from assistant.ui import article_view, encscheme  # noqa: E402

BLUE, GREEN = (30, 60, 230), (30, 200, 60)


def _bits(fields):
    """(width, value) pairs, packed most significant bit first, padded to a byte."""
    bits = "".join(format(value & ((1 << width) - 1), f"0{width}b") for width, value in fields)
    bits += "0" * (-len(bits) % 8)
    return bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))


def _width(*values):
    n = 1
    while not all(-(1 << (n - 1)) <= v < (1 << (n - 1)) for v in values):
        n += 1
    return n


def _rect(xmin, xmax, ymin, ymax):
    n = _width(xmin, xmax, ymin, ymax)
    return _bits([(5, n)] + [(n, v) for v in (xmin, xmax, ymin, ymax)])


def _tag(code, body=b""):
    if len(body) < 63:
        return struct.pack("<H", (code << 6) | len(body)) + body
    return struct.pack("<HI", (code << 6) | 0x3F, len(body)) + body


def _square(rgb, x, y, size=1200):
    """DefineShape of a filled square (character 1), placed at depth 1 at (x, y) twips."""
    n = _width(size, -size)
    records = [(4, 1), (4, 0),                                  # one fill bit, no line bits
               (1, 0), (1, 0), (1, 0), (1, 1), (1, 0), (1, 1),  # style change: fill 1, move
               (5, 1), (1, 0), (1, 0), (1, 1)]                  # move to (0, 0); fill 1
    for dx, dy in ((size, 0), (0, size), (-size, 0), (0, -size)):
        records += [(1, 1), (1, 1), (4, n - 2), (1, 1), (n, dx), (n, dy)]
    records += [(1, 0), (5, 0)]                                 # end of shape
    shape = (struct.pack("<H", 1) + _rect(0, size, 0, size) + bytes([1, 0]) + bytes(rgb)
             + bytes([0]) + _bits(records))
    m = _width(x, y)
    place = bytes([0x06]) + struct.pack("<HH", 1, 1) + _bits([(1, 0), (1, 0), (5, m), (m, x),
                                                              (m, y)])
    return _tag(2, shape) + _tag(26, place)


def _movie(*tags):
    body = _rect(0, 8000, 0, 6000) + struct.pack("<HH", 12 << 8, 1)
    body += _tag(69, struct.pack("<I", 0)) + _tag(9, bytes([32, 33, 36]))
    body += b"".join(tags) + _tag(1) + _tag(0)
    return b"FWS" + bytes([8]) + struct.pack("<I", 8 + len(body)) + body


def swf_pair():
    """(parent, child): the parent loads "child.swf" into _level1 by a relative address
    (ActionGetURL, as loadMovieNum compiles to)."""
    load = b"\x83" + struct.pack("<H", 18) + b"child.swf\0_level1\0" + b"\0"
    return (_movie(_square(BLUE, 400, 400), _tag(12, load)),
            _movie(_square(GREEN, 400, 4400)))


# What Ruffle does with an address a movie asks for, standing in for it: resolved against
# the base it was given, or else against the page's own address. It reports what it was
# given back in the page's title.
STAND_IN = """
window.RufflePlayer = window.RufflePlayer || {};
window.RufflePlayer.newest = function () {
  return { createPlayer: function () {
    var player = document.createElement("div");
    player.load = function (options) {
      var child = new URL("child.swf", options.base || document.baseURI).href;
      Promise.all([fetch(options.url), fetch(child)]).then(function (replies) {
        return Promise.all(replies.map(function (r) { return r.arrayBuffer(); }));
      }).then(function (bodies) {
        document.title = "loaded " + bodies[0].byteLength + " " + bodies[1].byteLength +
          " " + child;
      }, function (error) { document.title = "failed " + child + " " + error; });
    };
    return player;
  } };
};
"""


class Dvd:
    """An encyclopedia whose media folder holds the pair."""

    def __init__(self, folder):
        self.folder = folder

    def media_path(self, name):
        path = os.path.join(self.folder, name)
        return path if os.path.isfile(path) else None

    def image(self, _ident):
        return None


class RelativeLoads(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.media = os.path.join(self.dir, "MEDIA1_DATA")
        os.makedirs(self.media)
        self.parent, self.child = swf_pair()
        for name, data in (("parent.swf", self.parent), ("child.swf", self.child)):
            with open(os.path.join(self.media, name), "wb") as f:
                f.write(data)
        self.dvd = Dvd(self.media)
        self.asked = []
        resolve = encscheme.resolve

        def recorded(uri, *args, **kwargs):
            found = resolve(uri, *args, **kwargs)
            self.asked.append((uri, found[1] if found else None))
            return found

        patcher = mock.patch.object(encscheme, "resolve", recorded)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ruffle_at(self, folder):
        patcher = mock.patch.object(ruffle, "BUNDLED_DIR", folder)
        patcher.start()
        self.addCleanup(patcher.stop)

    def window(self):
        if article_view.WebKit2 is None:
            self.skipTest("needs WebKit")
        window = article_view.FlashWindow(self.dvd, "parent.swf")
        self.addCleanup(lambda: (window.destroy(), support.pump(lambda: False, 0.2)))
        self.assertIsNotNone(window.webview)
        return window

    def test_ruffle_is_given_the_animations_folder_as_its_base(self):
        folder = os.path.join(self.dir, "ruffle")
        os.makedirs(folder)
        with open(os.path.join(folder, "ruffle.js"), "w") as f:
            f.write(STAND_IN)
        self.ruffle_at(folder)
        page = encscheme.flash_page("parent.swf")
        self.assertIn('player.load({ url: "enc://flash/swf/parent.swf", '
                      'base: "enc://flash/swf/" });', page)
        # What an animation may reach is as it was: no network, the same policy.
        self.assertIn('allowNetworking: "none"', page)
        self.assertIn('openUrlMode: "deny"', page)
        self.assertEqual(encscheme.FLASH_CSP, (
            "default-src 'none'; script-src enc: 'unsafe-inline' 'wasm-unsafe-eval'; "
            "connect-src enc:; img-src enc: data: blob:; media-src enc: blob:; "
            "style-src 'unsafe-inline'; worker-src blob:"))
        self.assertIn(f'content="{encscheme.FLASH_CSP}"', page)
        self.assertEqual(encscheme.resolve("enc://flash/swf/child.swf", self.dvd),
                         (self.child, "application/x-shockwave-flash"))

    def test_a_relative_load_reaches_the_animation_beside_it(self):
        """Through the window, its page's CSP and enc://: without the base, "child.swf"
        was asked for at enc://flash/child.swf, the player page of an animation of that
        name, and the movie got HTML."""
        folder = os.path.join(self.dir, "ruffle")
        os.makedirs(folder)
        with open(os.path.join(folder, "ruffle.js"), "w") as f:
            f.write(STAND_IN)
        self.ruffle_at(folder)
        view = self.window().webview
        self.assertTrue(support.pump(lambda: (view.get_title() or "").startswith(
            ("loaded", "failed")), 20), self.asked)
        self.assertEqual(view.get_title(), f"loaded {len(self.parent)} {len(self.child)} "
                                           "enc://flash/swf/child.swf")
        self.assertIn(("enc://flash/swf/child.swf", "application/x-shockwave-flash"),
                      self.asked)
        self.assertNotIn("enc://flash/child.swf", [uri for uri, _ in self.asked])

    @unittest.skipUnless(os.path.isfile(os.path.join(
        os.environ.get("DA_ASSISTANT_TEST_RUFFLE") or "/nonexistent", "ruffle.js")),
        "DA_ASSISTANT_TEST_RUFFLE names no Ruffle (tools/install-ruffle.sh --to DIR)")
    def test_ruffle_plays_the_animation_a_relative_load_brings(self):
        self.ruffle_at(os.environ["DA_ASSISTANT_TEST_RUFFLE"])
        view = self.window().webview
        self.assertTrue(support.pump(lambda: ("enc://flash/swf/child.swf",
                                              "application/x-shockwave-flash") in self.asked,
                                     60), self.asked)
        self.assertNotIn("enc://flash/child.swf", [uri for uri, _ in self.asked])

        def colours():
            shot = {}
            from gi.repository import WebKit2
            view.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.NONE,
                              None, lambda v, result: shot.update(
                                  surface=v.get_snapshot_finish(result)))
            support.pump(lambda: "surface" in shot, 10)
            surface = shot["surface"]
            data, stride = bytes(surface.get_data()), surface.get_stride()
            seen = set()
            for y in range(0, surface.get_height(), 4):
                for x in range(0, surface.get_width(), 4):
                    b, g, r = data[y * stride + 4 * x:y * stride + 4 * x + 3]
                    for name, rgb in (("blue", BLUE), ("green", GREEN)):
                        if all(abs(a - e) < 30 for a, e in zip((r, g, b), rgb)):
                            seen.add(name)
            return seen

        found = set()
        self.assertTrue(support.pump(lambda: found.update(colours()) or found >= {
            "blue", "green"}, 30), found)


# Compiles a WebAssembly module as Ruffle does, streaming it, and says how that went.
STREAMING = """
WebAssembly.compileStreaming(fetch("enc://flash/ruffle/empty.wasm")).then(
  function () { document.title = "streamed"; },
  function (error) { document.title = "refused " + error; });
"""


class OlderRequest:
    """A stand-in for WebKit's request before WebKitGTK 2.36, which has no
    finish_with_response, noting how it was answered."""

    def __init__(self):
        self.answers = []

    def finish(self, _stream, length, mime):
        self.answers.append(("finish", length, mime))

    def finish_error(self, error):
        self.answers.append(("error", error.message))


class Answers(OlderRequest):
    """A stand-in for WebKit's request, noting how it was answered."""

    def finish_with_response(self, response):
        self.answers.append(("response", type(response).__name__))


class WasmReplies(unittest.TestCase):
    """Ruffle compiles its WebAssembly as it arrives (instantiateStreaming), which takes
    only a reply whose Content-Type header says application/wasm; an enc:// reply that
    carried the type alone made it read all 14 MB first, and warn."""

    def setUp(self):
        self.ruffle = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.ruffle, ignore_errors=True)
        with open(os.path.join(self.ruffle, "ruffle.js"), "w") as f:
            f.write(STREAMING)
        with open(os.path.join(self.ruffle, "empty.wasm"), "wb") as f:
            f.write(b"\0asm\x01\0\0\0")         # a module with nothing in it
        patcher = mock.patch.object(ruffle, "BUNDLED_DIR", self.ruffle)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_the_webassembly_is_answered_with_a_header(self):
        if article_view.WebKit2 is None:
            self.skipTest("needs WebKit")

        class Request:
            def __init__(self):
                self.answers = []

            def finish(self, _stream, length, mime):
                self.answers.append(("finish", length, mime))

            def finish_with_response(self, response):
                self.answers.append(("response", type(response).__name__))

        for name, answer in (("ruffle.js", ("finish", len(STREAMING), "text/javascript")),
                             ("empty.wasm", ("response", "URISchemeResponse"))):
            request = Request()
            encscheme._finish(request, f"enc://flash/ruffle/{name}",
                              encscheme.resolve(f"enc://flash/ruffle/{name}", Dvd(self.ruffle)))
            self.assertEqual(request.answers, [answer], name)

    def _answer_wasm(self, request):
        uri = "enc://flash/ruffle/empty.wasm"
        encscheme._finish(request, uri, encscheme.resolve(uri, Dvd(self.ruffle)))
        return request.answers

    def test_without_the_header_the_webassembly_is_answered_all_the_same(self):
        # An older WebKitGTK or libsoup, or a missing API: the reply with a header can't be
        # made. The request is answered as before, with the type alone, not left waiting.
        for problem in (AttributeError("'gi.repository.WebKit2' object has no attribute "
                                       "'URISchemeResponse'"),
                        ValueError("Namespace Soup not available for version 2.4")):
            with mock.patch.object(encscheme, "_with_content_type", side_effect=problem):
                self.assertEqual(self._answer_wasm(Answers()),
                                 [("finish", 8, encscheme.WASM)], repr(problem))

    def test_a_request_that_takes_no_response_is_answered_all_the_same(self):
        self.assertEqual(self._answer_wasm(OlderRequest()), [("finish", 8, encscheme.WASM)])

    def test_a_request_that_cannot_be_answered_is_failed(self):
        class Refusing(Answers):
            def finish(self, _stream, _length, _mime):
                raise TypeError("finish refused")

            def finish_with_response(self, _response):
                raise TypeError("finish_with_response refused")

        for name in ("ruffle.js", "empty.wasm"):
            request = Refusing()
            uri = f"enc://flash/ruffle/{name}"
            encscheme._finish(request, uri, encscheme.resolve(uri, Dvd(self.ruffle)))
            self.assertEqual([kind for kind, *_ in request.answers], ["error"], name)

    def test_the_webassembly_compiles_as_it_arrives(self):
        if article_view.WebKit2 is None:
            self.skipTest("needs WebKit")
        window = article_view.FlashWindow(Dvd(self.ruffle), "any.swf")
        self.addCleanup(lambda: (window.destroy(), support.pump(lambda: False, 0.2)))
        view = window.webview
        self.assertTrue(support.pump(lambda: (view.get_title() or "").startswith(
            ("streamed", "refused")), 20))
        self.assertEqual(view.get_title(), "streamed")


if __name__ == "__main__":
    unittest.main()
