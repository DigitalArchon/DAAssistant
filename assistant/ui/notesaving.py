"""Save to Notesnook: a conversation kept as a note, with its pictures, by one click; and
a note shown in Notesnook.

A NoteKeeper belongs to a conversation window (ui/chat.py) and has its two buttons: Save
to Notesnook, in the header while Settings > Notesnook is on, and Open note, by the
message box once it is saved. What is asked of Notesnook (assistant/notesnook.py) is
asked on a thread, as it may have to be started and unlocked first, and Stop ends the
wait. Saved again, a conversation goes into the same note, unless the user has changed
that note since: then it becomes a new one, and theirs is left as it is.
"""

import base64
import io
import re
import threading

from .. import errors, gtkcompat  # noqa: F401  (pins GI versions)
from gi.repository import GLib, Gtk, Pango

from .. import hostenv, notesnook, offloop
from ..reference import notes

TITLE_CHARS = 80
NO_KEY = ("This app has no key for Notesnook yet: Settings > Notesnook says how to get "
          "one")


class NoteKeeper:
    def __init__(self, window):
        self._window, self._config = window, window.config
        self._cancel = None                 # of what is under way: saving, or opening
        self._shown = None                  # the note that Open note shows
        self._news = False                  # whether the status line is about a note
        self._stopped = "Stopped"           # what Stop says

        self.button = Gtk.Button.new_from_icon_name("accessories-text-editor-symbolic",
                                                    Gtk.IconSize.BUTTON)
        self.button.connect("clicked", lambda _w: self.save())
        self.button.set_tooltip_text(
            "Save the whole conversation to Notesnook, with its pictures. Saved again, "
            "the same note is updated, unless you have changed it since.")
        self.button.set_no_show_all(True)

        self.open_button = Gtk.Button.new_with_label("Open note")
        self.open_button.set_tooltip_text("Show the note this conversation was saved to, in Notesnook")
        self.open_button.connect("clicked", lambda _w: self.open(*self._shown))
        self.open_button.set_no_show_all(True)
        self.sync()

    def sync(self):
        """The button there or not, as the settings say."""
        self.button.set_visible(bool(self._config.notesnook_enabled))

    def forget(self):
        """Something else happens in the window: the note saved is no longer the news."""
        self._shown, self._news = None, False
        self.open_button.hide()
        self._make_room()

    def _make_room(self):
        """How to send makes way for what is said of the note, on the same line."""
        self._window.hint.set_visible(not self._news and not self.busy)

    @property
    def busy(self):
        return self._cancel is not None

    def stop(self):
        """End what is under way, for the user at once. False if nothing is."""
        cancel, self._cancel = self._cancel, None
        if cancel is None:
            return False
        cancel.set()
        self._window.stop_button.hide()
        self._window.status.set_text(self._stopped)
        self._make_room()
        return True

    # ---- saving -------------------------------------------------------------

    def save(self):
        window, conversation = self._window, self._window.conversation
        if self.busy or window._busy():
            return
        if not conversation and not window.screenshot:
            window.status.set_text("There is nothing to save yet")
            return
        if not self._config.notesnook_key:
            window.status.set_text(NO_KEY)
            return
        # All of it as it is now: what is asked meanwhile is saved the next time.
        pictures, screenshot = [], window.screenshot

        def place(picture):
            pictures.append(picture)
            return f"picture-{len(pictures)}"

        if screenshot:
            place({"name": "Screenshot.png", "mime": "image/png"})
        whole = window._markdown("picture-1" if screenshot else None, place)
        text_only = window._markdown() if pictures else whole
        title = title_for(window.get_title(), conversation)
        # Kept with the conversation's first turn, so each page of a dictionary window
        # has a note of its own, and Undo after Clear brings the note back with it.
        first = conversation[0] if conversation else {}
        notebook, replaces = self._config.notesnook_notebook, first.get("note")
        store = notesnook.Notesnook(self._config.notesnook_key)

        def work(say, cancel):
            may = store.ready(say, cancel, env=hostenv.user_env())
            if not has_place(may, notebook):
                return None, may
            keeps = may.get("isSignedIn") is not False
            say("Saving to Notesnook…")
            # From here on it can be there already when Stop is pressed.
            self._stopped = "Stopped: the note may have been saved all the same"
            given = [ready_picture(picture, f"picture-{number}",
                                   screenshot if number == 1 else None)
                     for number, picture in enumerate(pictures, 1)] if keeps else []
            saved = store.save(title, whole if keeps else text_only, given,
                               notebook=notebook or None, tags=[notes.OWN_TAG],
                               replaces=replaces, cancel=cancel)
            return saved, not keeps and bool(pictures)

        def done(result):
            saved, without = result
            if saved is None:
                return self._ask_where(without)
            first["note"] = {"id": saved["id"], "version": saved["version"]}
            where = ", ".join(saved.get("notebooks") or ())
            words = f"Saved to Notesnook{', in ' + where if where else ''}"
            if replaces and not saved.get("hasReplaced"):
                words = "Saved as a new note: the earlier one has changed"
            elif replaces:
                words = "Saved to Notesnook: the note is up to date"
            if without:
                words += ", without its pictures (Notesnook takes them once signed in)"
            if window._destroyed:
                return ""
            self._shown = (saved["id"], saved.get("title") or title)
            self.open_button.show()
            return words

        self._run(work, done, "Not saved to Notesnook")

    def _ask_where(self, may):
        """Which notebook to save to, asked by the button; saved once it is answered."""
        if self._window._destroyed:
            self._window.app.notify("Not saved to Notesnook: choose a notebook for it in "
                                    "Settings > Notesnook")
            return ""

        def chosen(notebook):
            self._config.notesnook_notebook = notebook
            try:
                self._config.save()
            except OSError as e:
                # It counts for as long as the app runs.
                errors.record(f"The notebook to save to was not kept: {e!r}")
            self.save()

        self.where = WhereToSave(self.button, may, chosen)
        self.where.popup()
        return "Not saved yet: choose a notebook" if may.get("notebooks") else "Not saved"

    # ---- showing ------------------------------------------------------------

    def open(self, note_id, title=""):
        """Show a note in Notesnook, started first if it isn't running."""
        if self.busy:
            return
        store = notesnook.Notesnook(self._config.notesnook_key)

        def work(say, cancel):
            store.ready(say, cancel, env=hostenv.user_env())
            store.open(note_id, cancel)

        self._run(work, lambda _none: f"Opened in Notesnook{': ' + title if title else ''}",
                  "Not opened in Notesnook")

    # ---- off the main loop --------------------------------------------------

    def _run(self, work, done, refused):
        """work(say, cancel) on a thread; then the status line told done(its result), or
        `refused` and why. With an answer on its way the line is the answer's."""
        window = self._window
        cancel = self._cancel = threading.Event()
        self._stopped = "Stopped"

        def tell(words):
            if self._cancel is cancel and not window._destroyed and window._cancel is None:
                window.status.set_text(words)
            return False

        def over():
            """Whether this was let go of (stop)."""
            if self._cancel is not cancel:
                return True
            self._cancel = None
            if not window._destroyed and window._cancel is None:
                window.stop_button.hide()
            return False

        def came(result):
            if over():
                return
            words = done(result)
            if window._destroyed:
                return
            self._news = bool(words) and window._cancel is None
            self._make_room()
            if words and window._cancel is None:
                window.status.set_text(words)

        def failed(error):
            if over():
                return
            if not isinstance(error, notesnook.NotesError):
                errors.record(f"{refused}: {error!r}")
            words = f"{refused}: {errors.describe(error)}"
            if window._destroyed or window._cancel is not None:
                window.app.notify(words)    # no line of this window's to say it on
            else:
                window.status.set_text(words)
                self._news = True
            if not window._destroyed:
                self._make_room()

        # No limit of offloop's: every step has its own, and Stop ends them all.
        offloop.run(lambda: work(lambda words: GLib.idle_add(tell, words), cancel),
                    came, failed, seconds=None, name="da-assistant-notes")
        self._make_room()
        if window._cancel is None:
            window.status.set_text("Asking Notesnook…")
            window.stop_button.show()


