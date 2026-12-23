"""Markdown -> themed HTML for the WebKit conversation view.

Markdown is not something to convert with regexes: `\\*(.+?)\\*` run after the bold
substitution chews through its results, and fenced code blocks, tables, links and
ordered lists are beyond it.

python3-markdown and python3-pygments are already installed on the target machines, so
there is no reason to hand-roll it.
"""

import base64
import html
import re
from collections import Counter
from html.parser import HTMLParser

import markdown
from pygments.formatters import HtmlFormatter
from pygments.token import STANDARD_TYPES

from .. import linkwarning
from ..reference.encyclopedia import byline

EXTENSIONS = ["fenced_code", "tables", "codehilite", "sane_lists", "nl2br"]
EXTENSION_CONFIG = {
    "codehilite": {"guess_lang": False, "noclasses": False, "pygments_style": "default"},
}


# A bare URL in running text. Markdown links only what is written as [text](url) or
# <url>, and models mostly write the URL on its own - in a Sources list, for one.
URL = r"https?://[^\s<>\"'`\[\]]+"
BARE_URL = re.compile(r"\b" + URL, re.I)
# What ends a sentence rather than the URL in it: "see https://a.test/x." links /x.
TRAILING = ".,;:!?*~"


def url_end(url):
    """`url` less the punctuation after it, keeping a ) that closes a ( inside it -
    https://en.wikipedia.org/wiki/Foo_(bar) is one URL, (https://a.test) is not."""
    while url:
        if url[-1] in TRAILING:
            url = url[:-1]
        elif url[-1] == ")" and url.count(")") > url.count("("):
            url = url[:-1]
        else:
            break
    return url


def linkify(text):
    """Plain text -> escaped HTML, with its bare http(s) URLs made into links - and one
    that is not secure marked as such (linkwarning)."""
    out, position = [], 0
    for match in BARE_URL.finditer(text):
        url = url_end(match.group(0))
        if "://" not in url or url.endswith("://"):
            continue
        out.append(html.escape(text[position:match.start()], quote=False))
        tip = (f' title="{html.escape(linkwarning.TIP)}"'
               if linkwarning.insecure(url) else "")
        out.append(f'<a href="{html.escape(url, quote=True)}"{tip}>'
                   f'{html.escape(url, quote=False)}</a>{linkwarning.after(url)}')
        position = match.start() + len(url)
    out.append(html.escape(text[position:], quote=False))
    return "".join(out)


def _pygments_css(dark):
    style = "monokai" if dark else "default"
    return HtmlFormatter(style=style).get_style_defs(".codehilite")


# The only classes a model's HTML keeps: Pygments' token classes and codehilite's own,
# which the stylesheet colours code by. Any other would be one of the transcript's -
# "turn user", "role", "privacy ok" - and let an answer draw a question nobody asked,
# or a green "TEE · verified" badge under a reply whose check failed.
CODE_CLASSES = frozenset(c for c in STANDARD_TYPES.values() if c) | {
    "codehilite", "hll", "linenos", "lineno", "filename"}


