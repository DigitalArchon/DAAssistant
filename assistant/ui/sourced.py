"""A window whose answers rest on numbered passages, and show it: what Ask Encyclopedia
(encyclopedia_windows.py) and Ask Your Notes (notes_windows.py) share.

A question is planned, searched, checked and answered - each window's own _gather. Then
every quotation in the answer is checked word for word against the passage it cites, its
citations are made links to what they cite, and its sources are listed under it.
"""

import re

from .. import gtkcompat  # noqa: F401  (pins GI versions)
from gi.repository import Gtk

from ..llm import LLMError
from ..reference.encyclopedia import (byline, check_quotes, cited, plain_citations,
                                      read_json)
from . import markdown_html
from .chat import ChatWindow

# Passages carried from the answer before into a follow-up, and how many a question may
# have in all once the second search has added its own.
CARRIED_PASSAGES = 4
MOST_PASSAGES = 14
# The plan and the check are a few lines of JSON each.
PLAN_TOKENS = 600

_CITATION = re.compile(r"\[(\d+(?:\s*[,–-]\s*\d+)*)\]")


class SourcedWindow(ChatWindow):
    # What the sources are called, and said of.
    SAID = markdown_html.ENCYCLOPEDIA_SOURCES

    def _add_strict(self, on, tooltip):
        """The Strict switch in the header, and no web search: answers come from the
        passages, and a web search would bring in everything else."""
        self.search_toggle.set_active(False)
        self.search_toggle.set_no_show_all(True)
        self.search_toggle.hide()
        self.strict_switch = Gtk.Switch(active=bool(on), valign=Gtk.Align.CENTER)
        strict = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        strict.pack_start(Gtk.Label(label="Strict"), False, False, 0)
        strict.pack_start(self.strict_switch, False, False, 0)
        strict.set_tooltip_text(tooltip)
        self.header.pack_end(strict)

    # ---- asking -------------------------------------------------------------

    def _prepare_answer(self):
        asked = [turn.get("content") or "" for turn in self.conversation
                 if turn["role"] == "user" and not turn.get("error")]
        if not asked:
            return None
        carried = next((turn["passages"] for turn in reversed(self.conversation)
                        if turn["role"] == "assistant" and turn.get("passages")), [])
        return {"question": asked[-1], "before": asked[-2] if len(asked) > 1 else None,
                "carried": carried[:CARRIED_PASSAGES],
                "strict": self.strict_switch.get_active(),
                "model": self.current_model}

    def _ask_json(self, prepared, system, content, cancel, private_kwargs):
        """A short call for JSON - the plan, or the check - as {} if it fails: a search
        without a plan is worse, not impossible."""
        try:
            reply = self.app.client.complete(
                prepared["model"], [{"role": "user", "content": content}],
                cancel=cancel, system=system, max_tokens=PLAN_TOKENS, **private_kwargs)
        except LLMError as e:
            print(f"[{type(self).__name__}] {system[:30]}…: {e}")
            return {}
        finally:
            if self.privacy is not None:
                self.privacy.pop_receipt(cancel)        # this call's own, no other's
        return read_json(reply)

    @staticmethod
    def _with_carried(passages, prepared):
        """`passages` with the ones the answer before was given that were not found
        again, for a follow-up about them."""
        found = {(p["article"], p["section"]) for p in passages}
        return (passages + [passage for passage in prepared["carried"]
                            if (passage["article"], passage["section"]) not in found]
                )[:MOST_PASSAGES]

    # ---- the answer ---------------------------------------------------------

    def _finish_answer(self, turn, payload):
        """Check every quotation against its passage, mark the ones not found - each
        mark a link to where the passage has it, or comes closest - and make the
        citations links to what they cite."""
        passages = (payload or {}).get("passages")
        if not passages:
            return
        index = len(self.conversation)      # where the answer is about to go
        turn["content"] = text = display = plain_citations(turn["content"])
        # The question quoted back is the reader's words, not a quotation of a passage;
        # what a Strict answer says of its own, under whatever heading, is checked too.
        checks = check_quotes(text, passages, question=payload.get("question"),
                              strict=payload.get("strict", True))
        for number, check in sorted(enumerate(checks), key=lambda c: -c[1]["end"]):
            if check["ok"]:
                continue
            end = check["end"]
            text = text[:end] + " ⚠" + text[end:]
            mark = (f"[⚠](enc://quote/{index}/{number})" if check.get("near")
                    else "⚠")
            display = display[:end] + " " + mark + display[end:]

        def link(match):
            numbers = cited(match.group(0), len(passages))
            if not numbers:
                return match.group(0)
            return "".join(f"[\\[{n}\\]](enc://cite/{index}/{n})" for n in numbers)

        turn.update(passages=passages, checks=checks, export=text,
                    display=_CITATION.sub(link, display),
                    links=("enc://cite/", "enc://quote/"))

    def _after_answer(self, turn, payload):
        passages = turn.get("passages")
        if not passages:
            return
        index = self.conversation.index(turn)
        numbers = cited(turn["content"], len(passages))
        checks = turn.get("checks") or []
        failed = sum(1 for c in checks if not c["ok"])
        limited = (payload or {}).get("limited")
        self._append_turn({
            "role": "sources", "content": "", "heading": self.SAID["heading"],
            # The plain-text view's, with links it follows; and Copy's and Save's.
            "display": sources_markdown(passages, numbers, index, checks, limited,
                                        self.SAID),
            "export": sources_markdown(passages, numbers, None, checks, limited,
                                       self.SAID),
            "html": markdown_html.sources_html(passages, numbers, index, checks,
                                               limited, self.SAID)},
            scroll=None)
        if failed:
            self.status.set_text(f"⚠ {failed} quotation{'s' if failed > 1 else ''} not "
                                 f"found word for word - click ⚠ to see the source")

    def _cited(self, uri):
        """(passage, what was quoted from it) for a link in an answer or its sources: a
        citation, or a quotation marked ⚠, which leads to where its passage has it or
        comes closest. None for any other link."""
        found = re.match(r"enc://(cite|quote)/(\d+)/(\d+)$", uri)
        if not found:
            return None
        kind, index, number = found.group(1), int(found.group(2)), int(found.group(3))
        if index >= len(self.conversation):
            return None
        turn = self.conversation[index]
        passages = turn.get("passages") or []
        checks = turn.get("checks") or []
        if kind == "quote":
            near = checks[number].get("near") if number < len(checks) else None
            if not near or not 1 <= near["passage"] <= len(passages):
                return None
            return passages[near["passage"] - 1], near
        if not 1 <= number <= len(passages):
            return None
        # What was quoted from it: the words the check found word for word, in the
        # passage's own words, which the page has - not the answer's ellipses and
        # dashes, nor another sentence with the same words - else where a quotation came
        # closest to it.
        quoted = next(({"text": c["quote"], "span": c.get("span")} for c in checks
                       if c["ok"] and c["found"] == number), None) or \
            next((c["near"] for c in checks if not c["ok"]
                  and (c.get("near") or {}).get("passage") == number), None)
        return passages[number - 1], quoted