def has_place(may, notebook):
    """Whether a note has somewhere to go, as Notesnook has it now: to the `notebook`
    chosen here or, with none chosen (""), to the one Notesnook would take."""
    if notebook:
        return any(there["id"] == notebook for there in may.get("notebooks") or ())
    return bool(may.get("notebook") or may.get("canSaveAnywhere"))


def how_to_allow(may):
    """What the user does in Notesnook to let this app save to a notebook."""
    name = may.get("profile")
    return ("In Notesnook, right-click the notebook to save to and set its AI access"
            + (f" for “{name}”" if name else "") + " to “Can read and change”.")


class WhereToSave(Gtk.Popover):
    """The notebooks this app may save to, by the button that saves: chosen(its id) once
    one is picked. With none, what to do about it."""

    def __init__(self, button, may, chosen):
        super().__init__(relative_to=button)
        self.connect("closed", lambda _w: GLib.idle_add(self.destroy))
        self._chosen = chosen
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=12)
        self.add(box)
        notebooks = may.get("notebooks") or []
        heading = Gtk.Label(xalign=0)
        heading.set_markup("<b>Save to which notebook?</b>" if notebooks
                           else "<b>Notesnook lets this app save nowhere yet</b>")
        box.pack_start(heading, False, False, 0)
        self.rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        if notebooks:
            for notebook in notebooks:
                row = Gtk.ListBoxRow()
                row.notebook = notebook["id"]
                row.add(Gtk.Label(label=notebook["title"], xalign=0, margin=6,
                                  max_width_chars=50, ellipsize=Pango.EllipsizeMode.MIDDLE))
                self.rows.add(row)
            self.rows.connect("row-activated", self._picked)
            scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                          max_content_height=300,
                                          propagate_natural_height=True)
            scrolled.add(self.rows)
            box.pack_start(scrolled, True, True, 0)
        self.words = Gtk.Label(
            label="Used from now on. Settings > Notesnook changes it." if notebooks
            else how_to_allow(may) + " Then save again.",
            xalign=0, wrap=True, max_width_chars=44)
        if notebooks:
            self.words.get_style_context().add_class("dim-label")
        box.pack_start(self.words, False, False, 0)
        box.show_all()

    def _picked(self, _rows, row):
        chosen, self._chosen = self._chosen, None
        self.popdown()
        if chosen is not None:                  # once, however often it is clicked
            chosen(row.notebook)