class _Sanitiser(HTMLParser):
    """Allowlist filter for the HTML that Markdown produces.

    Model output is not trustworthy input. OCR in particular transcribes whatever
    happens to be on screen, so a crafted page could put `<script>` or a tracking
    `<img src=http://...>` into a response, and this HTML is loaded into a live WebKit
    view.

    Escaping the Markdown source before rendering would also work, but it double-escapes
    inside code spans: `&lt;` gets re-escaped by Markdown to `&amp;lt;` and the reader
    sees "&lt;" instead of "<". Filtering the output instead keeps code blocks correct,
    which matters a lot here - OCR results are frequently code.

    Disallowed tags are dropped, but their text content is kept and escaped, so nothing
    silently vanishes from a response.

    A link that is not secure is followed by the app's mark saying so, and its title is
    the warning's (see linkwarning): judged by the address the browser would open, which
    is the first href kept - an element's attributes are each kept once, as a browser
    reads only the first of two - and closed where a browser closes it, before the next
    link begins, so that the mark sits beside the link it is for.
    """

    ALLOWED = {
        "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6",
        "strong", "em", "b", "i", "u", "del", "s", "sup", "sub", "small",
        "code", "pre", "kbd", "samp", "var",
        "ul", "ol", "li", "dl", "dt", "dd", "blockquote",
        "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption",
        "a", "span", "div", "img",
    }
    VOID = {"br", "hr", "img"}
    ALLOWED_ATTRS = {
        "class": None,                       # CODE_CLASSES only: see _attrs
        "title": None,
        "alt": None,
        "colspan": None,
        "rowspan": None,
        "href": ("http:", "https:", "mailto:"),
        "src": ("data:image/",),             # inline images only; never remote fetches
    }

    # Content of these is not text a user wants to read; drop it outright rather
    # than spilling script bodies into the transcript as stray words.
    DROP_CONTENT = {"script", "style", "template", "iframe", "object", "embed"}

    # Text inside these keeps its URLs as written: a link is not nested in a link, and
    # a URL in code is code.
    NO_LINKS = {"a", "code", "pre", "kbd", "samp"}

    def __init__(self, links=None):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._open = []
        # How many of each element are open, and of NO_LINKS's, kept beside the stack:
        # asked of the stack itself, every end tag and every run of text went through
        # it, which for an answer nested thousands deep was seconds per redraw - and a
        # streaming answer is redrawn on the main loop several times a second.
        self._counts = Counter()
        self._no_links = 0
        self._suppress = 0
        self._links_open = []           # each <a> open: whether it is insecure
        # The link schemes allowed in href: the web, unless the caller adds its own -
        # a dictionary's cross-references are lookup: links the chat window follows.
        self._links = tuple(links) if links else self.ALLOWED_ATTRS["href"]

    def _attrs(self, attrs, tag=None):
        kept = {}
        for name, value in attrs:
            name = name.lower()
            if name not in self.ALLOWED_ATTRS or value is None or name in kept:
                continue
            if name == "class":
                value = " ".join(c for c in value.split() if c in CODE_CLASSES)
                if not value:
                    continue
            prefixes = self._links if name == "href" else self.ALLOWED_ATTRS[name]
            if prefixes is not None:
                lowered = value.strip().lower()
                if not any(lowered.startswith(prefix) for prefix in prefixes):
                    continue
            kept[name] = value
        if tag == "a":
            bad = linkwarning.insecure(kept.get("href"))
            self._links_open.append(bad)
            if bad:
                kept = dict(linkwarning.tip_attrs(kept.items()))
        return "".join(f' {name}="{html.escape(value, quote=True)}"'
                       for name, value in kept.items())

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.DROP_CONTENT:
            self._suppress += 1
            return
        if tag not in self.ALLOWED:
            return
        if tag in self.VOID:
            self.parts.append(f"<{tag}{self._attrs(attrs)}>")
            return
        if tag == "a" and self._counts["a"]:
            # A link is never inside a link: a browser ends the one open here.
            while self._close_last() != "a":
                pass
        self._open.append(tag)
        self._counts[tag] += 1
        self._no_links += tag in self.NO_LINKS
        self.parts.append(f"<{tag}{self._attrs(attrs, tag)}>")

    def _close_last(self):
        """Close the innermost open element; its tag."""
        tag = self._open.pop()
        self._counts[tag] -= 1
        self._no_links -= tag in self.NO_LINKS
        self.parts.append(f"</{tag}>")
        if tag == "a" and self._links_open.pop():
            self.parts.append(linkwarning.marker())
        return tag

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.DROP_CONTENT:
            self._suppress = max(0, self._suppress - 1)
            return
        if tag not in self.ALLOWED or tag in self.VOID:
            return
        if self._counts[tag]:
            # Close anything left dangling so malformed output cannot break the layout.
            while self._close_last() != tag:
                pass

    def handle_startendtag(self, tag, attrs):
        # <br/> is a <br>. Any other element written self-closing - <a href=…/>, <div/>,
        # <b/> - is empty, as it would be in XHTML, and is closed here: HTML ignores the
        # slash, and as a bare start tag it stayed open to the end of the answer, and
        # past it - the rest of the conversation one link, or nested in the answer.
        tag = tag.lower()
        if tag not in self.ALLOWED:
            return
        if tag == "a" and self._counts["a"]:
            while self._close_last() != "a":
                pass
        self.parts.append(f"<{tag}{self._attrs(attrs, tag)}>")
        if tag not in self.VOID:
            self.parts.append(f"</{tag}>")
        if tag == "a" and self._links_open.pop():
            self.parts.append(linkwarning.marker())

    def handle_data(self, data):
        if self._suppress:
            return
        if self._no_links:
            self.parts.append(html.escape(data, quote=False))
        else:
            self.parts.append(linkify(data))

    def result(self):
        while self._open:
            self._close_last()
        return "".join(self.parts)


_DROPPED_TAG = re.compile(
    r"<(?=/?(?:%s)\b)" % "|".join(sorted(_Sanitiser.DROP_CONTENT)), re.I)


def sanitise(raw_html, links=None):
    """`raw_html` through the allowlist. `links` replaces the href schemes allowed."""
    parser = _Sanitiser(links)
    parser.feed(raw_html)
    parser.close()
    if parser._suppress:
        # A dropped element that never closed: the model was talking about the tag, not
        # writing one - "add a <script> tag to your page" - and suppressing to a closing
        # tag that never comes threw away the rest of the answer. Show those tags as the
        # text they were meant as; escaped, they are as inert as anything else here.
        parser = _Sanitiser(links)
        parser.feed(_DROPPED_TAG.sub("&lt;", raw_html))
        parser.close()
    return parser.result()


