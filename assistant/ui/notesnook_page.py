"""Settings > Notesnook: DA Notesnook Unofficial, saved to and asked from this app.

The key is made in Notesnook, which is also where the user says which notes this app may
read and where it may save (assistant/notesnook.py). Test connection asks it with the
key as typed; the notebooks there are to choose from come with the answer. With a key
saved already, that is asked once as the page is opened, if Notesnook is running: never
started for it, and never waited for by the dialog.
"""

from .. import errors, gtkcompat  # noqa: F401  (pins GI versions)
from gi.repository import GLib, Gtk

from .. import notesnook, offloop
from .notesaving import how_to_allow

HOW = ("Works with <b>DA Notesnook Unofficial</b> on this computer, over a local "
       "connection only you can open. In Notesnook: Settings &gt; DA Config, turn on "
       "<b>Local access for AI tools</b>, then <b>Add an AI tool…</b> and choose DA "
       "Assistant. It shows a key to paste here. Notesnook is also where you choose which "
       "notes this app may read, and where it may save. Notes in its vault are never "
       "given.")
NONE_CHOSEN = "None chosen here"


class NotesnookPage(Gtk.Box):
    def __init__(self, config, combo, label):
        """`combo()` and `label(text)`: the dialog's own (SettingsDialog._combo)."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("start", "end", "top", "bottom"):
            getattr(self, f"set_margin_{side}")(14)
        self._config = config
        self._job = None

        self.enabled = Gtk.CheckButton.new_with_label(
            "Save conversations to Notesnook, and Ask Your Notes")
        self.enabled.set_active(bool(config.notesnook_enabled))
        self.enabled.set_tooltip_text(
            "Off, there is no Save to Notesnook button, Ask Your Notes isn't in the tray "
            "menu, its shortcut is left to other programs, and Notesnook is asked nothing.")
        self.enabled.connect("toggled", lambda _w: self._sync())
        self.pack_start(self.enabled, False, False, 0)
        self.pack_start(self._note(HOW), False, False, 0)

        section = self.section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.pack_start(section, False, False, 0)
        grid = Gtk.Grid(row_spacing=8, column_spacing=12)
        section.pack_start(grid, False, False, 0)
        self.key = Gtk.Entry(hexpand=True)
        self.key.set_text(config.notesnook_key or "")
        self.key.set_visibility(False)
        self.key.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        self.key.set_tooltip_text("Kept in your desktop's keyring (GNOME Keyring, KWallet)")
        self.test = Gtk.Button.new_with_label("Test connection")
        self.test.connect("clicked", lambda _w: self._ask(told=True))
        grid.attach(label("Notesnook's key"), 0, 0, 1, 1)
        grid.attach(self.key, 1, 0, 1, 1)
        grid.attach(self.test, 2, 0, 1, 1)
        self.notebook = combo()
        self.notebook.set_tooltip_text(
            "The notebook conversations are saved to, from those Notesnook lets this app "
            "save to")
        grid.attach(label("Save to notebook"), 0, 1, 1, 1)
        grid.attach(self.notebook, 1, 1, 2, 1)
        self.status = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        self.status.get_style_context().add_class("dim-label")
        section.pack_start(self.status, False, False, 0)

        section.pack_start(Gtk.Separator(), False, False, 6)
        self.strict = Gtk.CheckButton.new_with_label(
            "Ask Your Notes: Strict - the model is told to answer from your notes alone")
        self.strict.set_active(bool(config.notes_strict))
        self.strict.set_tooltip_text(
            "The default for new Ask Your Notes windows; each can switch it. Strict: where "
            "your notes have nothing, the model is told to say so rather than fill in.")
        section.pack_start(self.strict, False, False, 0)
        self.any_model = Gtk.CheckButton.new_with_label(
            "Ask Your Notes: allow models outside Privacy Mode")
        self.any_model.set_active(bool(config.notes_any_model))
        section.pack_start(self.any_model, False, False, 0)
        section.pack_start(self._note(
            "Ask Your Notes sends your question to a model with the parts of your notes "
            "that fit it. Off, they go to Privacy Mode's attested models only, even while "
            "Privacy Mode is off. On, they go to the model you use for everything else, "
            "and its provider can read them."), False, False, 0)

        self._list_notebooks({}, config.notesnook_notebook)
        self._sync()
        self.connect("destroy", lambda _w: self._let_go())
        if config.notesnook_enabled and config.notesnook_key:
            self._ask()

    @staticmethod
    def _note(markup):
        note = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        note.set_markup(f"<small>{markup}</small>")
        note.get_style_context().add_class("dim-label")
        return note

    def _sync(self):
        self.section.set_sensitive(self.enabled.get_active())

    def _list_notebooks(self, may, chosen):
        """The notebooks there are to save to, by what Notesnook said (connection()); the
        one chosen stays, listed or not."""
        notebooks = may.get("notebooks") or []
        self.notebook.remove_all()
        self.notebook.append("", without_a_choice(may))
        for notebook in notebooks:
            self.notebook.append(notebook["id"], notebook["title"])
        if chosen and all(notebook["id"] != chosen for notebook in notebooks):
            self.notebook.append(chosen, "The one you chose before (its AI access no longer "
                                         "lets this app save to it)" if notebooks
                                 else "The one you chose before")
        self.notebook.set_active_id(chosen or "")

    # ---- asking Notesnook ---------------------------------------------------

    def _let_go(self):
        if self._job is not None:
            self._job.cancel()
            self._job = None

    def _ask(self, told=False):
        """What this app may do there, with the key as typed. `told`: the user asked, and
        is told what went wrong."""
        self._let_go()
        key = self.key.get_text().strip()
        if not key:
            self.status.set_text("Paste the key Notesnook shows first")
            return
        store = notesnook.Notesnook(key)
        self.test.set_sensitive(False)
        if told:
            self.status.set_text("Asking Notesnook…")

        def came(may):
            self._job = None
            self.test.set_sensitive(True)
            self._list_notebooks(may, self.notebook.get_active_id() or "")
            self.status.set_text("OK — " + describe(may))

        def failed(error):
            self._job = None
            self.test.set_sensitive(True)
            if told:
                if not isinstance(error, (notesnook.NotesError, offloop.Late)):
                    errors.record(f"Notesnook's test failed: {error!r}")
                self.status.set_text(f"Failed — {errors.describe(error)}")

        self._job = offloop.run(store.connection, came, failed,
                                seconds=notesnook.ANSWER_SECONDS + 5, what="Notesnook",
                                name="da-assistant-notes-test")

    def values(self):
        return {"notesnook_enabled": self.enabled.get_active(),
                "notesnook_key": self.key.get_text().strip(),
                "notesnook_notebook": self.notebook.get_active_id() or "",
                "notes_strict": self.strict.get_active(),
                "notes_any_model": self.any_model.get_active()}


def without_a_choice(may):
    """Where conversations go with no notebook chosen here."""
    usual = next((notebook["title"] for notebook in may.get("notebooks") or ()
                  if notebook["id"] == may.get("notebook")), None)
    if usual:
        return f"{NONE_CHOSEN}: {usual}, as set in Notesnook"
    if may.get("canSaveAnywhere"):
        return f"{NONE_CHOSEN}: in no notebook"
    return f"{NONE_CHOSEN}: asked for when you save" if may else NONE_CHOSEN


def describe(may):
    """What Notesnook said of what this app may do, in words."""
    count = may.get("notes") or 0
    said = [f"this app can read {count:,} note{'' if count == 1 else 's'}"
            if count else "this app can read none of your notes"]
    notebooks = may.get("notebooks") or []
    if may.get("canSaveAnywhere"):
        said.append("and save anywhere")
    elif not notebooks:
        said.append("and save nowhere yet")
    else:
        said.append(f"and save to {len(notebooks)} "
                    f"notebook{'' if len(notebooks) == 1 else 's'}")
    text = " ".join(said) + "."
    if not may.get("canSaveAnywhere") and not notebooks:
        text += " " + how_to_allow(may)
    if may.get("asksFirst"):
        text += " Notesnook asks you before each note is saved."
    if may.get("isSignedIn") is False:
        text += (" You aren't signed in there, so conversations are saved without their "
                 "pictures.")
    return text