def title_for(window_title, conversation):
    """What the note is called: the window's title, and what was asked first."""
    said = ""
    for turn in conversation:
        if turn.get("role") == "user":
            said = turn.get("plain_display", turn.get("display") or turn.get("content"))
        elif turn.get("heading"):
            said = turn["heading"]
        if said:
            break
    line = next((words for words in map(notes.plain, (said or "")[:4000].splitlines())
                 if words.strip()), "")
    line = re.sub(r"\s+", " ", line.lstrip("#>-*• ")).strip()
    if len(line) > TITLE_CHARS:
        line = line[:TITLE_CHARS].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"
    return f"{window_title}: {line}" if line else window_title


def ready_picture(picture, name, data=None):
    """A picture as Notesnook takes it: {name, mime, data}, re-encoded if it is too large
    for it. `data`: its bytes, for one that isn't in base64 yet."""
    mime = picture["mime"]
    if data is None:
        encoded = picture["base64"]
        if len(encoded) * 3 // 4 <= notesnook.LARGEST_PICTURE \
                and mime in notesnook.PICTURE_TYPES:
            return {"name": name, "mime": mime, "data": encoded}
        data = base64.b64decode(encoded)
    if len(data) > notesnook.LARGEST_PICTURE or mime not in notesnook.PICTURE_TYPES:
        data, mime = _smaller(data), "image/jpeg"
    return {"name": name, "mime": mime, "data": base64.b64encode(data).decode("ascii")}


def _smaller(data):
    from PIL import Image

    image = Image.open(io.BytesIO(data)).convert("RGB")
    while True:
        out = io.BytesIO()
        image.save(out, "JPEG", quality=90)
        if out.tell() <= notesnook.LARGEST_PICTURE or min(image.size) < 200:
            return out.getvalue()
        image = image.resize((image.width * 3 // 4, image.height * 3 // 4))