# A list item ("- x", "* x", "+ x", "1. x"), a thematic break ("- - -", "***"), and a
# code fence with the language it names, as nest_lists reads them.
_ITEM = re.compile(r"([-*+]|\d{1,9}\.)( +|$)")
_BREAK = re.compile(r"([-*_])( *\1){2,} *$")
_FENCE = re.compile(r"(`{3,}|~{3,})\s*([\w+#.-]*)")
_TAB = 4            # Python-Markdown's: what a nested block is indented by


def nest_lists(text):
    """Re-indent what is inside list items the way Python-Markdown reads it.

    Python-Markdown nests a block in a list item only when it is indented by four
    spaces. Models write the CommonMark way: a nested item two spaces in under "- ",
    three under "1. ". So a nested item showed as the text "- nested point" under a
    numbered one, was flattened into the parent list under a bullet, and a paragraph
    continuing a numbered item ended the list, the next number left as plain text.
    Fenced code in an item - a command under "1. Install it:" - came out as one line
    of inline code, the language's name first: Python-Markdown reads fences only
    outside lists.

    Here a line belongs to the deepest open item that it is indented under: to its
    text's column, or two spaces past its marker, whichever is less (two, as models
    nest under numbers too). It is moved to four spaces a level, keeping any indent of
    its own beyond that, so code indented inside an item stays code. Fenced code in an
    item becomes code indented inside it, its language kept (codehilite's ":::name"
    line); fenced code anywhere is never read for list markers. Outside lists nothing
    changes, and a line that is not indented after a blank line ends them."""
    out = []
    open_items = []       # (marker column, text column) of each open item, outermost first
    fence = None          # while in fenced code: (characters, opener's indent, new indent,
                          # whether it became indented code)
    after_blank = False
    loose = False         # the open item has a block of its own after a blank line
    after_code = False    # fenced code in an item has just ended

    def under(indent):
        """How many open items `indent` is inside."""
        depth = 0
        for marker, content in open_items:
            if indent >= min(content, marker + 2):
                depth += 1
            else:
                break
        return depth

    def blank_line_first():
        if out and out[-1].strip():
            out.append("")

    for line in (text or "").split("\n"):
        body = line.lstrip(" \t")
        indent = len(line[:len(line) - len(body)].expandtabs(_TAB))
        if fence is not None:
            chars, opener, target, as_code = fence
            if body.startswith(chars) and not body.strip(chars[0]).strip():
                fence = None
                if as_code:
                    after_code = True           # the closing fence goes: nothing to show
                    continue
            if body:
                out.append(" " * (target + max(0, indent - opener)) + body)
            else:
                out.append("")
            continue
        if not body:
            out.append(line)
            after_blank = True
            continue
        item = None if _BREAK.match(body) else _ITEM.match(body)
        if item:
            depth = under(indent)
            del open_items[depth:]
            gap = len(item.group(2))
            content = indent + len(item.group(1)) + (gap if 0 < gap <= 4 else 1)
            open_items.append((indent, content))
            if loose or after_code:
                # After a paragraph or code of an item's own, Python-Markdown takes an
                # item that follows at once for more of that paragraph.
                blank_line_first()
            out.append(" " * (_TAB * depth) + body)
            loose = after_code = False
        elif open_items and under(indent):
            depth = under(indent)
            del open_items[depth:]
            new = _TAB * depth + max(0, indent - open_items[-1][1])
            opened = _FENCE.match(body)
            if opened:
                blank_line_first()
                code = _TAB * depth + _TAB
                fence = (opened.group(1), indent, code, True)
                if opened.group(2):
                    out.append(" " * code + ":::" + opened.group(2))
                continue
            loose = loose or after_blank or after_code
            if after_code:
                blank_line_first()
                after_code = False
            out.append(" " * new + body)
        else:
            if after_blank or after_code:
                open_items.clear()          # a paragraph after the list: it has ended
                blank_line_first()
                loose = after_code = False
            out.append(line)                # a lazy continuation, or outside any list
            opened = _FENCE.match(body)
            if opened:
                fence = (opened.group(1), indent, indent, False)
        after_blank = False
    return "\n".join(out)


