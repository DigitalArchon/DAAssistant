"""Ask Encyclopedia: the DVD's tables, the import, search, the viewer's pages and enc://.

The DVD here is made up on the spot, in the DVD's own layout - zip archives of AxionDB
tables, the picture store, the media folders - with invented articles. No real
encyclopedia text belongs in this repository.
"""

import gzip
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (the suite's own cache, before the app is imported)

from assistant import gtkcompat  # noqa: F401
from gi.repository import GLib, Gtk

from assistant import collector

# Windows are made and closed here while lookups and searches run on worker threads; a
# cycle collected on one of those would finalize a WebView there, and WebKit aborts.
collector.install()

from assistant import prompts
from assistant.config import Config
from assistant.reference import axion, encyclopedia_html, ruffle
from assistant.reference.encyclopedia import (
    Encyclopedia, EncyclopediaError, byline, check_quotes, citation_of, cited,
    contributors_of, fts_query, import_dvd, nearest, plain_citations, query_terms,
    read_json, research_context, section_media, sections_of)
from assistant.ui import encscheme

GIF = b"GIF89a" + b"\x01\x00\x01\x00\x00\x00\x00;"


def page(title, body):
    """A page the way the DVD's are laid out, furniture and all: the body ends in the
    "back to top" link whose id marks where it ends, then the citation box, with the
    gaps the DVD's browser filled in."""
    return (f"<html><head><title>{title}</title><script>furniture()</script></head>"
            f'<body><div id="headerPane"><a href="workspace:addItem">Add</a></div>'
            f'<div id="articleBody">{body}<a onclick="scrollToTop()" '
            f'href="javascript:void(0);" title="back to top" id="articleTop">Back to Top'
            f'</a></div><div id="cite"><h2 class="citationHead"><span class="text">'
            f'To cite this page:</span></h2><ul class="citations"><li><i>MLA Style:</i>'
            f'\r\n  &nbsp;\r\n  <b>"{title}\r\n  ." </b>The Made-up Encyclopedia. \r\n'
            f"  <u>__CITATION_PRODUCT_NAME__</u>.&nbsp;\r\n  Chicago:&nbsp;Made-up Press, "
            f"__CITATION_YEAR__.\r\n</li><li><i>APA Style:</i> &nbsp; <b>{title}. </b>"
            f"(__CITATION_YEAR__). The Made-up Encyclopedia. "
            f"<i>__CITATION_PRODUCT_NAME__.</i>&nbsp; Chicago:&nbsp;Made-up Press.</li></ul>"
            f'</div><div class="clear">&nbsp;</div></body></html>')


AUTHORS = ('<a class="authcr" href="ebcid:com.example.oec2.identifier.AuthorIdentifier?'
           'authorId=1">Ann Writer</a><a class="authcr" href="ebcid:com.example.oec2.'
           'identifier.AuthorIdentifier?authorId=2">Bo Scribe</a>')


ZORBLAX = page("Zorblax", (
    '<a id="9000001.toc"></a><h2>Introduction</h2><div class="h1"><p>'
    '<div class="assembly"><a class="asset" href="ebcid:com.example.oec2.identifier.'
    'AssemblyIdentifier?assemblyId=5&type=A"><img class="thumb" src="ebcid:com.example.'
    'oec2.identifier.ThumbBinaryIdentifier?binaryId=77" alt="Photograph:a zorblax" />'
    '<div class="clear">&nbsp;</div></a><ul class="captions"><li class="thumbcap">A zorblax '
    'at rest.</li></ul></div>a made-up <a href="ebcid:com.example.oec2.identifier.'
    'ArticleIdentifier?articleId=2&library=EB&title=quuxland#9000002.toc">quuxland</a> '
    'creature known for humming.</p></div>'
    '<h2 id="1.toc">Diet</h2><p>Zorblaxes eat moonberries <a href="ebcid:com.example.'
    'oec2.identifier.IndexEntryContentIdentifier?idxStructId=9" name="1.hook"></a>and '
    'nothing else.</p>' + AUTHORS +
    '<h2 id="2.toc">Migration</h2><p>Every winter they cross the glimmer sea. '
    '<a href="ebcid:com.example.oec2.identifier.MultimediaAssemblyIdentifier?'
    'assemblyId=5&type=A">Watch the crossing</a>.</p>'
    '<h2 id="3.toc">Additional Reading</h2><p>A. Author, <i>Zorblaxes</i> (2001).</p>'))
QUUXLAND = page("quuxland", "<p>A country of zorblaxes and moonberries.</p>")
STUDENT = page("Zorblax", "<p>Zorblaxes are small and hum a lot.</p>")
KIDS = page("moonberry", "<p>Moonberries are blue fruit that zorblaxes love.</p>")
PICTURE = page("Zorblax: at rest", (
    '<center><div><img src="ebcid:com.example.oec2.identifier.FullBinaryIdentifier?'
    'binaryId=77"><br><p>A zorblax at rest.</p><br><i>&copy; Made-up Photos</i></div>'
    "</center>"))
FILM = page("Zorblax: the crossing", (
    '<center><div><div id="embedTag"><embed height="240" width="320" '
    'src="file://MEDIA/12.flv" name="jwMediaPlayer"></embed></div><br><p>Zorblaxes '
    "crossing the glimmer sea.&crarr;(5 sec)</p><br><i>Made-up Films</i></div></center>"))
ANIMATION = page("Zorblax: humming", (
    '<embed src="file://MEDIA/13.swf"><p>How a zorblax hums.</p>'))
# An article previewing the animation as the DVD's do: by a picture of the animation's
# own number, which the DVD keeps as an empty entry (make_dvd), and alt text naming
# what it previews.
HUMMING = page("Zorblax humming", (
    '<h2>Introduction</h2><p><div class="assembly"><a class="asset" href="ebcid:com.'
    'example.oec2.identifier.MultimediaAssemblyIdentifier?assemblyId=6&type=A"><img '
    'class="thumb" width="100" height="65" src="ebcid:com.example.oec2.identifier.'
    'ThumbBinaryIdentifier?binaryId=13" alt="Interactive:How a zorblax hums." /><div '
    'class="clear">&nbsp;</div></a><ul class="captions"><li class="thumbcap">How a '
    'zorblax hums.</li></ul></div>Zorblaxes hum at dusk.</p>'))


def write_table(root, group, path, values, compress=True):
    """An AxionDB table of {key: bytes}, unpacked under root/group, or zipped."""
    data, lobs = b"", b""
    for key, value in values.items():
        if compress:
            value = gzip.compress(value.encode() if isinstance(value, str) else value)
        data += struct.pack(">iBqi", key, 1, len(lobs), len(value))
        lobs += value
    name = path.rsplit("/", 1)[-1]
    return {f"{group}/{path}/{name}.data": data,
            f"{group}/{path}/lobs/CACHE_VALUE": lobs}


def make_dvd(root, articles=None):
    """A made-up DVD folder: what import_dvd reads, in the places it reads it."""
    articles = articles or {"EB": {1: ZORBLAX, 2: QUUXLAND}, "EBI": {101: STUDENT},
                            "EBK": {201: KIDS}}
    with zipfile.ZipFile(os.path.join(root, "ARTICLE_DATA.zip"), "w",
                         zipfile.ZIP_DEFLATED) as z:
        for library, pages in articles.items():
            for name, data in write_table(root, "ARTICLE_DATA", f"articledb/{library}",
                                          pages).items():
                z.writestr(name, data)
    with zipfile.ZipFile(os.path.join(root, "INSTALL_DATA.zip"), "w",
                         zipfile.ZIP_DEFLATED) as z:
        # Pictures' and films' assemblies are numbered separately: both have a 5.
        for table, values in (("ASSEMBLY", {5: PICTURE}),
                              ("MULTIMEDIAASSEMBLY", {5: FILM, 6: ANIMATION})):
            for name, data in write_table(root, "INSTALL_DATA", f"installdb/{table}",
                                          values).items():
                z.writestr(name, data)
    # 13 is the animation's preview, empty: the DVD has no picture for a film's,
    # sound's or animation's preview, only an entry with nothing in it.
    for name, data in write_table(root, "IMAGE_DATA", "imagedb/IMAGE", {77: GIF, 13: b""},
                                  compress=False).items():
        path = os.path.join(root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
    media = os.path.join(root, "MEDIA2_DATA", "multimedia")
    os.makedirs(media)
    for name in ("12.flv", "13.swf"):
        with open(os.path.join(media, name), "wb") as f:
            f.write(b"FLV" if name.endswith(".flv") else b"FWS made-up")


class DvdCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.dvd = os.path.join(self.dir, "dvd")
        os.makedirs(self.dvd)
        make_dvd(self.dvd)
        self.data = os.path.join(self.dir, "data")
        self.config = types.SimpleNamespace(encyclopedia_dir=self.dvd)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def imported(self):
        encyclopedia = Encyclopedia(self.config, data_dir=self.data)
        encyclopedia.import_from(self.dvd)
        return encyclopedia


class Collector(unittest.TestCase):
    def test_returning_memory_is_coalesced_and_off_the_main_loop(self):
        ran = threading.Event()
        threads = []

        def trim():
            threads.append(threading.current_thread())
            ran.set()

        with mock.patch.object(collector, "_trim_pending", False), \
                mock.patch.object(collector, "_trim", trim):
            collector.trim_after_collection()
            collector.trim_after_collection()
            collector._collect()
            self.assertTrue(ran.wait(2))
            self.assertFalse(collector._trim_pending)
            self.assertEqual(len(threads), 1)
            self.assertIsNot(threads[0], threading.main_thread())

    def test_cycles_are_collected_on_the_main_loop_only(self):
        import gc
        collector.install()
        collector.install()                     # twice is once
        self.assertFalse(gc.isenabled())
        self.assertTrue(collector._collect())   # and it keeps running


class Tables(unittest.TestCase):
    def test_rows_are_fixed_width_and_absent_ones_skipped(self):
        data = struct.pack(">iBqi", 7, 1, 0, 3) + struct.pack(">iBqi", 8, 0, 0, 0)
        self.assertEqual(axion.parse_rows(data), [(7, 0, 3)])
        with self.assertRaises(axion.AxionError):
            axion.parse_rows(data[:-1])

    def test_a_table_reads_the_same_zipped_or_unpacked(self):
        root = tempfile.mkdtemp()
        try:
            files = write_table(root, "G", "db/T", {3: "three", 1: "one"})
            with zipfile.ZipFile(os.path.join(root, "G.zip"), "w") as z:
                for name, data in files.items():
                    z.writestr(name, data)
            zipped = dict(axion.Table(root, "G", "db/T").values())
            for name, data in files.items():
                os.makedirs(os.path.dirname(os.path.join(root, name)), exist_ok=True)
                with open(os.path.join(root, name), "wb") as f:
                    f.write(data)
            unpacked = axion.Table(root, "G", "db/T")
            self.assertIsNotNone(unpacked.lob_path())
            self.assertEqual(zipped, dict(unpacked.values()))
            self.assertEqual(axion.unpack(zipped[3]), "three")
            with self.assertRaises(axion.AxionError):
                axion.Table(root, "G", "db/Missing")
        finally:
            shutil.rmtree(root)

    def test_a_row_longer_than_any_is_refused_not_read(self):
        # A length is a signed number in the row, and read(-1) reads to the end: the
        # gigabytes of a CACHE_VALUE after it.
        root = tempfile.mkdtemp()
        try:
            for name, data in write_table(root, "G", "db/T", {3: "three"}).items():
                os.makedirs(os.path.dirname(os.path.join(root, name)), exist_ok=True)
                with open(os.path.join(root, name), "wb") as f:
                    f.write(data)
            for length in (-1, axion.MAX_VALUE + 1):
                with open(os.path.join(root, "G", "db", "T", "T.data"), "wb") as f:
                    f.write(struct.pack(">iBqi", 3, 1, 0, length))
                with self.assertRaisesRegex(axion.AxionError, "key 3 has a length of"):
                    list(axion.Table(root, "G", "db/T").values())
        finally:
            shutil.rmtree(root)

    def test_a_page_is_unpacked_only_so_far(self):
        import tracemalloc
        page = "<p>" + "zorblax " * 2000 + "</p>"
        packed = gzip.compress(page.encode())
        self.assertEqual(axion.unpack(packed), page)
        # Several members are one page, as gzip reads them.
        self.assertEqual(axion.unpack(packed + b"\x00\x00" + gzip.compress(b"more")),
                         page + "more")
        self.assertEqual(axion.unpack(b"not gzip"), b"not gzip")
        for broken in (packed[:-20], packed + b"garbage", packed[:12] + b"\xff" * 40):
            with self.assertRaises(axion.AxionError):
                axion.unpack(broken)
        # One that unpacks to more is refused as soon as it would be: not unpacked
        # whole first, as gzip.decompress unpacked it.
        bomb = gzip.compress(b"\x00" * (16 << 20))
        tracemalloc.start()
        try:
            with self.assertRaisesRegex(axion.AxionError, "more than 1 MB"):
                axion.unpack(bomb, most=1 << 20)
            _now, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 4 << 20)


class Articles(unittest.TestCase):
    def test_sections_split_at_headings_and_leave_out_pictures_and_furniture(self):
        sections = sections_of(ZORBLAX)
        self.assertEqual([h for h, _t in sections],
                         ["Introduction", "Diet", "Migration", "Additional Reading"])
        intro = sections[0][1]
        self.assertEqual(intro, "a made-up quuxland creature known for humming.")
        self.assertNotIn("cite", " ".join(t for _h, t in sections))

    def test_contributors_end_their_section_as_a_byline(self):
        diet = dict(sections_of(ZORBLAX))["Diet"]
        self.assertEqual(diet, "Zorblaxes eat moonberries and nothing else.\n"
                               "By Ann Writer and Bo Scribe")
        self.assertEqual(contributors_of(ZORBLAX), ["Ann Writer", "Bo Scribe"])

    def test_bylines_read_as_english_and_long_ones_are_cut(self):
        self.assertEqual(byline([]), "")
        self.assertEqual(byline(["A"]), "By A")
        self.assertEqual(byline(["A", "B", "C"]), "By A, B and C")
        self.assertEqual(byline(["A", "B", "C", "D"], most=3), "By A, B, C and D")
        self.assertEqual(byline(list("ABCDEF"), most=3), "By A, B, C and 3 others")

    def test_the_back_to_top_link_the_body_is_cut_inside_is_not_text(self):
        # The end marker is that link's id, so the body ended in half a tag, which
        # every article's last section carried as text.
        last = sections_of(ZORBLAX)[-1][1]
        self.assertEqual(last, "A. Author, Zorblaxes (2001).")
        self.assertNotIn("<", " ".join(t for _h, t in sections_of(QUUXLAND)))

    def test_the_citation_box_drops_what_the_dvds_browser_filled_in(self):
        from assistant.reference.encyclopedia import text_of
        self.assertEqual(text_of(citation_of(ZORBLAX)),
                         "To cite this page:\n"
                         'MLA Style: "Zorblax." The Made-up Encyclopedia. Chicago: '
                         "Made-up Press.\n"
                         "APA Style: Zorblax. The Made-up Encyclopedia. Chicago: "
                         "Made-up Press.")
        self.assertEqual(citation_of("<p>no box</p>"), "")

    def test_query_terms_drop_the_asking(self):
        self.assertEqual(query_terms("Why did the Zorblax migrate, and how?"),
                         ["zorblax", "migrate"])
        self.assertEqual(fts_query(['a"b', "c"], any_of=True), '"a""b" OR "c"')


class Import(DvdCase):
    def test_everything_is_imported_and_counted(self):
        meta = import_dvd(self.dvd, os.path.join(self.data, "b.sqlite"))
        self.assertEqual((meta["EB"], meta["EBI"], meta["EBK"]), (2, 1, 1))
        self.assertEqual((meta["assembly"], meta["multimediaassembly"]), (1, 2))
        self.assertEqual((meta["images"], meta["media"]), (2, 2))

    def test_an_article_keeps_its_page_title_summary_and_picture(self):
        article = self.imported().article(1)
        self.assertEqual(article["title"], "Zorblax")
        self.assertEqual(article["library_name"], "Encyclopedia")
        self.assertEqual(article["image"], 77)
        self.assertEqual(article["summary"], "a made-up quuxland creature known for humming.")
        self.assertEqual(article["page"], ZORBLAX)
        self.assertEqual(article["sections"], 4)

    def test_pictures_and_films_with_the_same_number_are_both_kept(self):
        encyclopedia = self.imported()
        picture = encyclopedia.assembly(5)
        film = encyclopedia.assembly(5, "media")
        self.assertEqual((picture["image"], picture["caption"], picture["credit"]),
                         (77, "A zorblax at rest.", "© Made-up Photos"))
        self.assertEqual((film["media"], film["caption"]),
                         ("12.flv", "Zorblaxes crossing the glimmer sea. (5 sec)"))

    def test_pictures_and_films_are_read_from_the_dvd_folder(self):
        encyclopedia = self.imported()
        self.assertEqual(encyclopedia.image(77), (GIF, "image/gif"))
        self.assertIsNone(encyclopedia.image(78))
        self.assertTrue(encyclopedia.media_path("12.flv").endswith(
            os.path.join("MEDIA2_DATA", "multimedia", "12.flv")))
        self.assertIsNone(encyclopedia.media_path("../12.flv"))

    def test_a_pictures_row_is_read_only_within_its_file(self):
        import sqlite3
        from assistant.reference import encyclopedia as module
        encyclopedia = self.imported()
        lobs = os.path.join(self.dvd, "IMAGE_DATA", "imagedb", "IMAGE", "lobs",
                            "CACHE_VALUE")
        size = os.path.getsize(lobs)

        def row(offset, length):
            encyclopedia.close()
            db = sqlite3.connect(encyclopedia.path)
            db.execute("UPDATE images SET offset = ?, length = ? WHERE id = 77",
                       (offset, length))
            db.commit()
            db.close()

        for offset, length in ((0, -1), (0, size + 1), (size, 1), (-5, 3),
                               (1 << 40, 10)):
            row(offset, length)
            self.assertIsNone(encyclopedia.image(77), (offset, length))
        row(0, len(GIF))
        self.assertEqual(encyclopedia.image(77), (GIF, "image/gif"))
        with mock.patch.object(module, "MAX_VALUE", len(GIF) - 1):
            self.assertIsNone(encyclopedia.image(77))

    def test_a_failed_import_leaves_the_last_one_in_use(self):
        encyclopedia = self.imported()
        os.unlink(os.path.join(self.dvd, "INSTALL_DATA.zip"))
        with self.assertRaises(axion.AxionError):
            encyclopedia.import_from(self.dvd)
        self.assertEqual(encyclopedia.article(2)["title"], "quuxland")
        self.assertFalse(os.path.exists(encyclopedia.path + ".new"))
        self.assertIsNone(encyclopedia.importing)

    def test_a_cancelled_import_says_so_and_changes_nothing(self):
        cancel = threading.Event()
        cancel.set()
        encyclopedia = Encyclopedia(self.config, data_dir=self.data)
        with self.assertRaises(EncyclopediaError):
            encyclopedia.import_from(self.dvd, cancel=cancel)
        self.assertFalse(encyclopedia.available())

    def _import_held(self, encyclopedia, hold):
        """An import of the DVD on a thread of its own, held where it reads its first
        caption until hold() returns; (the thread, what it raised, the event set once
        it is held there)."""
        from assistant.reference import encyclopedia as module
        held, raised, caption = threading.Event(), [], module._assembly_row

        def holding(*args):
            held.set()
            hold()
            return caption(*args)

        def run():
            try:
                encyclopedia.import_from(self.dvd)
            except BaseException as e:
                raised.append(e)

        patch = mock.patch.object(module, "_assembly_row", holding)
        patch.start()
        self.addCleanup(patch.stop)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.assertTrue(held.wait(10), "the import never got as far as the captions")
        return thread, raised

    def test_quitting_stops_an_import_and_removes_what_it_had_built(self):
        # An import left running as the app quit was stopped in the middle, and its
        # half-built database of gigabytes stayed on disk until the next import.
        encyclopedia = Encyclopedia(self.config, data_dir=self.data)
        thread, raised = self._import_held(encyclopedia,
                                           lambda: encyclopedia._stop.wait(10))
        # Built in files of their own names (atomic.temp_beside), never a fixed one.
        building, _new = encyclopedia._partial
        self.assertTrue(os.path.exists(building))
        self.assertNotEqual(building, encyclopedia.path + ".new.importing")
        encyclopedia.stop_import()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual([str(e) for e in raised], ["Import cancelled"])
        self.assertEqual(os.listdir(self.data), [])
        self.assertIsNone(encyclopedia.importing)
        encyclopedia.stop_import()                  # with none running: nothing

    def test_and_removes_it_even_from_an_import_that_does_not_stop_in_time(self):
        encyclopedia = Encyclopedia(self.config, data_dir=self.data)
        release = threading.Event()
        thread, raised = self._import_held(encyclopedia, lambda: release.wait(10))
        started = time.monotonic()
        encyclopedia.stop_import(wait=0.2)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(os.listdir(self.data), [])
        release.set()
        thread.join(10)
        self.assertEqual([str(e) for e in raised], ["Import cancelled"])
        self.assertEqual(os.listdir(self.data), [])

    def test_one_stopped_within_the_databases_own_work_is_stopped_too(self):
        # The search index's last optimisation is one statement, and a long one.
        encyclopedia = Encyclopedia(self.config, data_dir=self.data)
        cancel = threading.Event()

        def progress(_fraction, message):
            if message.startswith("Optimising"):
                cancel.set()

        with self.assertRaisesRegex(EncyclopediaError, "Import cancelled"):
            encyclopedia.import_from(self.dvd, progress, cancel)
        self.assertEqual(os.listdir(self.data), [])

    def test_pictures_and_films_come_from_the_folder_imported_from(self):
        # Imported from a folder typed in Settings, which was then cancelled: the
        # pictures were looked for in the folder Settings had before.
        before = os.path.join(self.dir, "before")
        os.makedirs(before)
        encyclopedia = Encyclopedia(types.SimpleNamespace(encyclopedia_dir=before),
                                    data_dir=self.data)
        encyclopedia.import_from(self.dvd)
        self.assertEqual(encyclopedia.dvd(), self.dvd)
        self.assertEqual(encyclopedia.image(77), (GIF, "image/gif"))
        self.assertTrue(encyclopedia.media_path("12.flv").startswith(self.dvd))
        # Moved since, to where Settings now says it is, it is found there.
        os.rmdir(before)
        os.rename(self.dvd, before)
        self.assertEqual(encyclopedia.dvd(), before)
        self.assertEqual(encyclopedia.image(77), (GIF, "image/gif"))

    def test_a_dvd_folder_named_with_brackets_finds_its_films(self):
        # Searched for as a pattern, "[2015]" stood for one of four characters, and
        # no film was found.
        dvd = os.path.join(self.dir, "Encyclopedia [2015] *DVD?")
        os.makedirs(dvd)
        make_dvd(dvd)
        meta = import_dvd(dvd, os.path.join(self.data, "b.sqlite"))
        self.assertEqual(meta["media"], 2)

    def test_a_database_whose_path_has_uri_characters_opens(self):
        data = os.path.join(self.dir, "data #1 ?50%")
        encyclopedia = Encyclopedia(self.config, data_dir=data)
        encyclopedia.import_from(self.dvd)
        self.assertTrue(encyclopedia.available())
        self.assertEqual(encyclopedia.article(1)["title"], "Zorblax")
        # Nor is an empty database made where the path was cut at the "#".
        self.assertFalse(os.path.exists(os.path.join(self.dir, "data ")))

    def test_a_database_that_cannot_be_read_is_let_go_of(self):
        import sqlite3
        encyclopedia = Encyclopedia(self.config, data_dir=self.data)
        os.makedirs(self.data)
        sqlite3.connect(encyclopedia.path).close()      # a database, but no import
        opened, connect = [], sqlite3.connect

        def recording(*args, **kwargs):
            opened.append(connect(*args, **kwargs))
            return opened[-1]

        with mock.patch.object(sqlite3, "connect", recording):
            self.assertIsNone(encyclopedia.status())
        self.assertEqual(len(opened), 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            opened[0].execute("SELECT 1")               # it was closed

    def test_an_import_from_an_older_version_is_not_read(self):
        encyclopedia = self.imported()
        import sqlite3
        encyclopedia.close()
        db = sqlite3.connect(encyclopedia.path)
        db.execute("UPDATE meta SET value = '0' WHERE key = 'schema'")
        db.commit()
        db.close()
        self.assertFalse(encyclopedia.available())
        with self.assertRaises(EncyclopediaError):
            encyclopedia.article(1)


class Search(DvdCase):
    def test_an_exact_title_comes_first_in_every_edition(self):
        found = self.imported().search("zorblax")
        self.assertEqual([r["id"] for r in found[:2]], [1, 101])

    def test_of_several_titled_alike_the_longest_comes_first(self):
        root = tempfile.mkdtemp()
        try:
            make_dvd(root, {"EB": {7: page("Rome", "<p>A small town.</p>"),
                                   8: page("Rome", "<p>" + "A great city. " * 200 + "</p>")},
                            "EBI": {}, "EBK": {}})
            encyclopedia = Encyclopedia(types.SimpleNamespace(encyclopedia_dir=root),
                                        data_dir=os.path.join(root, "data"))
            encyclopedia.import_from(root)
            self.assertEqual([r["id"] for r in encyclopedia.search("rome")[:2]], [8, 7])
        finally:
            shutil.rmtree(root)

    def test_every_word_before_any_word(self):
        found = self.imported().search("moonberries quuxland")
        self.assertEqual(found[0]["id"], 2)            # has both
        self.assertIn(201, [r["id"] for r in found])   # has one, still offered

    def test_a_question_finds_the_article_by_its_section(self):
        found = self.imported().search("Where do zorblaxes migrate in winter?")
        self.assertEqual(found[0]["id"], 1)

    def test_common_words_alone_are_searched_for_all_together(self):
        # Every word of "The Who" is a stopword, so nothing was searched for, and the
        # article on the band was not found.
        root = tempfile.mkdtemp()
        try:
            make_dvd(root, {"EB": {7: page("Who, The", "<p>A made-up band of zorblaxes "
                                                       "who hum.</p>"),
                                   8: ZORBLAX},
                            "EBI": {}, "EBK": {}})
            encyclopedia = Encyclopedia(types.SimpleNamespace(encyclopedia_dir=root),
                                        data_dir=os.path.join(root, "data"))
            encyclopedia.import_from(root)
            for query in ("The Who", "who", "WHO?"):
                self.assertEqual([r["id"] for r in encyclopedia.search(query)][:1], [7],
                                 query)
            # All of them, not any: "the" alone is in every article.
            self.assertEqual(encyclopedia.search("why is it?"), [])
        finally:
            shutil.rmtree(root)


class Spelling(DvdCase):
    """A word no article has, taken for a misspelling (Encyclopedia.find): put right
    when it clearly is one, against the words of the titles, headings and openings."""

    def other(self, articles):
        """An encyclopedia imported from a made-up DVD of `articles` (EB's)."""
        root = tempfile.mkdtemp(dir=self.dir)
        make_dvd(root, {"EB": articles, "EBI": {}, "EBK": {}})
        encyclopedia = Encyclopedia(types.SimpleNamespace(encyclopedia_dir=root),
                                    data_dir=os.path.join(root, "data"))
        encyclopedia.import_from(root)
        return encyclopedia

    def test_a_misspelt_word_is_put_right_and_what_was_searched_for_said(self):
        found = self.imported().find("quuxlnad")
        self.assertEqual(found["query"], "quuxland")
        self.assertEqual(found["results"][0]["id"], 2)

    def test_only_the_misspelt_word_is_put_right(self):
        found = self.imported().find("moonbery diet")
        self.assertEqual(found["query"], "moonberry diet")
        self.assertEqual(found["results"][0]["id"], 1)

    def test_a_word_the_index_has_is_left_as_it_is(self):
        encyclopedia = self.imported()
        self.assertEqual(encyclopedia.find("zorblax"), {
            "query": "zorblax", "results": encyclopedia.search("zorblax"),
            "spellings": []})
        # Nor one that is only an inflection of one: the index stems its words.
        self.assertEqual(encyclopedia.find("humming")["query"], "humming")

    def test_with_none_clearly_meant_each_is_offered_and_nothing_put_right(self):
        encyclopedia = self.other({7: page("Guard", "<p>One who keeps watch.</p>"),
                                   8: page("Gourd", "<p>A hard-shelled fruit.</p>")})
        found = encyclopedia.find("the gaurd")
        self.assertEqual((found["query"], found["results"]), ("the gaurd", []))
        self.assertCountEqual(found["spellings"], ["the Guard", "the Gourd"])
        self.assertEqual(encyclopedia.find(found["spellings"][0])["results"][0]["title"],
                         found["spellings"][0][4:])

    def test_a_number_and_a_short_word_are_not_respelt(self):
        encyclopedia = self.other({7: page("Battle of 1066", "<p>A made-up war.</p>")})
        self.assertEqual(encyclopedia.find("1067")["spellings"], [])
        self.assertEqual(encyclopedia.find("1067")["query"], "1067")

    def test_the_words_are_of_the_import_in_use(self):
        # Gathered once, and let go of with the database a new import replaces.
        encyclopedia = self.imported()
        self.assertEqual(encyclopedia.find("glimerfish")["spellings"], [])
        root = tempfile.mkdtemp(dir=self.dir)
        make_dvd(root, {"EB": {9: page("Glimmerfish", "<p>A fish of light.</p>")},
                        "EBI": {}, "EBK": {}})
        encyclopedia.import_from(root)
        found = encyclopedia.find("glimerfish")
        self.assertEqual((found["query"], found["results"][0]["id"]), ("Glimmerfish", 9))


class Context(DvdCase):
    def test_a_short_article_goes_whole(self):
        text = self.imported().context(1, "what do they eat?")
        self.assertTrue(text.startswith('Article "Zorblax" from the Encyclopedia (2015):'))
        self.assertIn("## Diet\nZorblaxes eat moonberries and nothing else.", text)
        self.assertIn("## Migration", text)

    def test_a_long_one_keeps_its_introduction_and_what_matches(self):
        text = self.imported().context(1, "Where do they migrate?", budget=170)
        self.assertIn("## Introduction", text)
        self.assertIn("## Migration", text)
        self.assertNotIn("## Diet", text)
        self.assertIn("Sections left out: Diet; Additional Reading", text)


class Gather(DvdCase):
    def test_a_question_finds_its_sections_with_their_pictures_and_films(self):
        passages = self.imported().gather("Where do zorblaxes migrate in winter?")
        first = passages[0]
        self.assertEqual((first["title"], first["heading"]), ("Zorblax", "Migration"))
        self.assertEqual(first["text"], "Every winter they cross the glimmer sea. Watch "
                                        "the crossing.")
        film, = first["films"]
        self.assertEqual((film["assembly"], film["media"]), (5, "12.flv"))
        self.assertEqual(first["pictures"], [])
        intro = next(p for p in passages if p["heading"] == "Introduction"
                     and p["article"] == 1)
        self.assertEqual(intro["pictures"], [(5, 77, "A zorblax at rest.")])

    def test_passages_name_their_contributors_and_credit_their_pictures(self):
        passages = self.imported().gather("What do zorblaxes eat?")
        diet = next(p for p in passages if p["heading"] == "Diet")
        self.assertEqual(diet["contributors"], ["Ann Writer", "Bo Scribe"])
        intro = next(p for p in self.imported().gather("zorblax humming creature")
                     if p["heading"] == "Introduction" and p["article"] == 1)
        self.assertEqual(intro["credits"], {5: "© Made-up Photos"})
        film, = next(p for p in self.imported().gather("zorblaxes migrate winter")
                     if p["heading"] == "Migration")["films"]
        self.assertEqual(film["credit"], "Made-up Films")

    def test_reading_lists_are_never_passages(self):
        passages = self.imported().gather("zorblaxes author 2001 reading")
        self.assertNotIn("Additional Reading", [p["heading"] for p in passages])

    def test_a_follow_up_keeps_to_the_subject_before(self):
        passages = self.imported().gather("and what do they eat?",
                                          also="Tell me about the zorblax")
        self.assertEqual(passages[0]["heading"], "Diet")

    def test_planned_searches_and_titles_find_what_the_words_alone_would_not(self):
        encyclopedia = self.imported()
        self.assertEqual(encyclopedia.gather("what is the meaning of life?"), [])
        passages = encyclopedia.gather("what is the meaning of life?",
                                       queries=["moonberries"], titles=["quuxland"])
        self.assertEqual({p["title"] for p in passages} & {"quuxland", "Zorblax"},
                         {"quuxland", "Zorblax"})

    def test_the_audience_decides_which_encyclopedia_comes_first(self):
        encyclopedia = self.imported()
        adult = encyclopedia.gather("zorblax", titles=["Zorblax"])
        student = encyclopedia.gather("zorblax", titles=["Zorblax"], audience="student")
        self.assertEqual(adult[0]["library"], "EB")
        self.assertEqual(student[0]["library"], "EBI")
        self.assertIn("EB", [p["library"] for p in student])     # still there, later

    def test_what_was_found_already_is_not_found_again(self):
        encyclopedia = self.imported()
        first = encyclopedia.gather("zorblax moonberries winter")
        found = {(p["article"], p["section"]) for p in first}
        again = encyclopedia.gather("zorblax moonberries winter", exclude=found)
        self.assertFalse(found & {(p["article"], p["section"]) for p in again})

    def test_the_budget_is_shared_and_cuts_are_marked(self):
        passages = self.imported().gather("zorblax moonberries winter", budget=60)
        self.assertTrue(any(p["text"].endswith(" […]") for p in passages))

    def test_media_lines_up_with_sections(self):
        self.assertEqual(len(section_media(ZORBLAX)), len(sections_of(ZORBLAX)))

    def test_passages_are_numbered_for_citing(self):
        text = research_context([{"title": "T", "library_name": "L", "heading": "H",
                                  "text": "words"}])
        self.assertEqual(text, '[1] "T" (L), section "H":\nwords')

    def test_citations_are_read_back_in_any_form(self):
        self.assertEqual(cited("as [3] says, and [1, 2]; also [4-6] and [3] again"),
                         [3, 1, 2, 4, 5, 6])
        self.assertEqual(cited("no citations, just [brackets]"), [])

    def test_citations_in_other_brackets_become_the_usual_ones(self):
        # gpt-oss writes these whatever it is told, and they led nowhere
        self.assertEqual(plain_citations("“£1,240”【1】, see 【2, 3】 and 【4†L10-L12】【 5 †source】."),
                         "“£1,240”[1], see [2, 3] and [4][5].")
        for kept in ("【注意】", "【1", "[1]【x1】", "【1†\n】", ""):
            self.assertEqual(plain_citations(kept), kept)
        self.assertEqual(plain_citations(None), "")

    def test_only_numbers_of_passages_there_are_count(self):
        # A range was made in full, and each number looked for among those before it:
        # "[1-20000000]" took a second and a gigabyte, on the main loop.
        import tracemalloc
        tracemalloc.start()
        try:
            self.assertEqual(cited("[1-20000000]", 14), list(range(1, 15)))
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 100_000)
        self.assertEqual(cited("[" + "1, " * 100000 + "2]", 14), [1, 2])
        self.assertEqual(cited("[3, 99, 0, 2] and [12-16]", 14), [3, 2, 12, 13, 14])
        # Longer than any number can be turned into, and still not a passage.
        self.assertEqual(cited("[" + "9" * 5000 + "] and [2-" + "9" * 5000 + "]", 4),
                         [2, 3, 4])
        self.assertEqual(cited("[1]", 0), [])


class Quotes(unittest.TestCase):
    PASSAGES = [{"text": "Every winter they cross the glimmer sea, humming as they go."},
                {"text": "Zorblaxes eat moonberries and nothing else."}]

    def check(self, answer):
        return [(c["quote"], c["cited"], c["found"], c["ok"])
                for c in check_quotes(answer, self.PASSAGES)]

    def test_a_quotation_found_where_it_is_cited(self):
        self.assertEqual(self.check('They "cross the glimmer sea" [1].'),
                         [("cross the glimmer sea", [1], 1, True)])

    def test_case_curly_quotes_dashes_and_spacing_do_not_matter(self):
        self.assertTrue(self.check('“Zorblaxes  EAT moonberries” [2]')[0][3])

    def test_an_ellipsis_marks_words_left_out_in_order(self):
        self.assertTrue(self.check('"Every winter … humming as they go" [1]')[0][3])
        self.assertFalse(self.check('"humming as they go … Every winter" [1]')[0][3])

    def test_found_but_under_the_wrong_number_is_not_ok(self):
        self.assertEqual(self.check('"eat moonberries and nothing else" [1]'),
                         [("eat moonberries and nothing else", [1], 2, False)])

    def test_made_up_and_uncited(self):
        self.assertEqual(self.check('It says "they fly to the moon" [2], and '
                                    '"eat moonberries and nothing" with no number.'),
                         [("they fly to the moon", [2], None, False),
                          ("eat moonberries and nothing", [], 2, True)])

    def test_a_word_or_two_in_quotes_is_a_term_not_a_quotation(self):
        self.assertEqual(self.check('the "Eternal City" [1]'), [])

    def test_a_passages_title_or_heading_is_a_name_not_a_quotation(self):
        # The model is shown each passage under its title and heading in quotation
        # marks, and names it so: not found in any passage's text, it was marked ⚠.
        passages = [dict(self.PASSAGES[0], title="Zorblax migration routes",
                         heading="Causes of the crossing"),
                    dict(self.PASSAGES[1], title="Moonberry", heading="Diet")]
        answer = ('The article “Zorblax migration routes” [1], in its section "Causes '
                  'of the crossing", says they "cross the glimmer sea" [1]. See also '
                  '"Zorblax migration" [1].')
        self.assertEqual([c["quote"] for c in check_quotes(answer, passages)],
                         ["cross the glimmer sea"])

    def test_the_users_own_question_quoted_back_is_not_checked(self):
        question = 'Why do zorblaxes "hum all the way across" the sea?'
        answer = ('You ask why they "hum all the way across": the passages say only that '
                  'they cross "humming as they go" [1], not "why do zorblaxes hum".')
        self.assertEqual([c["quote"] for c in check_quotes(answer, self.PASSAGES,
                                                           question=question)],
                         ["humming as they go"])
        self.assertEqual(len(check_quotes(answer, self.PASSAGES)), 3)

    def test_the_question_quoted_back_and_cited_is_checked(self):
        # Said to be the passage's, it is a quotation of it: "Yes - “…” [1]" agreeing
        # with the question's mistake went unchecked, and unmarked.
        question = 'Does it say "the zorblaxes cross the shining sea"?'
        answer = 'Yes - “the zorblaxes cross the shining sea” [1].'
        check, = check_quotes(answer, self.PASSAGES, question=question)
        self.assertFalse(check["ok"])
        self.assertEqual(check_quotes('You ask whether “the zorblaxes cross the shining '
                                      'sea”: no.', self.PASSAGES, question=question), [])

    OWN = ('They "cross the glimmer sea" [1].\n\n## Not from the encyclopedia\n\n'
           'Folklore has it that "a zorblax never hums alone".')

    def test_what_an_answer_adds_of_its_own_is_not_checked(self):
        self.assertEqual([c["quote"] for c in check_quotes(self.OWN, self.PASSAGES,
                                                           strict=False)],
                         ["cross the glimmer sea"])
        for heading in ("**Not from the encyclopedia**",
                        "### *Not from the Encyclopedia:*",
                        "Not from the encyclopedia (from general knowledge)"):
            answer = (f'"cross the glimmer sea" [1]\n{heading}\n'
                      f'"a zorblax never hums alone"')
            self.assertEqual(len(check_quotes(answer, self.PASSAGES, strict=False)), 1,
                             heading)
        # A sentence that only begins with the words is not that heading.
        answer = ('"cross the glimmer sea" [1]\nNot from the encyclopedia, but often '
                  'heard, is that "a zorblax never hums alone".')
        self.assertEqual(len(check_quotes(answer, self.PASSAGES, strict=False)), 2)

    def test_a_quotation_of_its_own_that_cites_a_passage_is_checked(self):
        # A citation says it is the passage's, under that heading too: it went unchecked
        # and unmarked, its [1] a link, and the sources counted only the others.
        from assistant.ui import markdown_html
        answer = ('They "cross the glimmer sea" [1].\n\n## Not from the encyclopedia\n\n'
                  'The passage says "zorblaxes never cross the glimmer sea" [1], and '
                  'folklore that "a zorblax never hums alone".')
        checks = check_quotes(answer, self.PASSAGES, strict=False)
        self.assertEqual([(c["quote"], c["ok"]) for c in checks],
                         [("cross the glimmer sea", True),
                          ("zorblaxes never cross the glimmer sea", False)])
        passages = [{"article": 1, "title": "Zorblax", "library": "EB", "heading": "H",
                     "pictures": [], "films": [], "text": self.PASSAGES[0]["text"]}]
        self.assertIn("1 of 2 found word for word",
                      markdown_html.sources_html(passages, [1], 0, checks))

    def test_a_strict_answer_has_nothing_of_its_own_set_apart(self):
        # Strict asks for no such section; one written anyway was taken at its word,
        # and everything after its heading went unchecked.
        self.assertEqual([(c["quote"], c["ok"]) for c in check_quotes(self.OWN,
                                                                      self.PASSAGES)],
                         [("cross the glimmer sea", True),
                          ("a zorblax never hums alone", False)])

    def test_only_that_section_is_set_apart(self):
        # Wherever the heading was, everything after it went unchecked.
        answer = ('## Not from the encyclopedia\n\n"A zorblax never hums alone".\n\n'
                  '### Folklore\n\n"Nor does it hum at noon," they say.\n\n'
                  '## What the encyclopedia says\n\nThey "cross the shining sea" [1].')
        self.assertEqual([c["quote"] for c in check_quotes(answer, self.PASSAGES,
                                                           strict=False)],
                         ["cross the shining sea"])
        answer = ('**Not from the encyclopedia**\n"A zorblax never hums alone".\n'
                  '**Sources**\n"they fly to the moon" [2]\n'
                  'Not from the encyclopedia\n"Nor does it hum at noon"\n---\n'
                  '"eat moonberries and nothing" [1]')
        self.assertEqual([c["quote"] for c in check_quotes(answer, self.PASSAGES,
                                                           strict=False)],
                         ["they fly to the moon", "eat moonberries and nothing"])

    IRON = [{"text": 'In old age he was known as "the Iron Zorblax" to all.'}]

    def test_quotation_marks_inside_a_quotation_do_not_matter(self):
        for answer in ("He “was known as ‘the Iron Zorblax’” [1].",
                       "He «was known as ‹the Iron Zorblax›» [1].",
                       "He „was known as ‚the Iron Zorblax‘“ [1]."):
            check, = check_quotes(answer, self.IRON)
            self.assertTrue(check["ok"], answer)

    def test_dashes_and_the_spaces_around_them_do_not_matter(self):
        passages = [{"text": "They cross the sea—and the land beyond—in the winters of "
                             "1914–18."}]
        for quote in ("the sea — and the land", "the sea-and the land",
                      "the land beyond − in the winters", "the winters of 1914 - 18"):
            check, = check_quotes(f'"{quote}" [1]', passages)
            self.assertTrue(check["ok"], quote)

    def test_a_spaced_ellipsis_marks_words_left_out_too(self):
        for ellipsis in (". . .", "[. . .]", "[...]", "(…)", "(...)"):
            self.assertTrue(self.check(f'"Every winter {ellipsis} humming as they go" [1]')
                            [0][3], ellipsis)

    def test_each_part_begins_and_ends_where_a_word_of_the_passage_does(self):
        # Looked for as bare text, "legal" was found in "illegal", and an answer saying
        # the opposite of its passage was found word for word.
        passages = [{"text": "Divorce was illegal in Zorbland until 1996, and the campaign "
                             "was unsuccessful in reducing its reach."},
                    {"text": "The town had a population of 125,000 by 1900. Its non-violent "
                             "protests lasted from 1914–18, the emperor's brother said."}]
        for quote in ("legal in Zorbland until 1996", "successful in reducing its reach",
                      "had a population of 12", "had a population of 125",
                      "violent protests lasted", "protests lasted from 1914",
                      "from 1914–18, the emperor", "Zorbland until 199"):
            check, = check_quotes(f'They say "{quote}".', passages)
            self.assertEqual((check["found"], check["ok"]), (None, False), quote)
        for quote in ("illegal in Zorbland until 1996", "was unsuccessful in reducing",
                      "a population of 125,000", "Its non-violent protests",
                      "lasted from 1914–18", "the emperor's brother said"):
            check, = check_quotes(f'They say "{quote}".', passages)
            self.assertTrue(check["ok"], quote)

    def test_an_invisible_character_between_letters_splits_no_word(self):
        # A soft hyphen, a zero-width space or joiner is no letter, so "legal" began a
        # word in "illegal" written with one inside it.
        for mark in ("\N{SOFT HYPHEN}", "\N{ZERO WIDTH SPACE}", "\N{ZERO WIDTH JOINER}"):
            passages = [{"text": f"Divorce was il{mark}legal in Zorbland until 1996."}]
            for quote, ok in (("legal in Zorbland until 1996", False),
                              ("in Zorbland until 1996", True)):
                check, = check_quotes(f"“… {quote}” [1]", passages)
                self.assertEqual(check["ok"], ok, (mark, quote))

    def test_a_numbers_sign_is_part_of_it(self):
        # "40" began where a word does, after "−": a quotation could drop the minus, or
        # put an ellipsis in its place, which left out no word, so split nothing.
        passages = [{"text": "Winters fall to −40 °C in the north of Zorbland. Its tides "
                             "vary by -40 and ±12 units a year, and +3 more since the "
                             "war—1914 to 1918."}]
        for quote in ("40 °C in the north", "fall to … 40 °C in the north",
                      "tides vary by … 40 and", "… 12 units a year",
                      "… 3 more since the war"):
            check, = check_quotes(f"“{quote}” [1]", passages)
            self.assertFalse(check["ok"], quote)
        for quote in ("fall to −40 °C in the north", "−40 °C in the north",
                      "vary by -40 and ±12 units", "and +3 more since the war—1914",
                      "… 1914 to 1918"):
            check, = check_quotes(f"“{quote}” [1]", passages)
            self.assertTrue(check["ok"], quote)

    def test_nor_in_the_middle_of_a_character(self):
        # "½" compares as "1⁄2": "is 1" was in it.
        check, = check_quotes('"the share is 1" [1]', [{"text": "The share is ½ of it."}])
        self.assertFalse(check["ok"])

    SMITH = [{"text": "Smith was not present at the trial. Years later another court found "
                      "him guilty of fraud. Mr. Jones, his partner, was cleared."}]

    def test_an_ellipsis_joins_no_part_of_one_sentence_to_the_next(self):
        # Each part was found anywhere after the one before, so words from two sentences
        # made a third, which the passage does not say.
        for quote in ("Smith was … found him guilty of fraud",
                      "at the trial … another court found him guilty",
                      "found him guilty of fraud. … his partner, was cleared"):
            check, = check_quotes(f'"{quote}" [1]', self.SMITH)
            self.assertFalse(check["ok"], quote)
        # Words left out of one sentence, or whole sentences, are what an ellipsis is
        # for; "Mr." ends no sentence.
        for quote in ("Years later … found him guilty of fraud",
                      "Smith was not present at the trial. … Mr. Jones, his partner, "
                      "was cleared.",
                      "the trial … Mr. Jones, his partner, was cleared",
                      "Jones, his partner … was cleared"):
            check, = check_quotes(f'"{quote}" [1]', self.SMITH)
            self.assertTrue(check["ok"], quote)

    def test_an_ellipsis_leaves_out_no_word_that_says_not(self):
        # Each stretch is there word for word, but what was left out between them made
        # it say the opposite. An omission may change nothing of what is said, as the
        # style guides have it, and a negation left out is the change words can show.
        passage = [{"text": "Smith was not found guilty of fraud. The treaty was never "
                            "ratified by the Senate. The court didn't find Jones guilty."}]
        for quote in ("Smith was … found guilty of fraud",
                      "The treaty was … ratified by the Senate",
                      "The court … find Jones guilty"):
            check, = check_quotes(f'"{quote}" [1]', passage)
            self.assertFalse(check["ok"], quote)
        # Kept in the quotation, or with nothing of the kind left out, it is as before.
        for quote in ("Smith was not found … of fraud",
                      "The treaty was never … by the Senate"):
            check, = check_quotes(f'"{quote}" [1]', passage)
            self.assertTrue(check["ok"], quote)

    def test_an_initial_before_a_capital_ends_a_sentence(self):
        # Taken for an initial, the "I." of "World War I." and the "S." of "U.S." ended
        # no sentence, and an ellipsis joined the next one to it. Where a capital
        # follows they end one, as Unicode's sentence breaks (UAX #29) have it; a
        # title does not ("Mr. Jones"), nor does an initial inside a stretch quoted.
        for text, quote in (
                ("Smith served as a soldier in World War I. Jones was a decorated "
                 "general.", "Smith served … a decorated general"),
                ("Smith lived in the U.S. Jones was elected later.",
                 "Smith lived … was elected later")):
            check, = check_quotes(f'"{quote}" [1]', [{"text": text}])
            self.assertFalse(check["ok"], quote)
        check, = check_quotes('"The novel by J. K. Rowling sold millions" [1]',
                              [{"text": "The novel by J. K. Rowling sold millions."}])
        self.assertTrue(check["ok"])

    def test_a_bracket_round_a_sentence_hides_neither_its_end_nor_its_start(self):
        # The text compared keeps brackets, and the sentence check left them to the
        # sentence either side: a part beginning at "(" began before the next sentence,
        # one ending after ".)" after its own, and no sentence seemed to end between.
        for text, quote in (
                ("Smith was not present. (Jones was found guilty of fraud.)",
                 "Smith was … (Jones was found guilty of fraud"),
                ("Smith was not present. [Jones was found guilty of fraud.]",
                 "Smith was … [Jones was found guilty of fraud"),
                ("Jones was tried. (Smith was not present.) Nobody found Jones guilty.",
                 "(Smith was not present.) … found Jones guilty"),
                ("Jones was tried. [Smith was not present.] Nobody found Jones guilty.",
                 "[Smith was not present.] … found Jones guilty")):
            check, = check_quotes(f"“{quote}” [1]", [{"text": text}])
            self.assertFalse(check["ok"], quote)
        # Whole sentences left out, a bracket ends the one before and begins the next.
        for text, quote in (
                ("Smith was not present. Later he left. (Jones was found guilty of fraud.)",
                 "Smith was not present. … (Jones was found guilty of fraud"),
                ("Jones was tried. (Smith was not present.) He left. Nobody found Jones "
                 "guilty.", "(Smith was not present.) … Nobody found Jones guilty")):
            check, = check_quotes(f"“{quote}” [1]", [{"text": text}])
            self.assertTrue(check["ok"], quote)

    def test_a_word_on_its_own_beside_an_ellipsis_is_not_enough(self):
        # Found almost anywhere: "was … found … guilty of fraud" was word for word.
        for quote in ("was … found … guilty of fraud", "Smith … not present at the trial",
                      "another court found … guilty"):
            check, = check_quotes(f'"{quote}" [1]', self.SMITH)
            self.assertFalse(check["ok"], quote)
        # An ellipsis that leaves nothing out - or is in the passage itself - splits
        # nothing.
        passages = [{"text": 'Zorblaxes hum, and their song goes "low… then lower" at dusk.'}]
        for quote in ("Zorblaxes … hum, and their song", "goes low… then lower at dusk"):
            check, = check_quotes(f'"{quote}" [1]', passages)
            self.assertTrue(check["ok"], quote)

    def test_the_words_beside_an_ellipsis_are_counted_as_written(self):
        # Counted in the text compared, "wasn't" was two words, "wasn" and "t", and so
        # were "well-known", "1914–18" and "U.S.": "proven … guilty of fraud" failed
        # and "wasn't … guilty of fraud" passed.
        passages = [{"text": "It wasn't proven that he was guilty of fraud. The well-known "
                             "U.S. zorblax trials of 1914–18 were a matter of record."}]
        for quote in ("wasn't … guilty of fraud", "proven … guilty of fraud",
                      "well-known … zorblax trials", "U.S. … of 1914–18 were",
                      "1914–18 … a matter of record"):
            check, = check_quotes(f"“{quote}” [1]", passages)
            self.assertFalse(check["ok"], quote)
        for quote in ("It wasn't … guilty of fraud", "The well-known … zorblax trials",
                      "of 1914–18 … a matter of record"):
            check, = check_quotes(f"“{quote}” [1]", passages)
            self.assertTrue(check["ok"], quote)
        # One word between two ellipses is a word, not a quotation found word for word.
        self.assertEqual(check_quotes("“… guilty …” [1]", passages), [])

    def test_a_part_found_where_the_next_cannot_follow_is_looked_for_again(self):
        passages = [{"text": "They cross the sea. Every winter they cross the glimmer sea, "
                             "humming as they go."}]
        check, = check_quotes('"they cross … humming as they go" [1]', passages)
        self.assertTrue(check["ok"])

    def test_a_quotation_in_a_great_many_places_is_given_up_on_quickly(self):
        # Each place of a part was tried against every later place of the next, however
        # far, on the main loop: five parts, each in 3,000 places, none following another
        # as it must, took over ten seconds. Given up on, it is not found - marked, never
        # passed.
        from assistant.reference.encyclopedia import _contains
        text = "zorb flim xgax wib, " * 3000
        started = time.monotonic()
        self.assertFalse(_contains(text, " … ".join(["zorb flim"] * 4) + " … gax wib"))
        self.assertLess(time.monotonic() - started, 2)
        # Short of that, one that is there is found, thousands of places on.
        self.assertTrue(_contains(text + "zorb flim and gax wib.", "zorb flim … gax wib"))
        # A quotation in thousands of parts took the search deeper than Python goes.
        self.assertFalse(_contains("zorb flim gax wib, " * 3000,
                                   " … ".join(["zorb flim"] * 2000)))

    def test_where_a_quotation_comes_closest_is_found_quickly_too(self):
        # In a passage that says one thing over and over, thousands of stretches have as
        # many of a quotation's words, and each had their order compared with it anew:
        # fifty parts took seven seconds, on the main loop. And that comparison takes
        # as long as the quotation's length times the stretch's: an answer repeating a
        # phrase 75 times in quotation marks took thirteen.
        started = time.monotonic()
        check, = check_quotes("“" + " … ".join(["zorb flim"] * 50) + " … quux quam” [1]",
                              [{"text": "zorb flim gax wib, " * 1500}])
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(check["near"]["passage"], 1)
        started = time.monotonic()
        check, = check_quotes("“" + " ".join(["zorb flim gax wib"] * 75) + "” [1]",
                              [{"text": "zorb flim gax wib, " * 400}])
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual((check["ok"], check["near"]), (False, None))

    def test_german_and_french_quotation_marks_are_quotations_too(self):
        for answer in ("Sie „cross the glimmer sea“ [1].",
                       "Sie „cross the glimmer sea” [1].",
                       "Sie »cross the glimmer sea« [1].",
                       "Ils « cross the glimmer sea » [1].",
                       "Ils «cross the glimmer sea» [1].",
                       "Ils «\u202fcross the glimmer sea\u202f» [1]."):
            self.assertEqual(self.check(answer),
                             [("cross the glimmer sea", [1], 1, True)], answer)

    def test_british_swedish_japanese_and_chinese_quotation_marks_too(self):
        # Settings offers these languages, and their quotations went unchecked.
        for answer in ("They ‘cross the glimmer sea’ [1].",
                       "They ‘cross the glimmer sea’.",
                       "De ”cross the glimmer sea” [1].",
                       "De »cross the glimmer sea» [1].",
                       "彼らは「cross the glimmer sea」[1]と書いてある。",
                       "『cross the glimmer sea』[1]"):
            self.assertEqual([c[0] for c in self.check(answer)], ["cross the glimmer sea"],
                             answer)
            self.assertTrue(self.check(answer)[0][3], answer)
        # Made up, in each, and marked.
        for answer in ("‘they fly to the moon’ [1]", "”they fly to the moon” [1]",
                       "「they fly to the moon」[1]"):
            self.assertEqual(self.check(answer), [("they fly to the moon", [1], None,
                                                   False)], answer)

    def test_chinese_japanese_and_thai_are_measured_by_their_characters(self):
        # They leave no spaces between words, so every quotation in them was "a word or
        # two": never checked, never marked, however wrong.
        passages = [{"text": "ゾルブラックスは冬ごとにきらめく海を渡る。佐布拉克斯每年冬天穿越闪光之海。"
                             "ซอร์บแลกซ์ข้ามทะเลระยิบระยับทุกฤดูหนาว"}]
        for answer, quote, ok in (
                ("彼らは「ゾルブラックスは冬ごとにきらめく海を渡る」[1]と書いてある。",
                 "ゾルブラックスは冬ごとにきらめく海を渡る", True),
                ("彼らは「ゾルブラックスは夏ごとにきらめく海を渡る」[1]と書いてある。",
                 "ゾルブラックスは夏ごとにきらめく海を渡る", False),
                ("“佐布拉克斯每年冬天穿越闪光之海”[1]", "佐布拉克斯每年冬天穿越闪光之海", True),
                ("“佐布拉克斯每年夏天穿越闪光之海”[1]", "佐布拉克斯每年夏天穿越闪光之海", False),
                ("“ซอร์บแลกซ์ข้ามทะเลระยิบระยับทุกฤดูหนาว” [1]",
                 "ซอร์บแลกซ์ข้ามทะเลระยิบระยับทุกฤดูหนาว", True),
                ("“ซอร์บแลกซ์ข้ามทะเลระยิบระยับทุกฤดูร้อน” [1]",
                 "ซอร์บแลกซ์ข้ามทะเลระยิบระยับทุกฤดูร้อน", False)):
            checks = check_quotes(answer, passages)
            self.assertEqual([(c["quote"], c["ok"]) for c in checks], [(quote, ok)], answer)
        # A word or two in them is still a term.
        for answer in ("「光の海」[1]", "“闪光之海”[1]", "“ทะเลแสง” [1]"):
            self.assertEqual(check_quotes(answer, passages), [], answer)

    def test_an_apostrophe_does_not_close_a_british_quotation(self):
        passages = [{"text": "The zorblax’s hum is low; the zorblaxes’ songs don’t carry."}]
        for answer, quotes in (
                ("It says ‘the zorblax’s hum is low’ [1].", ["the zorblax’s hum is low"]),
                ("‘the zorblaxes’ songs don’t carry’ [1]",
                 ["the zorblaxes’ songs don’t carry"]),
                ("‘The zorblax’s hum’ and ‘songs don’t carry’ [1]",
                 ["The zorblax’s hum", "songs don’t carry"])):
            self.assertEqual([(c["quote"], c["ok"]) for c in check_quotes(answer, passages)],
                             [(quote, True) for quote in quotes], answer)

    def test_the_mark_that_closes_english_opens_no_swedish_quotation(self):
        self.assertEqual(self.check('They “cross the glimmer sea” [1], and eat ”moonberries'
                                    ' and nothing else” [2].'),
                         [("cross the glimmer sea", [1], 1, True),
                          ("moonberries and nothing else", [2], 2, True)])
        # Nor does a German quotation run across a Swedish one to a later «.
        self.assertEqual([c[0] for c in self.check(
            "»cross the glimmer sea» [1] och «eat moonberries and nothing» [2]")],
            ["cross the glimmer sea", "eat moonberries and nothing"])

    def test_a_quotation_that_quotes_inside_itself_is_read_whole(self):
        # Cut at the inner closing mark, only its first half was checked, and its
        # citation was lost.
        for answer in ('“he was known as "the Iron Zorblax" to all” [1]',
                       '"he was known as “the Iron Zorblax” to all" [1]',
                       "„he was known as »the Iron Zorblax« to all“ [1]",
                       "« he was known as “the Iron Zorblax” to all » [1]"):
            check, = check_quotes(answer, self.IRON)
            self.assertTrue(check["quote"].startswith("he was known as"), answer)
            self.assertTrue(check["quote"].endswith("to all"), answer)
            self.assertEqual((check["cited"], check["ok"]), ([1], True), answer)
            self.assertEqual(check["end"], len(answer))

    def test_only_what_was_checked_is_counted(self):
        from assistant.ui import markdown_html
        passages = [{"article": 1, "title": "Zorblax migration routes", "library": "EB",
                     "heading": "Winter", "pictures": [], "films": [],
                     "text": self.PASSAGES[0]["text"]}]
        answer = ('Asked "where do zorblaxes go", the article "Zorblax migration routes" '
                  '[1] says they "cross the glimmer sea" [1] and "fly to the moon each '
                  'spring" [1].\n\n**Not from the encyclopedia**\n\n"A zorblax never hums '
                  'alone," it is said.')
        checks = check_quotes(answer, passages, question="Where do zorblaxes go?",
                              strict=False)
        self.assertEqual([c["ok"] for c in checks], [True, False])
        self.assertIn("1 of 2 found word for word",
                      markdown_html.sources_html(passages, [1], 0, checks))

    def near(self, answer):
        return [c["near"] for c in check_quotes(answer, self.PASSAGES)]

    def test_a_quotation_not_word_for_word_is_shown_where_it_comes_closest(self):
        self.assertEqual(self.near('"they cross the shining sea, humming as they went" [2]'),
                         [{"passage": 1,
                           "text": "they cross the glimmer sea, humming as they",
                           "span": [13, 56]}])

    def test_one_found_elsewhere_is_shown_there_as_the_passage_writes_it(self):
        self.assertEqual(self.near('“zorblaxes EAT moonberries” [1]'),
                         [{"passage": 2, "text": "Zorblaxes eat moonberries", "span": [0, 25]}])

    CROWNED = [{"text": "In 1804 the zorblax king crowned himself before the moon priest. "
                        "Later tellers wrote that the moon priest crowned the zorblax king "
                        "himself, but he did not."}]

    def test_where_a_quotation_was_found_is_kept(self):
        # Only whether it was, and the reader was shown what nearest() chose: the first
        # stretch with the same words, another sentence.
        check, = check_quotes("“the moon priest crowned the zorblax king himself” [1]",
                              self.CROWNED)
        start, end = check["span"]
        self.assertEqual(self.CROWNED[0]["text"][start:end],
                         "the moon priest crowned the zorblax king himself")
        self.assertTrue(self.CROWNED[0]["text"][:start].endswith("wrote that "))
        # Found under another number, it is shown there, in the words it was found in.
        passages = [{"text": "Zorblaxes hum."}] + self.CROWNED
        check, = check_quotes("“the moon priest crowned the zorblax king himself” [1]",
                              passages)
        self.assertEqual((check["found"], check["near"]["passage"], check["near"]["span"]),
                         (2, 2, [start, end]))
        self.assertIsNone(check_quotes('"they fly to the moon" [1]', self.CROWNED)[0]["span"])

    def test_of_stretches_alike_the_closest_is_the_one_in_the_quotations_order(self):
        text, _share = nearest(self.CROWNED[0]["text"],
                               "the moon priest crowned the zorblax king herself")
        self.assertEqual(text, "the moon priest crowned the zorblax king")
        text, _share = nearest(self.CROWNED[0]["text"],
                               "the zorblax king crowned himself before the priest")
        self.assertEqual(text, "the zorblax king crowned himself before the moon priest")

    def test_the_passages_it_cites_come_first(self):
        passages = [{"text": "The red zorblax hums at dawn."},
                    {"text": "The red zorblax hums at dusk."}]
        near = check_quotes('"the red zorblax hums at noon" [2]', passages)[0]["near"]
        self.assertEqual(near["passage"], 2)

    def test_made_up_or_found_has_nowhere_to_show(self):
        self.assertEqual(self.near('"they fly to the moon" [1], "Zorblaxes eat '
                                   'moonberries" [2]'), [None, None])

    def test_the_closest_words_and_how_close(self):
        passage = "Every winter they cross the glimmer sea, humming as they go."
        self.assertEqual(nearest(passage, "humming as they go"),
                         ("humming as they go", 1.0))
        self.assertEqual(nearest(passage, "every winter … humming"),
                         ("Every winter they cross the glimmer sea, humming", 1.0))
        text, share = nearest(passage, "every winter the zorblaxes cross the sea")
        self.assertEqual(text, "Every winter they cross the glimmer sea")
        self.assertLess(share, 1.0)
        # Only words every stretch of English has in common: nowhere near.
        self.assertEqual(nearest(passage, "the moon was as they were"), (None, 0.0))

    def test_a_models_json_is_found_wherever_it_put_it(self):
        self.assertEqual(read_json('Sure!\n```json\n{"enough": false, "queries": '
                                   '["a"]}\n```'), {"enough": False, "queries": ["a"]})
        self.assertEqual(read_json("no json here"), {})
        self.assertEqual(read_json('{"broken": } then {"ok": 1}'), {"ok": 1})


class Sources(unittest.TestCase):
    def passage(self, ident, title, pictures=(), films=()):
        return {"article": ident, "title": title, "library": "EB", "heading": "H",
                "pictures": list(pictures), "films": list(films)}

    def test_cited_first_the_rest_folded_and_their_pictures_and_films(self):
        from assistant.ui import markdown_html
        passages = [self.passage(1, "One", pictures=[(5, 77, "a <caption>")]),
                    self.passage(2, "Two", pictures=[(6, 78, "not cited")]),
                    self.passage(3, "Three", films=[{"assembly": 9, "title": "F",
                                                     "caption": "a film", "image": None,
                                                     "media": "9.flv"}])]
        html = markdown_html.sources_html(passages, [3, 1], 4)
        cited_part, folded = html.split("Also found (1)")
        self.assertIn('<li value="1"><a href="enc://cite/4/1">One</a>', cited_part)
        self.assertIn('<li value="3"><a href="enc://cite/4/3">Three</a>', cited_part)
        self.assertIn('<li value="2">', folded)
        self.assertIn('<a href="enc://assembly/5" title="a &lt;caption&gt;">'
                      '<img src="enc://image/77" alt="">a &lt;caption&gt;</a>', html)
        self.assertIn('href="enc://film/9"', html)
        self.assertNotIn("enc://image/78", html)       # not cited, no picture
        self.assertIn("2015", html)

    def test_contributors_and_credits_are_named(self):
        from assistant.ui import markdown_html
        from assistant.ui.encyclopedia_windows import sources_markdown
        one = dict(self.passage(1, "One", pictures=[(5, 77, "a zorblax")],
                                films=[{"assembly": 9, "title": "F", "caption": "a film",
                                        "credit": "Made-up Films", "image": None,
                                        "media": "9.flv"}]),
                   contributors=["Ann", "Bo", "Cy", "Di", "Ed"],
                   credits={5: "© Made-up Photos"})
        html = markdown_html.sources_html([one], [1], 0)
        self.assertIn('<span class="by" title="By Ann, Bo, Cy, Di and Ed">'
                      "By Ann, Bo, Cy and 2 others</span>", html)
        self.assertIn('title="a zorblax — © Made-up Photos"', html)
        self.assertIn('<span class="credit">© Made-up Photos</span>', html)
        self.assertIn('<span class="credit">Made-up Films</span>', html)
        text = sources_markdown([one], [1], None)
        self.assertIn("One › H - Encyclopedia · By Ann, Bo, Cy and 2 others", text)
        self.assertIn("a zorblax (© Made-up Photos)", text)
        self.assertIn("▶ a film (Made-up Films)", text)

    def test_answers_saved_before_credits_were_kept_still_show(self):
        from assistant.ui import markdown_html
        from assistant.ui.encyclopedia_windows import sources_markdown
        old = self.passage(1, "One", pictures=[(5, 77, "a zorblax")])
        self.assertNotIn("class=\"by\"", markdown_html.sources_html([old], [1], 0))
        self.assertIn("a zorblax", sources_markdown([old], [1], None))
        # Saved as JSON, the credits come back keyed by string.
        saved = dict(old, credits={"5": "© Made-up Photos"})
        self.assertIn("© Made-up Photos", markdown_html.sources_html([saved], [1], 0))

    def test_the_quotation_check_and_how_little_was_found(self):
        from assistant.ui import markdown_html
        checks = [{"quote": "found it", "cited": [1], "found": 1, "ok": True},
                  {"quote": "made <up>", "cited": [1], "found": None, "ok": False}]
        html = markdown_html.sources_html([self.passage(1, "One")], [1], 2, checks,
                                          limited=True)
        self.assertIn("1 of 2 found word for word", html)
        self.assertIn("⚠ “made &lt;up&gt;” cited as [1]: not found in any passage", html)
        self.assertIn("switch Strict off", html)

    def test_an_answer_with_nothing_to_check_says_so(self):
        # With no "N of M" line, it looked just like an answer whose every quotation
        # was found.
        from assistant.ui import markdown_html
        from assistant.ui.encyclopedia_windows import sources_markdown
        passages = [self.passage(1, "One")]
        said = "Quotations checked against the passages: none - nothing in this answer"
        self.assertIn(said, markdown_html.sources_html(passages, [1], 0, []))
        self.assertIn(said, sources_markdown(passages, [1], None, []))
        # Where no check was made, it says nothing of one.
        self.assertNotIn("Quotations checked", markdown_html.sources_html(passages, [1], 0))
        self.assertNotIn("Quotations checked", sources_markdown(passages, [1], None))

    def test_a_quotation_not_found_links_to_where_it_is_or_comes_closest(self):
        from assistant.ui import markdown_html
        from assistant.ui.encyclopedia_windows import sources_markdown
        checks = [{"quote": "found it", "cited": [1], "found": 1, "ok": True,
                   "near": None},
                  {"quote": "elsewhere", "cited": [1], "found": 2, "ok": False,
                   "near": {"passage": 2, "text": "Elsewhere"}},
                  {"quote": "close to it", "cited": [1], "found": None, "ok": False,
                   "near": {"passage": 1, "text": "close by it"}}]
        passages = [self.passage(1, "One"), self.passage(2, "Two")]
        html = markdown_html.sources_html(passages, [1], 5, checks)
        self.assertIn('cited as [1]: found in [2] instead - '
                      '<a href="enc://quote/5/1">show it</a>.', html)
        self.assertIn('cited as [1]: not word for word in any passage, closest in [1] - '
                      '<a href="enc://quote/5/2">show it</a>.', html)
        text = sources_markdown(passages, [1], 5, checks)
        self.assertIn("closest in [1] - [show it](enc://quote/5/2).", text)
        # Copied or saved, there is nothing to click.
        self.assertIn("closest in [1].", sources_markdown(passages, [1], None, checks))

    def test_an_answer_citing_nothing_shows_every_source(self):
        from assistant.ui import markdown_html
        html = markdown_html.sources_html([self.passage(1, "One")], [], 0)
        self.assertNotIn("Also found", html)
        self.assertNotIn("switch Strict off", html)
        self.assertIn('<li value="1">', html)

    def test_a_passage_before_the_first_heading_is_shown_by_its_first_sentence(self):
        # Shown by its heading, it was looked for as "Introduction", which is only what
        # the passages call the text before an article's first heading.
        from assistant.ui.article_view import page_text, place
        from assistant.ui.encyclopedia_windows import _highlight
        text = "Zorblaxes hum at dusk. Its introduction to the marsh came late."
        highlight = _highlight({"heading": "Introduction", "section": 0, "text": text},
                               None)
        self.assertEqual(highlight.text, "Zorblaxes hum at dusk.")
        searched, _passed = place(page_text("Zorblax", "", f"<p>{text}</p>"), highlight)
        self.assertNotIn("introduction", searched.casefold())
        later = {"heading": "Diet", "section": 2, "text": "They eat glimmer moss."}
        self.assertEqual(_highlight(later, None).text, "Diet")


class ViewerPages(unittest.TestCase):
    def media(self, name):
        return {"12.flv": "/dvd/MEDIA2_DATA/multimedia/12.flv",
                "13.swf": "/dvd/x/13.swf", "9.mp3": "/dvd/9 a.mp3"}.get(name)

    def test_links_become_the_viewers_own(self):
        ebcid = "ebcid:com.example.oec2.identifier."
        link_for = encyclopedia_html.link_for
        self.assertEqual(link_for(f"{ebcid}ArticleIdentifier?articleId=12&library=EB"),
                         "enc://article/12")
        self.assertEqual(link_for(f"{ebcid}AssemblyIdentifier?assemblyId=5"),
                         "enc://assembly/5")
        self.assertEqual(link_for(f"{ebcid}MultimediaAssemblyIdentifier?assemblyId=5"),
                         "enc://film/5")
        self.assertIsNone(link_for(f"{ebcid}AuthorIdentifier?authorId=1"))
        self.assertIsNone(link_for("javascript:void(0)"))
        self.assertEqual(link_for("https://a.test/x"), "https://a.test/x")
        # The DVD's own search pages, which went with the product's website.
        self.assertIsNone(link_for("http://cdsearch.example.com/?q=zorblax"))

    def test_an_article_keeps_its_text_pictures_and_links(self):
        html, films = encyclopedia_html.render(
            encyclopedia_html.body_of(ZORBLAX), self.media)
        self.assertIn('<figure class="assembly"><a href="enc://assembly/5" class="asset">'
                      '<img src="enc://image/77" alt="Photograph:a zorblax"></a>'
                      "<figcaption><span>A zorblax at rest.</span> </figcaption></figure>",
                      html)
        self.assertIn('<a href="enc://article/2">quuxland</a>', html)
        self.assertIn('<a href="enc://film/5" class="asset">Watch the crossing</a>', html)
        self.assertIn("moonberries and nothing else", html)
        self.assertNotIn("&nbsp;", html)
        self.assertNotIn("\xa0", html)
        self.assertNotIn("ebcid", html)
        self.assertNotIn("hook", html)
        self.assertEqual(films, 0)

    def test_an_article_ends_with_its_bylines_and_how_to_cite_it(self):
        html = encyclopedia_html.article_body({"page": ZORBLAX}, self.media)
        self.assertIn('nothing else.</p><p class="contributors">By Ann Writer and Bo Scribe'
                      "</p>", html)
        cite = html[html.index('<section class="cite">'):]
        self.assertIn("To cite this page:", cite)
        self.assertIn("The Made-up Encyclopedia.", cite)
        self.assertNotIn("__CITATION", html)
        self.assertNotIn("back to top", html)

    def test_scripts_and_furniture_go(self):
        html, _films = encyclopedia_html.render(
            '<p>kept<script>alert(1)</script></p><form><input value="x">gone</form>'
            '<a href="annotate:viewNotes">notes</a><img src="img/icon.png">', self.media)
        self.assertEqual(html, "<p>kept</p>notes")

    def test_an_empty_preview_says_what_it_previews(self):
        """The DVD's previews of films, sounds and animations are empty pictures, which
        WebKit drew as its broken-picture icon."""
        ebcid = "ebcid:com.example.oec2.identifier."

        def preview(identifier, assembly, picture, alt):
            return (f'<div class="assembly"><a class="asset" href="{ebcid}{identifier}?'
                    f'assemblyId={assembly}&type=A"><img class="thumb" src="{ebcid}Thumb'
                    f'BinaryIdentifier?binaryId={picture}" alt="{alt}" /></a></div>')

        html, _films = encyclopedia_html.render(
            preview("MultimediaAssemblyIdentifier", 6, 13, "Map/Interactive:Where they hum.")
            + preview("MultimediaAssemblyIdentifier", 7, 14, "Audio:A hum.")
            + preview("MultimediaAssemblyIdentifier", 8, 15, "Video:The crossing.")
            + preview("MultimediaAssemblyIdentifier", 9, 16, "INTERACTIVE:Hum along.")
            + preview("MultimediaAssemblyIdentifier", 10, 17, "Zorblaxes humming.")
            + preview("MultimediaAssemblyIdentifier", 11, 77, "Video:Filmed at rest.")
            + preview("AssemblyIdentifier", 5, 18, "A zorblax.")
            + preview("AssemblyIdentifier", 5, 19, "Photo&lt;b&gt;:A zorblax."),
            self.media, lambda picture: picture == 77)
        self.assertIn('<a href="enc://film/6" class="asset"><span class="preview">'
                      "▶ Interactive map</span></a>", html)
        self.assertIn('<span class="preview">♪ Audio</span>', html)
        self.assertIn('<span class="preview">▶ Video</span>', html)
        self.assertIn('<span class="preview">▶ Interactive</span>', html)
        # A film's preview naming nothing still plays; a picture's still says so - the
        # film's link is over by then.
        self.assertIn('<a href="enc://film/10" class="asset"><span class="preview">▶ Play'
                      "</span></a>", html)
        self.assertIn('<a href="enc://assembly/5" class="asset"><span class="preview">'
                      "Picture</span></a>", html)
        self.assertIn('<span class="preview">Photo&lt;b&gt;</span>', html)
        # A picture with something in it is drawn as before.
        self.assertIn('<img src="enc://image/77" alt="Video:Filmed at rest.">', html)
        self.assertEqual(html.count("<img"), 1)

    def test_films_play_in_place_and_animations_open_their_own_window(self):
        html, films = encyclopedia_html.render(
            '<embed src="file://MEDIA/12.flv"><embed src="file://MEDIA/9.mp3">'
            '<embed src="file://MEDIA/13.swf"><embed src="file://MEDIA/404.flv">',
            self.media)
        self.assertIn('<video controls preload="metadata" '
                      'src="file:///dvd/MEDIA2_DATA/multimedia/12.flv"></video>', html)
        self.assertIn('src="file:///dvd/9%20a.mp3"', html)
        self.assertIn('href="enc://flash/13.swf"', html)
        self.assertIn("not in the DVD folder", html)
        self.assertEqual(films, 3)

    def test_the_page_allows_no_scripts_of_its_own(self):
        document = encyclopedia_html.document("T<", "Lib", "<p>x</p>", dark=False)
        self.assertIn("default-src 'none'", document)
        self.assertNotIn("script-src", encyclopedia_html.CSP)
        self.assertIn("<h1>T&lt;</h1>", document)


class Previews(DvdCase):
    def test_an_empty_picture_is_known_from_the_index_alone(self):
        encyclopedia = self.imported()
        shutil.rmtree(os.path.join(self.dvd, "IMAGE_DATA"))     # not read: it may be on a share
        self.assertTrue(encyclopedia.has_picture(77))
        self.assertFalse(encyclopedia.has_picture(13))
        self.assertFalse(encyclopedia.has_picture(404))

    def test_the_article_pane_shows_what_an_empty_preview_previews(self):
        from assistant.ui import article_view
        shutil.rmtree(self.dvd)
        os.makedirs(self.dvd)
        make_dvd(self.dvd, {"EB": {1: HUMMING}, "EBI": {101: STUDENT}, "EBK": {201: KIDS}})
        pane = article_view.ArticlePane(encyclopedia=self.imported())
        self.addCleanup(pane.destroy)
        body = pane._page("article", 1)["body"]
        self.assertIn('<a href="enc://film/6" class="asset"><span class="preview">'
                      "▶ Interactive</span></a>", body)
        self.assertNotIn("enc://image/13", body)


class Scheme(DvdCase):
    def test_pictures_animations_and_ruffle_are_served(self):
        encyclopedia = self.imported()
        self.assertEqual(encscheme.resolve("enc://image/77", encyclopedia),
                         (GIF, "image/gif"))
        swf, mime = encscheme.resolve("enc://flash/swf/13.swf", encyclopedia)
        self.assertEqual((swf, mime), (b"FWS made-up", "application/x-shockwave-flash"))
        page, mime = encscheme.resolve("enc://flash/13.swf", encyclopedia)
        self.assertEqual(mime, "text/html")
        if ruffle.location():
            self.assertIn(b'player.load({ url: "enc://flash/swf/13.swf", '
                          b'base: "enc://flash/swf/" })', page)
        else:
            self.assertIn(b"tools/install-ruffle.sh", page)

    def test_an_animation_larger_than_any_is_not_read_whole(self):
        encyclopedia = self.imported()
        with mock.patch.object(encscheme, "MAX_SWF", 4):
            self.assertIsNone(encscheme.resolve("enc://flash/swf/13.swf", encyclopedia))

    def test_a_request_is_answered_off_the_main_loop(self):
        """The DVD's copy may be on a share: each picture was read on the main loop,
        and the first on a share that had gone froze the app for good."""
        release = threading.Event()
        self.addCleanup(release.set)

        class Request:
            def __init__(self, uri):
                self.uri, self.answers = uri, []

            def get_uri(self):
                return self.uri

            def finish(self, stream, length, mime):
                self.answers.append(("finish", length, mime))

            def finish_error(self, error):
                self.answers.append(("error", error.message))

        class Slow:
            def image(self, ident):
                release.wait(20)
                return GIF, "image/gif"

        with mock.patch.object(encscheme, "_encyclopedia", Slow()):
            request = Request("enc://image/77")
            started = time.monotonic()
            encscheme._on_request(request)
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertEqual(request.answers, [])
            release.set()
            self.assertTrue(support.pump(lambda: request.answers, 10))
        self.assertEqual(request.answers, [("finish", len(GIF), "image/gif")])
        # One that does not answer in its time is "not found", and nothing after.
        release.clear()
        with mock.patch.object(encscheme, "_encyclopedia", Slow()), \
                mock.patch.object(encscheme, "REQUEST_SECONDS", 0.3):
            request = Request("enc://image/77")
            encscheme._on_request(request)
            self.assertTrue(support.pump(lambda: request.answers, 10))
            release.set()
            support.pump(lambda: False, 0.5)
        self.assertEqual(len(request.answers), 1)
        self.assertEqual(request.answers[0][0], "error")

    def test_nothing_outside_the_dvd_and_ruffle_is_reachable(self):
        encyclopedia = self.imported()
        for uri in ("enc://image/../77", "enc://image/x", "enc://flash/swf/../../etc.swf",
                    "enc://flash/ruffle/../../../etc/passwd", "enc://flash/ruffle/x.html",
                    "enc://flash/a/b.swf", "enc://article/1", "http://image/77"):
            self.assertIsNone(encscheme.resolve(uri, encyclopedia), uri)

    def test_ruffle_serves_only_its_own_kinds_of_file(self):
        self.assertIsNone(ruffle.file("../ruffle.js"))
        self.assertIsNone(ruffle.file("LICENSE_MIT"))

    def test_ruffle_is_served_as_its_release_lays_it_out(self):
        """0.8.0 is one script, which fetches the WebAssembly beside it (named by its
        build, with a dash in one) from the folder its own address is in."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        shipped = {"ruffle.js": b"/* player */", "ruffle_web_bg.QDRSAAAZ.wasm": b"\0asm",
                   "ruffle_web-wasm_mvp_bg.UMWKJ7EM.wasm": b"\0asm mvp",
                   "LICENSE_MIT": b"MIT", "VERSION": b"0.8.0\n"}
        for name, data in shipped.items():
            with open(os.path.join(folder, name), "wb") as f:
                f.write(data)
        encyclopedia = self.imported()
        with mock.patch.object(ruffle, "BUNDLED_DIR", folder):
            self.assertEqual(ruffle.version(), "0.8.0")
            for name, mime in (("ruffle.js", "text/javascript"),
                               ("ruffle_web_bg.QDRSAAAZ.wasm", "application/wasm"),
                               ("ruffle_web-wasm_mvp_bg.UMWKJ7EM.wasm", "application/wasm")):
                self.assertEqual(encscheme.resolve(f"enc://flash/ruffle/{name}", encyclopedia),
                                 (shipped[name], mime))
            for name in ("LICENSE_MIT", "VERSION"):
                self.assertIsNone(encscheme.resolve(f"enc://flash/ruffle/{name}", encyclopedia))
            page = encscheme.flash_page("13.swf")
        self.assertIn('<script src="enc://flash/ruffle/ruffle.js">', page)


class StubClient:
    """Plans, checks and answers the way a model would, as scripted."""

    def __init__(self, answer="They hum.", plan=None, check=None):
        self.answer, self.calls = answer, []
        self.plan = plan if plan is not None else {"queries": [], "titles": []}
        self.check = check if check is not None else {"enough": True}

    def complete(self, model, messages, image_base64=None, cancel=None, web_search=None,
                 system=None, max_tokens=None, **kwargs):
        import json
        kind = "plan" if system == prompts.ENCYCLOPEDIA_PLAN else "check"
        self.calls.append({"kind": kind, "content": messages[-1]["content"]})
        return "Here you are:\n" + json.dumps(self.plan if kind == "plan" else self.check)

    def stream(self, model, messages, image_base64=None, cancel=None, on_delta=None,
               web_search=None, system=None, **_kwargs):
        self.calls.append({"kind": "answer", "messages": list(messages), "system": system})
        return self.answer


class EncyclopediaWindowCase(DvdCase):
    def setUp(self):
        super().setUp()
        self.encyclopedia = self.imported()
        self.client = StubClient()
        self.config = Config(os.path.join(self.dir, "c.json"))
        self.config.api_key = "test"
        self.config.encyclopedia_dir = self.dvd
        self.opened = []
        self.app = types.SimpleNamespace(
            config=self.config, client=self.client, encyclopedia=self.encyclopedia,
            notify=lambda *a, **k: None,
            search_encyclopedia=lambda target=None, highlight=None:
                self.opened.append((target, highlight)))

    def _shown(self):
        """What the reader was asked to open, and the text it was to highlight there."""
        return [(target, getattr(highlight, "text", highlight))
                for target, highlight in self.opened]

    def _run_until(self, predicate, timeout=20):
        """Run the main loop until `predicate()`, or `timeout` seconds. Both timers are
        removed however the loop ended: one left behind quits a later test's loop."""
        state = {"expired": False, "done": False}

        def expire():
            state["expired"] = True
            Gtk.main_quit()
            return False

        def poll():
            if predicate():
                state["done"] = True
                Gtk.main_quit()
                return False
            return True

        source = GLib.timeout_add_seconds(timeout, expire)
        poller = GLib.timeout_add(50, poll)
        Gtk.main()
        if not state["expired"]:
            GLib.source_remove(source)
        if not state["done"]:
            GLib.source_remove(poller)
        return not state["expired"] and (state["done"] or bool(predicate()))

    def _answered(self, window, turns):
        return self._run_until(lambda: window._cancel is None
                               and len(window.conversation) >= turns)


class SearchWindow(EncyclopediaWindowCase):
    def _window(self, **kwargs):
        from assistant.ui.encyclopedia_windows import SearchEncyclopediaWindow
        return SearchEncyclopediaWindow(self.app, self.encyclopedia, **kwargs)

    def _searched(self, window, query):
        window.search_entry.set_text(query)
        window.search_entry.emit("activate")
        self.assertTrue(self._run_until(lambda: not window._looking
                                        and window.pane.current is not None))

    def test_the_clipboard_waits_in_the_search_box_until_enter(self):
        window = self._window(query="Zorblax")
        try:
            self.assertEqual(window.search_entry.get_text(), "Zorblax")
            self.assertEqual(window.search_entry.get_selection_bounds(), (0, 7))
            self._run_until(lambda: False, timeout=1)
            self.assertIsNone(window.pane.current)
            self.assertFalse(window.tag_button.get_sensitive())
        finally:
            window.destroy()

    def test_asked_for_again_the_new_word_waits_in_the_box_too(self):
        # With the window open, Search Encyclopedia only brought it forward: the word
        # copied since was left out.
        window = self._window(query="Zorblax")
        try:
            window.offer("quuxland")
            self.assertEqual(window.search_entry.get_text(), "quuxland")
            self.assertEqual(window.search_entry.get_selection_bounds(), (0, 8))
            window.offer(None)                      # nothing on the clipboard
            self.assertEqual(window.search_entry.get_text(), "quuxland")
        finally:
            window.destroy()

    def test_enter_during_a_search_searches_for_the_new_words_next(self):
        # It was ignored, and nothing said.
        window = self._window()
        release, search, searched = threading.Event(), self.encyclopedia.search, []

        def slow(query, limit=10):
            searched.append(query)
            if len(searched) == 1:
                release.wait(10)
            return search(query, limit=limit)

        try:
            with mock.patch.object(self.encyclopedia, "search", slow):
                window._search("Zorblax")
                window._search("glimmer")
                window._search("quuxland")
                self.assertEqual(window.status.get_text(),
                                 "Still searching for “Zorblax” - “quuxland” next")
                release.set()
                self.assertTrue(self._run_until(lambda: not window._looking
                                                and window.pane.current is not None))
            self.assertEqual(searched, ["Zorblax", "quuxland"])
            self.assertEqual(window.pane.current, ("article", 2))
        finally:
            release.set()
            window.destroy()

    def test_the_best_match_is_read_and_the_rest_wait_under_results(self):
        window = self._window()
        try:
            self._searched(window, "Zorblax")
            self.assertEqual(window.pane.current, ("article", 1))
            self.assertEqual(window.header.get_title(), "Zorblax")
            self.assertEqual(window.results_button.get_label(), "Results (4)")
            student = window.results.get_children()[1]
            window._on_result(window.results, student)
            self.assertEqual(window.pane.current, ("article", 101))
            self.assertTrue(window.back_button.get_sensitive())
            window._go(-1)
            self.assertEqual(window.pane.current, ("article", 1))
        finally:
            window.destroy()

    def test_a_misspelt_search_reads_what_was_meant_and_says_so(self):
        window = self._window()
        try:
            self._searched(window, "quuxlnad")
            self.assertEqual(window.pane.current, ("article", 2))
            self.assertIn("Nothing matches “quuxlnad”: showing “quuxland”",
                          window.status.get_text())
            self.assertEqual(window.search_entry.get_text(), "quuxlnad")
            self._searched(window, "Migration")         # "1 articles found - the others…"
            self.assertEqual(window.status.get_text(), "1 article found")
        finally:
            window.destroy()

    def test_other_spellings_head_the_results_and_each_is_searched_for(self):
        root = tempfile.mkdtemp(dir=self.dir)
        make_dvd(root, {"EB": {7: page("Guard", "<p>One who keeps watch.</p>"),
                               8: page("Gourd", "<p>A hard-shelled fruit.</p>")},
                        "EBI": {}, "EBK": {}})
        self.encyclopedia.import_from(root)
        window = self._window()
        try:
            window.search_entry.set_text("gaurd")
            window.search_entry.emit("activate")
            self.assertTrue(self._run_until(lambda: not window._looking))
            self.assertIsNone(window.pane.current)
            self.assertIn("did you mean one of the spellings under Results",
                          window.status.get_text())
            rows = window.results.get_children()
            self.assertCountEqual([row.spelling for row in rows], ["Guard", "Gourd"])
            self.assertTrue(window.results_button.get_sensitive())
            window._on_result(window.results, rows[0])
            self.assertTrue(self._run_until(lambda: not window._looking
                                            and window.pane.current is not None))
            self.assertEqual(window.search_entry.get_text(), rows[0].spelling)
            self.assertEqual(window.header.get_title(), rows[0].spelling)
        finally:
            window.destroy()

    def test_nothing_is_sent_until_tagged_and_then_only_what_is_tagged(self):
        window = self._window()
        try:
            self._searched(window, "Zorblax")
            window.message_box_text("What do they eat?")
            window._send()
            self.assertIn("Tag an article first", window.status.get_text())
            self.assertEqual(window.conversation, [])
            self.assertEqual(self.client.calls, [])

            window.tag_button.set_active(True)      # tagging sends nothing either
            self.assertEqual(window._tags, [1])
            self.assertEqual(self.client.calls, [])
            self.assertTrue(window.chips.get_visible())
            self.assertFalse(window.untagged_hint.get_visible())

            window.open(("article", 2))             # read something else, untagged
            self.assertFalse(window.tag_button.get_active())
            window._send()
            self.assertTrue(self._answered(window, 2))
            call, = self.client.calls
            self.assertEqual(call["messages"], [{"role": "user",
                                                 "content": "What do they eat?"}])
            self.assertIn("Zorblaxes eat moonberries", call["system"])
            self.assertNotIn('Article "quuxland"', call["system"])

            window.untag(1)
            self.assertEqual(window._tags, [])
            self.assertTrue(window.untagged_hint.get_visible())
        finally:
            window.destroy()

    def test_several_tagged_articles_go_together(self):
        window = self._window(target=("article", 1))
        try:
            window.tag_button.set_active(True)
            window.open(("article", 201))
            window.tag_button.set_active(True)
            system = window._request_system()
            self.assertIn('Article "Zorblax"', system)
            self.assertIn('Article "moonberry"', system)
            window.open(("article", 1))
            self.assertTrue(window.tag_button.get_active())  # it knows what is tagged
        finally:
            window.destroy()

    def test_clear_keeps_what_is_tagged(self):
        window = self._window(target=("article", 1))
        try:
            window.tag_button.set_active(True)
            window.message_box_text("What do they eat?")
            window._send()
            self.assertTrue(self._answered(window, 2))
            window._clear()
            self.assertEqual(window.conversation, [])
            self.assertEqual(window._tags, [1])
        finally:
            window.destroy()

    def test_hiding_the_answers_keeps_the_question_box(self):
        window = self._window(target=("article", 1))
        try:
            window.answers_toggle.set_active(True)
            self.assertFalse(window.view.get_visible())
            self.assertTrue(window.entry.get_visible())
            window.answers_toggle.set_active(False)
            self.assertTrue(window.view.get_visible())
        finally:
            window.destroy()

    def _pump(self, ms=700):
        GLib.timeout_add(ms, Gtk.main_quit)
        Gtk.main()

    def test_the_bar_above_the_question_box_works_inside_the_reader(self):
        window = self._window(target=("article", 1))
        try:
            self._pump()
            shown = window.prompt_box.get_allocated_height()
            window.splitter.set_position(window.splitter.get_position() - 40)
            self._pump()
            self.assertEqual(window.prompt_box.get_allocated_height(), shown + 40)
            self.assertEqual(self.app.config.chat_prompt_height, shown + 40)
        finally:
            window.destroy()

    def test_hiding_the_answers_does_not_change_the_height_remembered(self):
        # With the answers hidden the question box has the whole pane, and is taller for
        # it: that is not the reader having dragged the bar.
        self.app.config.chat_prompt_height = 130
        window = self._window(target=("article", 1))
        try:
            self._pump()
            window.answers_toggle.set_active(True)
            self._pump()
            self.assertEqual(self.app.config.chat_prompt_height, 130)
            window.answers_toggle.set_active(False)
            self._pump()
            self.assertEqual(self.app.config.chat_prompt_height, 130)
            self.assertGreaterEqual(window.view.get_allocated_height(), 60)
        finally:
            window.destroy()


class AskWindow(EncyclopediaWindowCase):
    def _window(self, **kwargs):
        from assistant.ui.encyclopedia_windows import AskEncyclopediaWindow
        return AskEncyclopediaWindow(self.app, self.encyclopedia, **kwargs)

    def test_a_copied_question_waits_selected_and_the_web_is_not_asked(self):
        window = self._window(question="Where do they go?")
        try:
            buf = window.entry.get_buffer()
            start, end = buf.get_selection_bounds()
            self.assertEqual(buf.get_text(start, end, False), "Where do they go?")
            self.assertFalse(window.search_toggle.get_visible())
            self.assertTrue(window.strict_switch.get_active())
            self.assertEqual(window.audience.get_active_id(), "adult")
        finally:
            window.destroy()

    def test_strict_says_what_it_does_and_no_more(self):
        # It said the answer was "the encyclopedia's alone": Strict is an instruction to
        # the model, and only quotations are checked.
        window = self._window()
        try:
            tip = window.strict_switch.get_parent().get_tooltip_text()
            self.assertNotIn("alone", tip)
            self.assertIn("the model is told to answer from the passages", tip)
            self.assertIn("checks the answer's quotations against the passages, not what "
                          "it says in its own words", tip)
        finally:
            window.destroy()

    def test_planned_searched_checked_answered_and_its_quotes_checked(self):
        self.client.answer = ('They "cross the glimmer sea" [1], and "they fly to the '
                              'moon each spring" [1].')
        self.client.plan = {"queries": ["glimmer sea crossing"], "titles": ["Zorblax"]}
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            window._send()
            self.assertTrue(self._answered(window, 3))
            self.assertEqual([c["kind"] for c in self.client.calls],
                             ["plan", "check", "answer"])
            self.assertIn("Question: Where do zorblaxes migrate?",
                          self.client.calls[0]["content"])
            self.assertIn("Zorblax › Migration", self.client.calls[1]["content"])
            system = self.client.calls[2]["system"]
            self.assertIn("Strict: these passages are your only source", system)
            self.assertIn("Write for an adult general reader", system)
            # What an ellipsis may leave out, as the check reads it.
            self.assertIn("leaving out only words within one sentence, or whole "
                          "sentences, and quoting at least two words either side", system)
            self.assertIn('[1] "Zorblax" (Encyclopedia), section "Migration"',
                          system)

            question, answer, sources = window.conversation
            self.assertEqual(answer["content"], self.client.answer)   # history as said
            self.assertIn("[\\[1\\]](enc://cite/1/1)", answer["display"])
            self.assertIn("each spring\" [1] ⚠", answer["export"])
            self.assertEqual([c["ok"] for c in answer["checks"]], [True, False])
            self.assertIn("1 of 2 found word for word", sources["html"])
            self.assertIn('href="enc://film/5"', sources["html"])
            self.assertIn("⚠", window.status.get_text())
            self.assertIn("each spring\" [1] ⚠", window._markdown())
            self.assertNotIn("enc://cite", window._markdown())
        finally:
            window.destroy()

    def test_an_answer_that_quotes_nothing_is_not_passed_off_as_checked(self):
        self.client.answer = "They cross the sea every winter [1]."
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            window._send()
            self.assertTrue(self._answered(window, 3))
            _question, answer, sources = window.conversation
            self.assertEqual(answer["checks"], [])
            self.assertIn("none - nothing in this answer was checked", sources["html"])
            self.assertIn("none - nothing in this answer was checked", window._markdown())
        finally:
            window.destroy()

    def test_a_citation_opens_the_reader_at_what_was_quoted(self):
        self.client.answer = 'They "cross the glimmer sea" [1].'
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            window._send()
            self.assertTrue(self._answered(window, 3))
            window._follow_encyclopedia("enc://cite/1/1")
            window._follow_encyclopedia("enc://cite/1/99")         # no such passage
            window._follow_encyclopedia("enc://cite/0/1")          # not an answer
            window._follow_encyclopedia("enc://film/5")
            self.assertEqual(self._shown(), [(("article", 1), "cross the glimmer sea"),
                                             (("film", 5), None)])
        finally:
            window.destroy()

    def test_a_citation_highlights_the_passages_own_words(self):
        # The page was searched for the answer's wording, ellipsis and all, which it
        # does not have: nothing was found, and nothing highlighted.
        self.client.answer = 'It says: "Every winter [...] cross the glimmer sea" [1].'
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            window._send()
            self.assertTrue(self._answered(window, 3))
            self.assertTrue(window.conversation[1]["checks"][0]["ok"])
            window._follow_encyclopedia("enc://cite/1/1")
            self.assertEqual(self._shown(), [(("article", 1),
                                              "Every winter they cross the glimmer sea")])
        finally:
            window.destroy()

    def test_a_citation_highlights_the_sentence_quoted_not_one_with_its_words(self):
        # Shown what nearest() made of a quotation found word for word - the first
        # stretch with its words, ties going to the earliest - the reader highlighted
        # the sentence before it, which says the opposite.
        passages = [{"article": 7, "title": "Zorblax kings", "library": "EB",
                     "heading": "Crowning", "section": 2, "pictures": [], "films": [],
                     "text": "In 1804 the zorblax king crowned himself before the moon "
                             "priest. Later tellers wrote that the moon priest crowned "
                             "the zorblax king himself, but he did not."}]
        answer = "Tellers wrote that “the moon priest crowned the zorblax king himself” [1]."
        window = self._window()
        try:
            window.conversation = [
                {"role": "user", "content": "Who crowned the zorblax king?"},
                {"role": "assistant", "content": answer, "passages": passages,
                 "checks": check_quotes(answer, passages)}]
            window._follow_encyclopedia("enc://cite/1/1")
            (target, highlight), = self.opened
            self.assertEqual(target, ("article", 7))
            self.assertEqual(highlight.text, "the moon priest crowned the zorblax king "
                                             "himself")
            self.assertTrue(highlight.before.endswith("Later tellers wrote that "))
            self.assertTrue(highlight.after.startswith(", but he did not."))
        finally:
            window.destroy()

    def test_a_passage_nothing_was_quoted_from_opens_at_its_heading(self):
        # Its heading - found where it heads the passage's text, not where the same word
        # is in the text before it.
        self.client.answer = "They hum [1]."
        window = self._window(question="What do zorblaxes eat?")
        try:
            window._send()
            self.assertTrue(self._answered(window, 3))
            passages = window.conversation[1]["passages"]
            window._follow_encyclopedia("enc://cite/1/1")
            (_target, highlight), = self.opened
            self.assertEqual(highlight.text, passages[0]["heading"])
            self.assertEqual(highlight.after, "\n" + passages[0]["text"][:80])
        finally:
            window.destroy()

    def test_a_quotation_not_word_for_word_links_to_where_it_comes_closest(self):
        self.client.answer = ('They "cross the shimmering glimmer sea every winter" [1], '
                              'and "they fly to the moon each spring" [1].')
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            window._send()
            self.assertTrue(self._answered(window, 3))
            answer, sources = window.conversation[1:]
            self.assertIn('winter" [\\[1\\]](enc://cite/1/1) [⚠](enc://quote/1/0), and',
                          answer["display"])
            self.assertIn('spring" [\\[1\\]](enc://cite/1/1) ⚠.', answer["display"])
            self.assertIn('winter" [1] ⚠, and', answer["export"])
            self.assertIn('<a href="enc://quote/1/0">show it</a>', sources["html"])
            self.assertNotIn("enc://quote/1/1", sources["html"])     # nowhere near
            window._follow_encyclopedia("enc://quote/1/0")
            window._follow_encyclopedia("enc://quote/1/1")
            window._follow_encyclopedia("enc://quote/1/9")          # no such quotation
            window._follow_encyclopedia("enc://cite/1/1")
            near = ("article", 1), "Every winter they cross the glimmer sea"
            self.assertEqual(self._shown(), [near, near])
        finally:
            window.destroy()

    def test_not_enough_searches_again_and_little_more_is_flagged_in_strict(self):
        self.client.check = {"enough": False, "queries": ["glimmerless void"]}
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            window._send()
            self.assertTrue(self._answered(window, 3))
            self.assertIn("switch Strict off", window.conversation[2]["html"])
        finally:
            window.destroy()

    def test_labelled_and_for_a_young_reader(self):
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            window.strict_switch.set_active(False)
            window.audience.set_active_id("young")
            window._send()
            self.assertTrue(self._answered(window, 3))
            system = self.client.calls[-1]["system"]
            self.assertIn('headed "Not from the encyclopedia"', system)
            self.assertNotIn("Strict:", system)
            self.assertIn("child of about eight to eleven", system)
        finally:
            window.destroy()

    def test_what_is_not_from_the_encyclopedia_is_not_checked_or_counted(self):
        self.client.answer = ('They "cross the glimmer sea" [1].\n\n'
                              '## Not from the encyclopedia\n\n'
                              'It is said that "a zorblax never hums alone".')
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            window.strict_switch.set_active(False)
            window._send()
            self.assertTrue(self._answered(window, 3))
            _question, answer, sources = window.conversation
            self.assertEqual([c["ok"] for c in answer["checks"]], [True])
            self.assertNotIn("⚠", answer["export"])
            self.assertIn("1 of 1 found word for word", sources["html"])
        finally:
            window.destroy()

    def test_unless_the_answer_was_to_be_strict(self):
        self.client.answer = ('They "cross the glimmer sea" [1].\n\n'
                              '## Not from the encyclopedia\n\n'
                              'It is said that "a zorblax never hums alone".')
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            self.assertTrue(window.strict_switch.get_active())
            window._send()
            self.assertTrue(self._answered(window, 3))
            _question, answer, sources = window.conversation
            self.assertEqual([c["ok"] for c in answer["checks"]], [True, False])
            self.assertIn('hums alone" ⚠', answer["export"])
            self.assertIn("1 of 2 found word for word", sources["html"])
        finally:
            window.destroy()

    def test_nothing_found_says_so_strictly_or_labelled(self):
        for strict, said in ((True, prompts.ASK_ENCYCLOPEDIA_NOTHING),
                             (False, prompts.ASK_ENCYCLOPEDIA_NOTHING_LABELLED)):
            self.client.calls.clear()
            window = self._window(question="glimmerless void?")
            try:
                window.strict_switch.set_active(strict)
                window._send()
                self.assertTrue(self._answered(window, 2))
                self.assertIn(said, self.client.calls[-1]["system"])
            finally:
                window.destroy()

    def test_a_follow_up_carries_the_passages_and_question_before(self):
        self.client.answer = 'They "cross the glimmer sea" [1].'
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            window._send()
            self.assertTrue(self._answered(window, 3))
            window.message_box_text("and what do they eat?")
            window._send()
            self.assertTrue(self._answered(window, 6))
            plan = [c for c in self.client.calls if c["kind"] == "plan"][1]
            self.assertIn("Earlier question: Where do zorblaxes migrate?", plan["content"])
            system = self.client.calls[-1]["system"]
            self.assertIn('section "Diet"', system)
            self.assertIn('section "Migration"', system)
            self.assertEqual(len(self.client.calls[-1]["messages"]), 3)
        finally:
            window.destroy()

    def test_in_the_plain_text_view_too(self):
        # Where WebKit cannot load - the AppImage on CachyOS - the answer, its citations
        # and its sources must still read, and their links still work.
        from unittest import mock
        from assistant.ui import chat
        self.client.answer = ('They "cross the glimmer sea" [1], and "they fly to the '
                              'moon each spring" [1].')
        with mock.patch.object(chat, "WebKit2", None):
            window = self._window(question="Where do zorblaxes migrate?")
        try:
            self.assertIsNone(window.webview)
            window._send()
            self.assertTrue(self._answered(window, 3))
            shown = window.bubbles.transcript_text()
            self.assertIn('They "cross the glimmer sea" [1], and', shown)
            self.assertNotIn("enc://", shown)
            self.assertNotIn("\\[", shown)
            self.assertIn("⚠ “they fly to the moon each spring” cited as [1]: not found "
                          "in any passage.", shown)
            self.assertIn("Pictures and films: ▶ Zorblaxes crossing the glimmer sea.",
                          shown)
            self.assertTrue(window._on_text_link("enc://cite/1/1"))
            self.assertTrue(window._on_text_link("enc://film/5"))
            self.assertFalse(window._on_text_link("https://a.test"))
            self.assertEqual(self._shown(), [(("article", 1), "cross the glimmer sea"),
                                             (("film", 5), None)])
            saved = window._markdown()
            self.assertNotIn("enc://", saved)
            self.assertIn("Quotations checked against the passages: 1 of 2", saved)
        finally:
            window.destroy()

    def test_a_plan_that_fails_still_searches_with_the_question(self):
        class Failing(StubClient):
            def complete(self, *args, **kwargs):
                from assistant.llm import LLMError
                raise LLMError("HTTP 503: busy")

        self.client = Failing(answer="Fine.")
        self.app.client = self.client
        window = self._window(question="Where do zorblaxes migrate?")
        try:
            window._send()
            self.assertTrue(self._answered(window, 2))
            self.assertIn('section "Migration"', self.client.calls[-1]["system"])
        finally:
            window.destroy()


class Pane(DvdCase):
    def test_back_and_forward_through_articles_pictures_and_films(self):
        from assistant.ui.article_view import ArticlePane, find_text, target_of
        self.assertEqual(target_of("enc://film/5"), ("film", 5))
        self.assertEqual(target_of("enc://flash/13.swf"), ("flash", "13.swf"))
        self.assertIsNone(target_of("enc://article/x"))
        self.assertEqual(find_text("Every winter … humming as they go."),
                         "humming as they go")
        shown = []
        pane = ArticlePane(self.imported(), on_change=lambda *a: shown.append(a[2]))
        window = Gtk.Window()
        window.add(pane)
        try:
            pane.open(("article", 1))
            pane.open(("assembly", 5))
            self.assertEqual(shown, ["Zorblax", "Zorblax: at rest"])
            pane.go(-1)
            self.assertEqual(pane.current, ("article", 1))
            self.assertTrue(pane.can_go(1))
            pane.open(("film", 5))
            self.assertFalse(pane.can_go(1))
            self.assertEqual(shown[-1], "Zorblax: the crossing")
            pane.open(("article", 999))
            self.assertEqual(shown[-1], "Not found")
        finally:
            window.destroy()

    def test_an_article_is_made_off_the_main_loop(self):
        """Each film's file was looked for in the DVD's copy on the main loop, for good
        once the share it was on had gone: what takes longer than a moment is shown when
        it comes, the newest asked for alone."""
        from assistant.ui.article_view import ArticlePane
        release = threading.Event()
        self.addCleanup(release.set)
        encyclopedia = self.imported()
        article = encyclopedia.article

        def slow(ident):
            release.wait(20)
            return article(ident)

        shown = []
        pane = ArticlePane(encyclopedia, on_change=lambda *a: shown.append(a[2]))
        window = Gtk.Window()
        window.add(pane)
        try:
            with mock.patch.object(encyclopedia, "article", side_effect=slow):
                started = time.monotonic()
                pane.open(("article", 1))
                self.assertLess(time.monotonic() - started, pane.PAGE_WAIT + 1)
                self.assertEqual(shown, [])
                self.assertEqual(pane.current, ("article", 1))
                release.set()
                self.assertTrue(support.pump(lambda: shown, 10))
            self.assertEqual(shown, ["Zorblax"])
        finally:
            window.destroy()

    PAGE = ("Zorblax kings\nEncyclopedia\nEarly life\nThe king crowned himself, they "
            "said.\nCrowning\nLater, the king crowned himself again, before the priest.")

    def test_of_the_places_the_words_are_on_the_page_the_one_meant(self):
        from assistant.ui.article_view import Highlight, find_text, place
        self.assertEqual(place(self.PAGE, Highlight("the king crowned himself", "Later, ",
                                                    " again")),
                         ("the king crowned himself", 1))
        self.assertEqual(place(self.PAGE, Highlight("the king crowned himself", "",
                                                    ", they said")),
                         ("the king crowned himself", 0))
        # Text alone, or text that is on the page once, is found where it first is.
        self.assertEqual(place(self.PAGE, "the king crowned himself"),
                         ("the king crowned himself", 0))
        self.assertEqual(place(self.PAGE, Highlight("before the priest", "again, ")),
                         ("before the priest", 0))
        # A heading, by the text it heads - "Crowning" is in the article's text too.
        page = self.PAGE.replace("Early life", "Before the crowning")
        self.assertEqual(place(page, Highlight("crowning", after="\nLater, the king")),
                         ("crowning", 1))
        # Cut to a paragraph, what find takes, the words around the cut still count.
        self.assertEqual(find_text("they said.\nCrowning\nLater, the king crowned"),
                         "Later, the king crowned")
        self.assertEqual(place(self.PAGE, Highlight("said.\nCrowning\nLater, the king "
                                                    "crowned himself", after=" again")),
                         ("Later, the king crowned himself", 0))

    def test_the_page_is_searched_and_the_places_before_passed_over(self):
        from assistant.ui.article_view import ArticlePane, Highlight, WebKit2
        if WebKit2 is None:
            self.skipTest("needs WebKit")
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        make_dvd(root, {"EB": {7: page("Zorblax kings", (
            "<h2>Early life</h2><p>The king crowned himself, they said.</p>"
            "<h2>Crowning</h2><p>Later, the king crowned himself again.</p>"))},
            "EBI": {}, "EBK": {}})
        encyclopedia = Encyclopedia(types.SimpleNamespace(encyclopedia_dir=root),
                                    data_dir=os.path.join(root, "data"))
        encyclopedia.import_from(root)
        text = dict(encyclopedia.sections(encyclopedia.article(7)))["Crowning"]
        pane = ArticlePane(encyclopedia)
        window = Gtk.Window()
        window.add(pane)
        try:
            pane.open(("article", 7), Highlight.at(text, (7, 31)))
            self.assertEqual(pane._highlight, ("the king crowned himself", 1))
            calls = []
            finder = types.SimpleNamespace(
                search=lambda text, *_a: calls.append(("search", text)),
                search_next=lambda: calls.append(("next",)))
            view = types.SimpleNamespace(get_find_controller=lambda: finder)
            pane._on_load_changed(view, WebKit2.LoadEvent.FINISHED)
            self.assertEqual(calls, [("search", "the king crowned himself"), ("next",)])
            self.assertIsNone(pane._highlight)
            pane.open(("article", 7), "the king crowned himself")
            self.assertEqual(pane._highlight, ("the king crowned himself", 0))
        finally:
            window.destroy()


class TurnedOff(unittest.TestCase):
    """Off by default: no tray items, no hotkeys, and an action that arrives anyway says
    where to turn it on rather than opening anything."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.config = Config(os.path.join(self.dir, "c.json"))

    def _app(self):
        from assistant.app import Assistant
        app = Assistant.__new__(Assistant)        # the parts under test, not a tray app
        app.config = self.config
        app.hotkeys = types.SimpleNamespace(mode="off")
        app.notices, app.opened = [], []
        app.notify = lambda message, urgency="low": app.notices.append(message)
        app.ask_encyclopedia = lambda: app.opened.append("ask")
        return app

    def test_off_unless_turned_on(self):
        from assistant.hotkeys import enabled_actions
        self.assertFalse(self.config.encyclopedia_enabled)
        names = [name for name, _, _ in enabled_actions(self.config)]
        self.assertNotIn("search_encyclopedia", names)
        self.assertNotIn("ask_encyclopedia", names)
        self.config.encyclopedia_enabled = True
        names = [name for name, _, _ in enabled_actions(self.config)]
        self.assertEqual(names[-2:], ["search_encyclopedia", "ask_encyclopedia"])

    def test_an_action_while_off_only_says_so(self):
        app = self._app()
        app.dispatch("ask_encyclopedia")
        self.assertEqual(app.opened, [])
        self.assertIn("Settings > Reference", app.notices[-1])
        self.config.encyclopedia_enabled = True
        app.dispatch("ask_encyclopedia")
        self.assertEqual(app.opened, ["ask"])

    def test_the_tray_shows_its_items_only_while_on(self):
        app = self._app()
        menu = app._build_menu()
        try:
            labels = [item.get_label() for item in menu.get_children()
                      if item.get_visible() and isinstance(item, Gtk.MenuItem)]
            self.assertIn("Look up word", labels)
            self.assertNotIn("Search Encyclopedia", labels)
            self.config.encyclopedia_enabled = True
            app._sync_optional_items()
            labels = [item.get_label() for item in menu.get_children()
                      if item.get_visible()]
            self.assertIn("Search Encyclopedia", labels)
            self.assertIn("Ask Encyclopedia", labels)
        finally:
            menu.destroy()

    def test_settings_greys_out_the_section_until_it_is_ticked(self):
        from assistant.ui.dialogs import SettingsDialog
        dialog = SettingsDialog(None, self.config, types.SimpleNamespace(config=self.config))
        try:
            self.assertFalse(dialog.encyclopedia_section.get_sensitive())
            self.assertFalse(dialog.values()["encyclopedia_enabled"])
            dialog.encyclopedia_enabled.set_active(True)
            self.assertTrue(dialog.encyclopedia_section.get_sensitive())
            self.assertTrue(dialog.values()["encyclopedia_enabled"])
        finally:
            dialog.destroy()

    def test_settings_says_what_strict_does_and_no_more(self):
        # Its tooltip said that with Strict, the answer "says so rather than filling in":
        # the model is told to, and can fail to.
        from assistant.ui.dialogs import SettingsDialog
        dialog = SettingsDialog(None, self.config, types.SimpleNamespace(config=self.config))
        try:
            tip = dialog.encyclopedia_strict.get_tooltip_text()
            self.assertIn("the model is told to say so", tip)
            self.assertNotIn("the answer says so", tip)
        finally:
            dialog.destroy()


if __name__ == "__main__":
    unittest.main()
