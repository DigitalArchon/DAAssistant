"""Ask Your Notes: a question answered from the user's own notes in DA Notesnook
Unofficial, with the notes it rests on.

Notesnook finds the notes on this computer (notesnook.py), and gives only those its own
access profile for this app lets it. Their sections that fit the question best are chosen
here (reference/notes.py), and go with the question to the model: a private one, unless
Settings > Notesnook allows any. Then as in Ask Encyclopedia (sourced.py) - each
quotation checked word for word, each citation a link, which opens the note in Notesnook.
"""

import time

from .. import gtkcompat  # noqa: F401  (pins GI versions)

from .. import hostenv, notesnook, prompts
from ..reference import notes
from ..reference.encyclopedia import research_context
from . import markdown_html
from .sourced import SourcedWindow, strings

# Of how many notes the sections are looked at, and how much of each one's text.
NOTES = 24
NOTE_CHARS = 100_000


class AskNotesWindow(SourcedWindow):
    SAID = markdown_html.NOTES_SOURCES

    def __init__(self, app, question=None, privacy=None):
        super().__init__(app, "Ask Your Notes", [], web_search=False,
                         system=prompts.ask_notes_system(app.config.default_language),
                         privacy=privacy)
        self._add_strict(
            app.config.notes_strict,
            "On: the model is told to answer from what is found in your notes and nothing "
            "else, and to say so where they don't answer the question. Off: it may answer "
            "what they don't cover, under a heading of its own, Not from your notes. "
            "Either way the app checks the answer's quotations against your notes, not "
            "what it says in its own words.")
        self.header.show_all()
        if question:
            self.message_box_text(question)

    # ---- asking -------------------------------------------------------------

    def _gather(self, prepared, cancel, status, private_kwargs):
        """Plan, search, check, and if need be search again, as AskEncyclopediaWindow
        does; the notes stay on this computer but for the passages chosen."""
        question, before = prepared["question"], prepared["before"]
        strict = prepared["strict"]
        store = notesnook.Notesnook(self.config.notesnook_key)
        # Before anything of the question goes to a model: without the notes there is
        # nothing to ask it for.
        readable = store.ready(status, cancel, env=hostenv.user_env()).get("notes", 0)
        if not readable:
            raise notesnook.NotesError(
                "Notesnook lets this app read none of your notes. In Notesnook, right-click "
                "a note, notebook or tag and choose AI access, or change what this app's "
                "access profile says of everything else (DA Config, AI tools)")

        status("Planning the search…")
        plan = self._ask_json(prepared, prompts.NOTES_PLAN,
                              prompts.encyclopedia_plan(question, before), cancel,
                              private_kwargs)
        if cancel.is_set():
            return "", None
        planned = strings(plan.get("queries"), 5)
        status(f"Searching {readable:,} note{'s' if readable != 1 else ''}…")
        passages = self._find(store, notes.searches(question, planned, before), cancel)

        status("Checking what was found…")
        check = self._ask_json(prepared, prompts.NOTES_CHECK,
                               prompts.notes_check(question, passages, planned), cancel,
                               private_kwargs)
        if cancel.is_set():
            return "", None
        limited = False
        if check.get("enough") is False or not passages:
            queries, more = strings(check.get("queries"), 4), []
            if queries:
                status("Searching your notes again…")
                more = self._find(store, notes.searches(" ".join(queries), queries), cancel,
                                  limit=6, budget=notes.CHARS // 2,
                                  exclude={(p["article"], p["section"]) for p in passages})
                passages += more
            limited = len(more) < 2

        passages = self._with_carried(passages, prepared)
        if passages:
            addition = (prompts.ask_notes_rules(strict, time.strftime("%A %d %B %Y"))
                        + research_context(passages))
            count = len({p["article"] for p in passages})
            status(f"Answering from {count} note{'s' if count != 1 else ''}…")
        else:
            addition = (prompts.ASK_NOTES_NOTHING if strict
                        else prompts.ASK_NOTES_NOTHING_LABELLED)
            status("Nothing found in your notes…")
        return addition, {"passages": passages, "limited": limited and strict,
                          "question": question, "strict": strict}

    @staticmethod
    def _find(store, queries, cancel, **which):
        if not queries:
            return []
        found = store.find(queries, limit=NOTES, characters=NOTE_CHARS,
                           without_tags=notes.LEFT_OUT, cancel=cancel)
        return notes.passages(found.get("notes") or (), queries, **which)

    # ---- the answer ---------------------------------------------------------

    def _follow_encyclopedia(self, uri):
        """A citation, or a quotation marked ⚠, opens its note in Notesnook."""
        found = self._cited(uri)
        if found is not None:
            self.notes.open(found[0]["article"], found[0]["title"])