def render_markdown(text, links=None):
    """Markdown -> HTML, filtered through an allowlist. See _Sanitiser. `links` adds
    link schemes to the web's: an Ask Encyclopedia answer's citations, made links by the
    app (enc://cite/). A model could write one too; all it can do is open one of the
    passages the answer was given, which the window checks it was."""
    try:
        rendered = markdown.markdown(nest_lists(text), extensions=EXTENSIONS,
                                     extension_configs=EXTENSION_CONFIG)
    except Exception:
        # Never show raw markup on a renderer failure - show readable plain text.
        return f"<pre>{html.escape(text or '')}</pre>"
    if links:
        return sanitise(rendered, ("http:", "https:", "mailto:") + tuple(links))
    return sanitise(rendered)


def page_css(dark):
    if dark:
        bg, fg, muted = "#1e1f22", "#e6e6e6", "#a0a4ab"
        user_bg, bot_bg, border = "#2b3a52", "#26282d", "#3a3d44"
        code_bg, link = "#16171a", "#7cb7ff"
        ok, warn, bad = "#5cc98a", "#e0b04a", "#ff7b72"
    else:
        bg, fg, muted = "#ffffff", "#1b1c1e", "#6a6f76"
        user_bg, bot_bg, border = "#e8f0fe", "#f5f6f8", "#e0e2e6"
        code_bg, link = "#f0f1f4", "#1a5fd0"
        ok, warn, bad = "#1d7f47", "#94650a", "#c4271f"

    # A dictionary's own colours are for a white page; the dark theme lifts each one
    # to a shade that reads (see reference.markup.dark_variant), and darkens each of
    # its backgrounds to match the bubble (dark_background): a pale note box kept the
    # theme's light text on it, all but unreadable. And its pictures get a white page
    # behind them: one drawn in black on a transparent ground - a diagram, an icon -
    # was black on the dark bubble.
    dictionary_dark = (".dict [data-dk] { color: var(--dk) !important; }\n"
                       ".dict [data-dkbg] { background-color: var(--dkbg) !important; }\n"
                       ".dict img { background-color: #ffffff; border-radius: 2px; }\n"
                       if dark else "")

    return f"""
:root {{ color-scheme: {'dark' if dark else 'light'}; }}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; padding: 20px 22px 28px;
  background: {bg}; color: {fg};
  font-family: system-ui, "Cantarell", "Segoe UI", sans-serif;
  font-size: 14.5px; line-height: 1.62;
  overflow-wrap: anywhere;
}}
.turn {{ margin: 0 0 18px; }}
.role {{
  font-size: 11px; font-weight: 700; letter-spacing: .07em;
  text-transform: uppercase; color: {muted}; margin-bottom: 6px;
}}
/* The page's own chrome - a turn's label with its badges and Copy, a code block's Copy
   (a <pre>'s only button: an answer can write none), the screenshot's buttons, the
   streaming cursor - is not part of what was said: a selection dragged across it, then
   Ctrl+C, copied "ASSISTANT deepseek-v3 Copy" and "Copy" between the answers. */
.role, .role *, pre > button, .shot-actions, .cursor {{
  -webkit-user-select: none; user-select: none;
}}
.role .copy-answer {{
  float: right; font: 11px system-ui; letter-spacing: 0; text-transform: none;
  padding: 1px 8px; border-radius: 6px; border: 1px solid rgba(128,128,128,.4);
  background: rgba(128,128,128,.14); color: inherit; cursor: pointer; opacity: .55;
}}
.role .copy-answer:hover {{ opacity: 1; }}
.badge {{
  display: inline-block; margin-left: 8px; padding: 1px 7px; border-radius: 9px;
  background: {user_bg}; color: {fg}; font-size: 10px; letter-spacing: .04em;
  text-transform: none;
}}
.privacy {{
  display: inline-block; margin-left: 8px; padding: 1px 8px; border-radius: 9px;
  font-size: 10px; letter-spacing: .03em; text-transform: none; font-weight: 650;
  border: 1px solid currentColor;
}}
.privacy.ok {{ color: {ok}; }}
.privacy.warn {{ color: {warn}; }}
.privacy.bad {{ color: {bad}; }}
.privacy.pending {{ color: {muted}; }}
.turn.superseded {{ opacity: .55; }}
.turn.private .bubble {{ border-left: 3px solid {ok}; }}
.turn.private.bad .bubble {{ border-left-color: {bad}; }}
.bubble {{
  background: {bot_bg}; border: 1px solid {border};
  border-radius: 12px; padding: 12px 15px;
}}
.turn.user .bubble {{ background: {user_bg}; }}
.bubble > *:first-child {{ margin-top: 0; }}
.bubble > *:last-child {{ margin-bottom: 0; }}
h1,h2,h3,h4 {{ line-height: 1.3; margin: 1.1em 0 .5em; font-weight: 650; }}
h1 {{ font-size: 1.45em; }} h2 {{ font-size: 1.28em; }} h3 {{ font-size: 1.12em; }}
p {{ margin: .6em 0; }}
ul, ol {{ margin: .6em 0; padding-left: 1.5em; }}
li {{ margin: .25em 0; }}
a {{ color: {link}; }}
blockquote {{
  margin: .7em 0; padding: .1em 1em; border-left: 3px solid {border}; color: {muted};
}}
code {{
  background: {code_bg}; border-radius: 5px; padding: .12em .4em;
  font-family: "JetBrains Mono", "Fira Code", ui-monospace, monospace; font-size: .89em;
}}
pre {{
  background: {code_bg}; border: 1px solid {border}; border-radius: 9px;
  padding: 12px 14px; overflow-x: auto; margin: .8em 0;
}}
pre code {{ background: none; padding: 0; font-size: .87em; line-height: 1.5; }}
table {{ border-collapse: collapse; margin: .8em 0; width: 100%; font-size: .94em; }}
th, td {{ border: 1px solid {border}; padding: 7px 10px; text-align: left; }}
th {{ background: {code_bg}; font-weight: 650; }}
hr {{ border: 0; border-top: 1px solid {border}; margin: 1.2em 0; }}
img {{ max-width: 100%; }}
.cursor {{
  display: inline-block; width: 7px; height: 1.05em; vertical-align: text-bottom;
  background: {muted}; animation: blink 1.05s steps(2, start) infinite; margin-left: 2px;
}}
@keyframes blink {{ to {{ visibility: hidden; }} }}
.empty {{ color: {muted}; font-style: italic; }}
.shot {{ margin: 0 0 18px; }}
.shot img {{
  display: block; max-width: 100%; max-height: 220px; cursor: zoom-in;
  border: 1px solid {border}; border-radius: 9px;
}}
.shot-actions {{ margin-top: 7px; }}
.attachments {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 6px 0 2px; }}
.attached {{ margin: 0; font-size: .82em; color: {muted}; }}
.attached img {{
  display: block; max-width: 160px; max-height: 120px;
  border: 1px solid {border}; border-radius: 6px; margin-bottom: 3px;
}}
.attached figcaption {{ max-width: 160px; overflow-wrap: anywhere; }}
.attached.file {{
  padding: 4px 9px; border: 1px solid {border}; border-radius: 6px; align-self: flex-start;
}}
.shot-actions button {{
  font: 12px system-ui, sans-serif; padding: 3px 11px; margin-right: 6px;
  border-radius: 6px; border: 1px solid {border}; background: {bot_bg}; color: {fg};
  cursor: pointer;
}}
.shot-actions button:hover {{ background: {user_bg}; }}
.turn.lookup .bubble {{ padding: 6px 15px 10px; }}
.dict {{ margin: 0; padding: 8px 0; line-height: 1.45; }}
.dict + .dict {{ border-top: 1px solid {border}; }}
.dict > summary {{
  cursor: pointer; font-size: 11px; font-weight: 700; letter-spacing: .05em;
  text-transform: uppercase; color: {muted}; margin-bottom: 4px;
}}
.dict > summary .dict-hide {{
  margin-left: 8px; padding: 0 5px; border-radius: 5px; color: {muted};
  text-decoration: none; font-weight: 400; letter-spacing: 0; opacity: .6;
  -webkit-user-select: none; user-select: none;
}}
.dict > summary .dict-hide:hover, .dict > summary .dict-hide:focus {{
  opacity: 1; color: {fg}; background: rgba(128,128,128,.18);
}}
.dict .entry + .entry {{ border-top: 1px dashed {border}; margin-top: 8px; padding-top: 8px; }}
.dict .hw {{ font-weight: 700; font-size: 1.08em; }}
.dict .m0, .dict .m1 {{ margin-left: 0; }}
.dict .m2 {{ margin-left: 1.2em; }} .dict .m3 {{ margin-left: 2.4em; }}
.dict .m4 {{ margin-left: 3.6em; }} .dict .m5, .dict .m6, .dict .m7, .dict .m8,
.dict .m9 {{ margin-left: 4.8em; }}
.dict .sub {{ display: block; margin-top: .5em; }}
.dsl-p {{ color: {ok}; font-style: italic; }}
.dsl-ex, .dsl-com {{ color: {muted}; }}
.dsl-t {{ font-family: "Doulos SIL", "Charis SIL", serif; }}
.lookup-note {{ color: {muted}; font-style: italic; }}
{dictionary_dark}.edition {{
  font-size: 10px; letter-spacing: .05em; text-transform: uppercase; color: {muted};
  margin-left: 6px; white-space: nowrap;
}}
.sources {{ margin: .3em 0; padding-left: 1.8em; }}
.sources li {{ margin: .2em 0; }}
.sources .by {{ color: {muted}; font-size: .88em; margin-left: 6px; }}
.gallery .credit {{ display: block; font-size: .9em; font-style: italic; opacity: .85; }}
.sources-more > summary {{ cursor: pointer; color: {muted}; font-size: .92em; }}
.gallery {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 10px; }}
.gallery a {{
  width: 150px; text-decoration: none; color: {muted}; font-size: .82em; line-height: 1.35;
}}
.gallery img, .gallery .play {{
  display: block; width: 150px; height: 104px; object-fit: cover;
  object-position: center top; border-radius: 6px; margin-bottom: 4px;
}}
.gallery .play {{
  background: {code_bg}; color: {fg}; font-size: 2.2em; line-height: 104px;
  text-align: center;
}}
.checks {{ color: {muted}; font-size: .9em; margin: .6em 0 .2em; }}
.check-failed {{ color: {bad}; font-size: .9em; margin: .2em 0; }}
.suggestions a {{ margin-right: .7em; white-space: nowrap; }}
{linkwarning.css(dark)}
{_pygments_css(dark)}
"""