def _md(text):
    """`text` safe in Markdown: its brackets, emphasis and backticks taken literally."""
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", " ".join((text or "").split()))


def sources_markdown(passages, cited_numbers, turn, checks=None, limited=False,
                     said=markdown_html.ENCYCLOPEDIA_SOURCES):
    """An answer's sources as Markdown - what sources_html shows, for the plain-text
    view and for Copy and Save. With `turn`, the answer's place in the conversation, the
    sources and their pictures and films are links the window follows; without, plain.
    `checks`: check_quotes' - [] says that nothing was checked, None says nothing.
    `said`: what they are called, and said of (markdown_html.ENCYCLOPEDIA_SOURCES).
    """
    def link(label, address):
        return f"[{_md(label)}]({address})" if turn is not None else _md(label)

    numbered = list(enumerate(passages, 1))
    used = [(n, p) for n, p in numbered if n in cited_numbers] or numbered
    rest = [(n, p) for n, p in numbered if (n, p) not in used]

    def item(n, p):
        edition = markdown_html.edition(p)
        by = byline(p.get("contributors") or [], most=markdown_html.BYLINE_NAMES)
        return (f"{n}. {link(p['title'], f'enc://cite/{turn}/{n}')} › {_md(p['heading'])}"
                f" - {edition}{f' · {_md(by)}' if by else ''}")

    def credited(label, credit):
        return f"{label} ({credit})" if credit else label

    lines = []
    if limited:
        lines += [f"_{said['limited']}_", ""]
    lines += [item(n, p) for n, p in used]
    if rest:
        lines += ["", "Also found:"] + [item(n, p) for n, p in rest]
    if checks:
        good = sum(1 for c in checks if c["ok"])
        lines += ["", f"Quotations checked against the passages: {good} of {len(checks)} "
                      f"found word for word."]
        for number, check in enumerate(checks):
            if check["ok"]:
                continue
            cited_as = (" cited as " + ", ".join(f"[{n}]" for n in check["cited"])
                        if check["cited"] else "")
            show = (f" - [show it](enc://quote/{turn}/{number})"
                    if turn is not None and check.get("near") else "")
            lines.append(f"⚠ “{_md(check['quote'])}”{cited_as}: "
                         f"{markdown_html.check_where(check)}{show}.")
    elif checks is not None:
        lines += ["", markdown_html.NOTHING_CHECKED]
    media, seen = [], set()
    for _n, passage in used:
        credits = passage.get("credits") or {}
        for assembly, _picture, caption in passage["pictures"]:
            if ("picture", assembly) not in seen:
                seen.add(("picture", assembly))
                credit = credits.get(assembly) or credits.get(str(assembly)) or ""
                media.append(credited(link(caption or "Picture",
                                           f"enc://assembly/{int(assembly)}"), _md(credit)))
        for film in passage["films"]:
            if ("film", film["assembly"]) not in seen:
                seen.add(("film", film["assembly"]))
                media.append(credited(link("▶ " + (film["caption"] or film["title"] or "Film"),
                                           f"enc://film/{int(film['assembly'])}"),
                                      _md(film.get("credit") or "")))
    if media:
        lines += ["", "Pictures and films: " + " · ".join(media[:12])]
    foot = said["foot"] if turn is not None else said.get("copied", said["foot"])
    lines += ["", f"_{foot}_"]
    return "\n".join(lines)


def strings(value, limit):
    """A model's list of strings, as one - whatever it sent instead."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        if isinstance(item, str) and item.strip() and item.strip() not in out:
            out.append(" ".join(item.split())[:120])
    return out[:limit]
