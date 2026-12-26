"""Searchable model picker.

A provider lists hundreds of models, so this is a filtered list rather than a combo box:
type to narrow, tick to restrict to vision-capable or free models, and the pricing and
context length are shown inline so a choice can be made without leaving the app. The
provider whose list it is can be changed here too; .provider says which the chosen
model is from.
"""

import threading

from .. import gtkcompat  # noqa: F401  (pins GI versions)
from gi.repository import GLib, Gtk, Pango

from .. import levels, models as catalogue, privacy, providers, sealed

COL_ID, COL_PRICE, COL_CONTEXT, COL_CAPS, COL_HAYSTACK, COL_DESC, COL_PRIVACY = range(7)
# The providers whose models Privacy Mode can use: NanoGPT's TEE/ and private/ ones,
# Tinfoil's, and Chutes' -TEE ones (named "Tinfoil::..." and "Chutes::..." there).
PRIVATE_PROVIDERS = (providers.NANOGPT, providers.TINFOIL, providers.CHUTES)
# nano-gpt pauses TEE/ models and takes them up again within minutes, and its cached list
# is good for hours: one older than this is shown at once, and fetched again behind it.
PAUSES_KNOWN_SECONDS = 10 * 60


class ModelBrowser(Gtk.Dialog):
    """Pick a model id. Returns the chosen id via .selected_id after run()."""

    def __init__(self, parent, config, title="Choose a model",
                 vision_only=False, current=None, private_only=False,
                 provider=providers.NANOGPT):
        """private_only offers private models alone, and cannot be unticked: it is how
        the Privacy Mode fields are browsed, and anything else there would be refused
        when used. Those are NanoGPT's TEE/ and private/ models, Tinfoil's, and Chutes'
        -TEE ones (PRIVATE_PROVIDERS); one of Tinfoil's or Chutes' is chosen as its
        reference, "Tinfoil::glm-5-3"."""
        super().__init__(title=title, transient_for=parent, modal=True)
        self.config = config
        self.private_only = private_only
        if private_only:
            named, _bare = privacy.reference(current)
            provider = named or providers.NANOGPT
        self.provider = (providers.NANOGPT if provider not in providers.KINDS
                         or (private_only and provider not in PRIVATE_PROVIDERS)
                         else provider)
        self.selected_id = None
        self.models = []                # those offered: not the paused ones
        self._paused = []
        self._current = privacy.reference(current)[1] if private_only else current
        self._sdk_asked = False         # sealed.check() has been asked, by this browser
        self._closed = False
        self.connect("destroy", lambda _w: setattr(self, "_closed", True))

        self.set_default_size(920, 620)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.choose_button = self.add_button("Use this model", Gtk.ResponseType.OK)
        self.choose_button.get_style_context().add_class("suggested-action")
        self.choose_button.set_sensitive(False)

        box = self.get_content_area()
        box.set_spacing(8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.set_margin_top(10)
        box.set_margin_bottom(10)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.provider_combo = Gtk.ComboBoxText()
        self.provider_combo.set_wrap_width(1)
        for kind_id in providers.ORDER:
            if not private_only or kind_id in PRIVATE_PROVIDERS:
                self.provider_combo.append(kind_id, providers.KINDS[kind_id].short)
        self.provider_combo.set_active_id(self.provider)
        self.provider_combo.set_tooltip_text("The provider whose models are listed")
        self.provider_combo.connect("changed", self._on_provider_changed)
        controls.pack_start(self.provider_combo, False, False, 0)

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Search by name, provider or description…")
        self.search.set_hexpand(True)
        self.search.connect("search-changed", lambda _w: self._refilter())
        # From the search box to the list without the mouse: Enter or Down goes to the
        # first model found (or the one chosen, if it is still listed).
        self.search.connect("activate", lambda _w: self._into_list())
        self.search.connect("key-press-event", self._on_search_key)
        controls.pack_start(self.search, True, True, 0)

        self.vision_check = Gtk.CheckButton.new_with_label("Vision only")
        self.vision_check.set_active(vision_only)
        self.vision_check.connect("toggled", lambda _w: self._refilter())
        controls.pack_start(self.vision_check, False, False, 0)

        self.free_check = Gtk.CheckButton.new_with_label("Free only")
        self.free_check.connect("toggled", lambda _w: self._refilter())
        controls.pack_start(self.free_check, False, False, 0)

        self.private_check = Gtk.CheckButton.new_with_label("Private only")
        self.private_check.set_active(private_only)
        self.private_check.set_sensitive(not private_only)
        self.private_check.set_tooltip_text(
            "Models that run in an attested enclave: NanoGPT's TEE/ (attested, replies "
            "signed; partial privacy) and private/ (end-to-end encrypted as well; the "
            "highest), and Chutes' -TEE models (end-to-end encrypted; partial). "
            + levels.PRIVACY_LEVELS
            + ("\nPrivacy Mode can only use these." if private_only else ""))
        self.private_check.connect("toggled", lambda _w: self._refilter())
        controls.pack_start(self.private_check, False, False, 0)

        refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
        refresh.set_tooltip_text("Re-fetch the model list from the provider")
        refresh.connect("clicked", lambda _w: self._load(force=True))
        controls.pack_start(refresh, False, False, 0)
        box.pack_start(controls, False, False, 0)

        self.store = Gtk.ListStore(str, str, str, str, str, str, str)
        self.filtered = self.store.filter_new()
        self.filtered.set_visible_func(self._visible)

        self.tree = Gtk.TreeView(model=self.filtered, headers_visible=True)
        self.tree.set_enable_search(False)       # our own search entry drives filtering
        self.tree.connect("row-activated", self._on_row_activated)
        self.tree.get_selection().connect("changed", self._on_selection_changed)

        for title_text, column, width, expand in (
            ("Model", COL_ID, 340, True),
            ("Privacy", COL_PRIVACY, 150, False),
            ("Price / Mtok", COL_PRICE, 160, False),
            ("Context", COL_CONTEXT, 100, False),
            ("Capabilities", COL_CAPS, 240, False),
        ):
            renderer = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.MIDDLE)
            col = Gtk.TreeViewColumn(title_text, renderer, text=column)
            col.set_resizable(True)
            col.set_min_width(width)
            col.set_expand(expand)
            self.tree.append_column(col)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_hexpand(True)
        scrolled.set_vexpand(True)
        scrolled.get_style_context().add_class("preview-frame")
        scrolled.add(self.tree)
        box.pack_start(scrolled, True, True, 0)

        self.detail = Gtk.Label(label="", xalign=0, wrap=True, max_width_chars=110)
        self.detail.set_lines(3)
        self.detail.set_ellipsize(Pango.EllipsizeMode.END)
        self.detail.get_style_context().add_class("dim-label")
        box.pack_start(self.detail, False, False, 0)

        self.status = Gtk.Label(label="Loading models…", xalign=0)
        # Cut short, and whole in the tooltip: a long error made the dialog that wide.
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.status.connect("notify::label", lambda label, _spec: label.set_tooltip_text(
            label.get_text() or None))
        self.status.get_style_context().add_class("capture-meta")
        box.pack_start(self.status, False, False, 0)

        self.show_all()
        self._load()

    # ---- loading ----------------------------------------------------------

    def _on_provider_changed(self, combo):
        self.provider = combo.get_active_id() or providers.NANOGPT
        self.models, self._paused = [], []
        self.store.clear()
        self._load()

    def _load(self, force=False):
        self.status.set_text("Fetching models…" if force else "Loading models…")
        self.search.set_sensitive(False)
        # Private models are NanoGPT's, Chutes' and Tinfoil's: nothing to tick elsewhere
        # (and all of Tinfoil's are).
        self.private_check.set_visible(self.provider in (providers.NANOGPT,
                                                         providers.CHUTES))
        source = self.provider

        def worker():
            try:
                models, cached = catalogue.fetch(self.config, force=force, provider=source)
            except Exception as e:
                GLib.idle_add(self._on_load_failed, str(e), source)
                return
            GLib.idle_add(self._on_loaded, models, cached, source)
            if cached and source == providers.NANOGPT and \
                    (catalogue.cache_age(source) or 0) > PAUSES_KNOWN_SECONDS:
                try:
                    models, _cached = catalogue.fetch(self.config, force=True,
                                                      provider=source)
                except Exception as e:      # the list shown stands
                    print(f"[models] list not refreshed: {e}")
                else:
                    GLib.idle_add(self._on_refreshed, models, source)

        threading.Thread(target=worker, daemon=True).start()

    def _on_load_failed(self, message, source=None):
        if self._closed or (source is not None and source != self.provider):
            return False                # another provider's list was asked for since
        self.status.set_text(f"Could not load models — {message}")
        self.search.set_sensitive(True)
        return False

    def _on_loaded(self, models, cached, source=None):
        if self._closed or (source is not None and source != self.provider):
            return False
        self._fill(models)
        self.search.set_sensitive(True)
        self.search.grab_focus()
        # A plain OpenAI-shaped list says nothing about images. Filtering on what it
        # does not say would hide every model it has, the right one among them.
        unsaid = (self.vision_check.get_active()
                  and not any(m["vision"] for m in self.models))
        if unsaid:
            self.vision_check.set_active(False)
        self._refilter()
        age = "cached" if cached else "fetched"
        count = len(self.models)
        self.status.set_text(
            f"{count} {'model' if count == 1 else 'models'} ({age}). "
            f"Double-click a row to choose it."
            + (f" {providers.KINDS[self.provider].name} does not say which of its "
               f"models accept images, so all are listed." if unsaid else "")
            + self._paused_note())
        self._select_current()
        return False

    def _on_refreshed(self, models, source):
        """The list again, newer, behind the one being looked through: what is searched
        for, the row selected and the keyboard stay where they are."""
        if self._closed or source != self.provider:
            return False
        selected = self._current_id()
        self._fill(models)
        self._refilter()
        if selected is not None:
            self._select(selected)
        else:
            self._select_current()
        return False

    def _paused_note(self):
        """The paused models, which are not listed, and whether the one set is among
        them; "" when there are none."""
        if not self._paused:
            return ""
        count = len(self._paused)
        ours = catalogue.resolve(self._paused, self._current)
        return (f" {count} paused by {providers.KINDS[self.provider].name} "
                f"{'is' if count == 1 else 'are'} not shown"
                + (f", {ours['id']}, the model set now, among them" if ours else "") + ".")

    def _fill(self, models):
        self.models = catalogue.offering(models)
        self._paused = [m for m in models if m.get("paused")]
        self.store.clear()
        for model in self.models:
            caps = []
            if model["vision"]:
                caps.append("vision")
            if model["reasoning"]:
                caps.append("reasoning")
            if model["tool_calling"]:
                caps.append("tools")
            haystack = " ".join([model["id"], model["name"], model["owned_by"],
                                 model["category"], model["description"],
                                 " ".join(model["aliases"])]).lower()
            self.store.append([
                model["id"],
                catalogue.format_price(model),
                catalogue.format_context(model),
                ", ".join(caps),
                haystack,
                model["description"],
                self._privacy(model["id"]).label()[0],
            ])

    def _select_current(self):
        """Highlight the model already configured, if it is still offered."""
        if not self._current:
            return
        resolved = catalogue.resolve(self.models, self._current)
        self._select(resolved["id"] if resolved else self._current)

    def _select(self, target):
        for row in self.filtered:
            if row[COL_ID] == target:
                self.tree.get_selection().select_iter(row.iter)
                self.tree.scroll_to_cell(row.path, None, True, 0.4, 0.0)
                return

    # ---- filtering --------------------------------------------------------

    def _privacy(self, model_id):
        """`model_id`'s privacy on the provider listed, read from its address
        (levels.privacy_at): the column, the note under the list, and the filter."""
        source = providers.get(self.config, self.provider)
        return levels.privacy_at(model_id, source.chat_url, source.protocol)

    def _visible(self, model, iterator, _data):
        if self.private_check.get_active() and \
                not self._privacy(model[iterator][COL_ID]).private:
            return False
        if self.vision_check.get_active() or self.free_check.get_active():
            model_id = model[iterator][COL_ID]
            entry = next((m for m in self.models if m["id"] == model_id), None)
            if entry is None:
                return False
            if self.vision_check.get_active() and not entry["vision"]:
                return False
            if self.free_check.get_active() and (entry.get("prompt_price") or 0) != 0:
                return False

        terms = self.search.get_text().lower().split()
        if not terms:
            return True
        haystack = model[iterator][COL_HAYSTACK] or ""
        return all(term in haystack for term in terms)

    def _on_search_key(self, _widget, event):
        from gi.repository import Gdk
        if event.keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
            return self._into_list()
        return False

    def _into_list(self):
        """Focus the list, on the model selected or else the first one listed."""
        if len(self.filtered) == 0:
            return False
        model, iterator = self.tree.get_selection().get_selected()
        path = model.get_path(iterator) if iterator is not None else Gtk.TreePath.new_first()
        self.tree.set_cursor(path, None, False)
        self.tree.grab_focus()
        return True

    def _refilter(self):
        self.filtered.refilter()
        if self.models:
            shown = len(self.filtered)
            total = len(self.models)
            self.status.set_text(f"{shown} of {total} {'model' if total == 1 else 'models'} "
                                 f"shown." + self._paused_note())
        self._on_selection_changed(self.tree.get_selection())

    # ---- selection --------------------------------------------------------

    def _current_id(self):
        model, iterator = self.tree.get_selection().get_selected()
        return model[iterator][COL_ID] if iterator else None

    def _on_sdk_known(self):
        if not self._closed:
            self._on_selection_changed(self.tree.get_selection())
        return False                    # one-shot idle callback

    def _on_selection_changed(self, _selection):
        model_id = self._current_id()
        self.choose_button.set_sensitive(model_id is not None)
        if model_id is None:
            self.detail.set_text("")
            return
        entry = next((m for m in self.models if m["id"] == model_id), None)
        if entry is None:
            self.detail.set_text("")
            return
        bits = [entry["description"] or "No description provided."]
        _label, note = self._privacy(model_id).label()
        if note and note not in bits[0]:
            bits.insert(0, note)
        if self._privacy(model_id).service in (levels.NANOGPT_PRIVATE, levels.TINFOIL):
            answer = sealed.known()
            if answer is None and not self._sdk_asked:
                # Slow to find out, the first time: asked on a thread, and this is
                # shown again when it is known.
                self._sdk_asked = True
                sealed.check(lambda _answer: GLib.idle_add(self._on_sdk_known))
            elif answer is not None and not answer[0]:
                bits.insert(0, sealed.INSTALL_HINT)
        if entry["aliases"]:
            bits.append(f"Also known as: {', '.join(entry['aliases'][:4])}")
        self.detail.set_text("  ".join(bits))

    def _on_row_activated(self, _tree, _path, _column):
        self.selected_id = self._current_id()
        if self.selected_id:
            self.response(Gtk.ResponseType.OK)

    def run(self):
        response = super().run()
        if response == Gtk.ResponseType.OK:
            self.selected_id = self.selected_id or self._current_id()
            if self.private_only and self.selected_id and \
                    self.provider in (providers.TINFOIL, providers.CHUTES):
                # Privacy Mode's models are named with the service that seals them.
                self.selected_id = f"{providers.KINDS[self.provider].name}::" \
                                   f"{self.selected_id}"
        else:
            self.selected_id = None
        return response