def privacy_html(privacy):
    """The badge on a turn of a private conversation: {label, tone, tip} or None."""
    if not privacy:
        return ""
    tone = privacy.get("tone") if privacy.get("tone") in (
        "ok", "warn", "bad", "pending") else "pending"
    return (f'<span class="privacy {tone}" title="{html.escape(privacy.get("tip", ""))}">'
            f'{html.escape(privacy.get("label", ""))}</span>')


def model_badge(model, is_premium=False, superseded=False):
    """The badge naming the model that wrote an answer (full id on hover), or Premium
    for a turn from before answers recorded their model."""
    if model:
        short = model.rsplit("/", 1)[-1]
        text = f"{short} · earlier answer" if superseded else short
        return (f'<span class="badge" title="{html.escape(model)}">'
                f'{html.escape(text)}</span>')
    return '<span class="badge">Premium</span>' if is_premium else ""


def turn_html(role, content, is_premium=False, streaming=False, privacy=None,
              model=None, superseded=False, links=None, attachments=None, index=None):
    """A turn of the conversation. `index` is its place in the conversation, which the
    turn carries for its Copy button to name (ANSWER_COPY_JS in chat.py): the sanitiser
    lets no data- attribute through, so an answer cannot claim to be another."""
    label = "You" if role == "user" else "Assistant"
    badge = model_badge(model, is_premium, superseded)
    badge += privacy_html(privacy)
    body = render_markdown(content, links)
    if streaming:
        body += '<span class="cursor"></span>'
    if not content and not streaming:
        body = '' if attachments else '<p class="empty">(empty response)</p>'
    if attachments:
        body += attachments_html(attachments)
    classes = html.escape(role)
    if streaming:
        classes += " streaming"         # the placeholder an answer takes the place of
    if superseded:
        classes += " superseded"
    if privacy:
        classes += " private" + (" bad" if privacy.get("tone") == "bad" else "")
    place = f' data-turn="{int(index)}"' if index is not None else ""
    return (f'<div class="turn {classes}"{place}>'
            f'<div class="role">{label}{badge}</div>'
            f'<div class="bubble">{body}</div></div>')


def attachments_html(attached):
    """What was attached to a message: a thumbnail of each picture, the name of each
    text file. Built here, not rendered from Markdown, for the same reason as the
    screenshot: these are the user's own files, and the thumbnails are data: URIs."""
    items = []
    for attachment in attached:
        label = html.escape(attachment.get("label") or attachment.get("name") or "")
        if attachment.get("thumb"):
            src = "data:image/png;base64," + base64.b64encode(
                attachment["thumb"]).decode("ascii")
            items.append(f'<figure class="attached"><img src="{src}" alt="{label}">'
                         f'<figcaption>{label}</figcaption></figure>')
        else:
            items.append(f'<span class="attached file">📄 {label}</span>')
    return f'<div class="attachments">{"".join(items)}</div>'


def screenshot_html(png):
    """The capture, above the first turn: a thumbnail with View and Save.

    Not a .turn - streaming replaces the last .turn in the page - and built here rather
    than rendered from Markdown: the sanitiser is for what models write, and these bytes
    are the user's own capture. The buttons post their data-shot to the window; see
    SCREENSHOT_JS in chat.py.
    """
    src = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    return ('<div class="shot"><div class="role">Screenshot</div>'
            f'<img src="{src}" alt="Screenshot" title="View full size" data-shot="view">'
            '<div class="shot-actions">'
            '<button type="button" data-shot="view">View</button>'
            '<button type="button" data-shot="save">Save…</button>'
            '</div></div>')


def lookup_html(lookup, hidden=0):
    """A dictionary lookup, as GoldenDict lays one out: each dictionary's entries under
    its name, one after another.

    Built here rather than rendered from Markdown, as the screenshot is: the entries
    are markup of the dictionaries' own, already reduced to safe HTML by their readers
    (see assistant/reference), not text a model wrote. Cross-references are lookup:
    links, which the chat window follows itself.
    """
    from ..reference.markup import attr, escape, hide_href, lookup_href
    word, results = lookup["word"], lookup["results"]

    def links(label, words):
        if not words:
            return
        anchors = "".join(f'<a href="{attr(lookup_href(w))}">{escape(w)}</a>'
                          for w in words)
        parts.append(f'<p class="suggestions">{label}: {anchors}</p>')

    total = lookup.get("dictionaries", 0)
    # One dictionary is one: "in 1 dictionaries", "1 of 1 dictionaries" they said.
    dictionaries = "dictionary" if total == 1 else "dictionaries"
    parts = []
    if not results and hidden:
        parts.append(f'<p class="lookup-note">Entries for “{escape(word)}” from {hidden} '
                     f'{"dictionary" if hidden == 1 else "dictionaries"}, hidden in this '
                     f"conversation. Switch them back on in the bar above.</p>")
    elif not results:
        parts.append(f'<p class="lookup-note">No entry for “{escape(word)}” in '
                     f'{total} {dictionaries}.</p>')
        # Spelt nearly as it is, or said so; then beginning as it does.
        links("Did you mean", lookup.get("spellings"))
        links("Nearby", lookup.get("suggestions"))
    elif lookup["found"] != word:
        parts.append(f'<p class="lookup-note">No entry for “{escape(word)}”; showing '
                     f'“{escape(lookup["found"])}”.</p>')
        links("Or did you mean", lookup.get("spellings"))
    for result in results:
        # Each link of the dictionary's that is not secure marked as one, as an
        # answer's are (linkwarning).
        entries = "".join(f'<div class="entry">{linkwarning.mark(entry["html"])}</div>'
                          for entry in result["entries"])
        # Beside the arrow that folds it away, which hides it from sight but not from
        # what questions are sent with: the ✕ takes it out of both, as its button in
        # the bar does (ChatWindow._hide_dictionary).
        name = escape(result["dictionary"])
        hide = (f'<a class="dict-hide" href="{attr(hide_href(result["path"]))}" '
                f'title="Hide {attr(result["dictionary"])} in this conversation: its '
                f'entries, and what questions are sent with. Its button in the bar above '
                f'brings it back.">✕</a>' if result.get("path") else "")
        parts.append(f'<details class="dict" open><summary>{name}{hide}</summary>'
                     f'{entries}</details>')
    count = (f'<span class="badge">{len(results)} of {total} '
             f'{dictionaries}{f" · {hidden} hidden" if hidden else ""}</span>'
             if results or hidden else "")
    return (f'<div class="turn lookup"><div class="role">Look up · {escape(word)}'
            f'{count}</div><div class="bubble">{"".join(parts)}</div></div>')


# The three encyclopedias on the DVD, as search results and sources name them.
EDITION_NAMES = {"EB": "Encyclopedia", "EBI": "Student Encyclopedia",
                 "EBK": "Elementary Encyclopedia"}
# What an answer's sources are called, and said of: Ask Encyclopedia's, and Ask Your
# Notes'.
ENCYCLOPEDIA_SOURCES = {
    "heading": "Encyclopedia sources",
    "limited": "The encyclopedia has little on this question, even after a second search. "
               "Strict keeps the answer to what it has; switch Strict off for a fuller "
               "one, with what is not from the encyclopedia set apart.",
    "foot": "From the 2015 encyclopedia DVD."}
NOTES_SOURCES = {
    "heading": "From your notes",
    "limited": "Your notes say little on this question, even after a second search. Strict "
               "keeps the answer to what they say; switch Strict off for a fuller one, with "
               "what is not from your notes set apart.",
    "foot": "Click a note to open it in Notesnook.",
    "copied": "From your notes in Notesnook."}      # the foot, where there is no click
# Contributors named beside a source before the rest become "and 20 others".
BYLINE_NAMES = 3
# Under an answer with no quotation of the passages in it to check.
NOTHING_CHECKED = ("Quotations checked against the passages: none - nothing in this "
                   "answer was checked word for word.")


def edition(passage):
    """What a passage's source is, beside its title: which encyclopedia, or for a note,
    where it is and how old."""
    return EDITION_NAMES.get(passage["library"], "") or (
        "" if passage["library"] else passage.get("library_name") or "")


def check_where(check):
    """Where a quotation not found word for word in what it cites is, if anywhere."""
    if check["found"]:
        return f"found in [{check['found']}] instead"
    near = check.get("near")
    if near:
        return f"not word for word in any passage, closest in [{near['passage']}]"
    return "not found in any passage"


def sources_html(passages, cited, turn, checks=None, limited=False,
                 said=ENCYCLOPEDIA_SOURCES):
    """The passages an Ask Encyclopedia answer was given, under it - or an Ask Your Notes
    one, with `said` its own words for them.

    Those it cited, by their numbers - each a link that opens the article in Search
    Encyclopedia at what was quoted from it - the rest folded away; the result of
    checking its quotations word for word against them, each not found with a link to
    where it is or comes closest; the pictures and films of the sections it cited; and,
    when the encyclopedia had little on the question, that.
    `turn` is the answer's place in the conversation, which the links name. """
    def item(number, passage):
        # .get: answers saved before contributors and credits were kept have neither.
        names = passage.get("contributors") or []
        by = (f'<span class="by" title="{html.escape(byline(names))}">'
              f'{html.escape(byline(names, most=BYLINE_NAMES))}</span>' if names else "")
        return (f'<li value="{number}"><a href="enc://cite/{int(turn)}/{number}">'
                f'{html.escape(passage["title"])}</a> › {html.escape(passage["heading"])}'
                f'<span class="edition">{html.escape(edition(passage))}'
                f'</span>{by}</li>')

    def tile(address, image, label, caption, credit):
        tip = " — ".join(part for part in (caption, credit) if part)
        return (f'<a href="{address}" title="{html.escape(tip)}">{image}'
                f'{html.escape(_short(label))}'
                + (f'<span class="credit">{html.escape(_short(credit, 60))}</span>'
                   if credit else "")
                + "</a>")

    numbered = list(enumerate(passages, 1))
    used = [(n, p) for n, p in numbered if n in cited] or numbered
    rest = [(n, p) for n, p in numbered if (n, p) not in used]
    parts = []
    if limited:
        parts.append(f'<p class="lookup-note">{html.escape(said["limited"])}</p>')
    parts.append(f'<ol class="sources">{"".join(item(n, p) for n, p in used)}</ol>')
    if rest:
        parts.append(f'<details class="sources-more"><summary>Also found ({len(rest)})'
                     f'</summary><ol class="sources">'
                     f'{"".join(item(n, p) for n, p in rest)}</ol></details>')
    if checks:
        good = sum(1 for c in checks if c["ok"])
        lines = [f'<p class="checks">Quotations checked against the passages: {good} '
                 f'of {len(checks)} found word for word.</p>']
        for number, check in enumerate(checks):
            if check["ok"]:
                continue
            cited_as = (" cited as " + ", ".join(f"[{n}]" for n in check["cited"])
                        if check["cited"] else "")
            show = (f' - <a href="enc://quote/{int(turn)}/{number}">show it</a>'
                    if check.get("near") else "")
            lines.append(f'<p class="check-failed">⚠ “{html.escape(_short(check["quote"]))}”'
                         f"{cited_as}: {check_where(check)}{show}.</p>")
        parts.append("".join(lines))
    elif checks is not None:
        # Checked, and nothing quoted to check: not to be taken for all found.
        parts.append(f'<p class="checks">{NOTHING_CHECKED}</p>')
    tiles, seen = [], set()
    for _n, passage in used:
        credits = passage.get("credits") or {}
        for assembly, picture, caption in passage["pictures"]:
            if ("picture", assembly) not in seen:
                seen.add(("picture", assembly))
                # JSON-saved answers key the credits by string.
                credit = credits.get(assembly) or credits.get(str(assembly)) or ""
                tiles.append(tile(f"enc://assembly/{int(assembly)}",
                                  f'<img src="enc://image/{int(picture)}" alt="">',
                                  caption, caption, credit))
        for film in passage["films"]:
            if ("film", film["assembly"]) not in seen:
                seen.add(("film", film["assembly"]))
                still = (f'<img src="enc://image/{int(film["image"])}" alt="">'
                         if film.get("image") else '<span class="play">▶</span>')
                tiles.append(tile(f"enc://film/{int(film['assembly'])}", still + "▶ ",
                                  film["caption"] or film["title"], film["caption"],
                                  film.get("credit") or ""))
    if tiles:
        parts.append(f'<div class="gallery">{"".join(tiles[:12])}</div>')
    parts.append(f'<p class="lookup-note">{html.escape(said["foot"])}</p>')
    return (f'<div class="turn lookup"><div class="role">{html.escape(said["heading"])}</div>'
            f'<div class="bubble">{"".join(parts)}</div></div>')


def _short(text, limit=90):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data: enc:; "
       "form-action 'none'; base-uri 'none'")


def document(turns_html, dark):
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'>"
            f"<meta http-equiv='Content-Security-Policy' content=\"{CSP}\">"
            f"<style>{page_css(dark)}</style></head>"
            f"<body>{turns_html}<div id='end'></div></body></html>")
