"""Review and settings dialogs.

One review dialog for a capture and one for clipboard text, each with an optional prompt:
confirming what is sent and asking a question about it differ only in that.

The capture dialog shows exactly what will be sent - the post-processing dimensions
and the PNG payload size - so a bad capture is obvious before it costs a request.
"""

import os
from urllib.parse import urlparse

from .. import gtkcompat  # noqa: F401  (pins GI versions)
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

from .. import (errors, imaging, levels, llm as llm_module, netguard,
                privacy as privacy_module, providers, proxy as proxy_module, recentguard,
                sealed, websearch)
from ..vendored import location as vendored_location
from . import keys
from .model_browser import ModelBrowser

# A dictionary dragged within Settings > Reference's list, by its handle.
_DICTIONARY_TARGET = Gtk.TargetEntry.new("application/x-da-assistant-dictionary",
                                         Gtk.TargetFlags.SAME_APP, 0)
_DRAG_ICON = "list-drag-handle-symbolic"


def web_search_toggle(config, default=None):
    """A 'Search the web' check button seeded from the saved default.

    `default` lets an operation override that seed. Translation passes False: the model
    translates from the text it was given, so a search adds cost and latency for nothing.
    The user can still tick it, and follow-ups in the chat window are unaffected.

    Lives on the compose dialogs because that is the only point at which the user can
    still influence the FIRST request - the chat window's own toggle only takes effect
    from the follow-up onwards, since the first message is already in flight by the time
    that window appears.
    """
    button = Gtk.CheckButton.new_with_label("Search the web")
    button.set_active(bool(getattr(config, "web_search_enabled", False))
                      if default is None else bool(default))
    button.set_tooltip_text("Look things up online before answering this request")
    # Off and greyed in Privacy Mode: ReviewRoute.set_route. The query is made from what
    # is being sent, and would go to a search provider in the clear; LLMClient never
    # searches for a private request either way.
    return button


def privacy_note(privacy, planned=None):
    """The compose dialogs' statement that this request is private, or None.

    Shown before anything is sent, because that is the moment it matters: the capture or
    the clipboard text is on screen and about to go somewhere. `planned` is the models
    the request's plan names, when it has one: those are where it goes - the premium
    model once the premium option is ticked, and not the vision model for a question a
    private model that sees answers itself - rather than the ones its session began with.
    """
    if privacy is None:
        return None
    chosen = list(dict.fromkeys(str(m) for m in planned)) if planned else privacy.models()
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    box.get_style_context().add_class("privacy-compose")
    icon = Gtk.Image.new_from_icon_name("channel-secure-symbolic",
                                        Gtk.IconSize.LARGE_TOOLBAR)
    box.pack_start(icon, False, False, 0)
    models = []
    for model in chosen:
        role = privacy.role(model)
        how = privacy_module.describe(model)[0] or "TEE"
        models.append(f"<b>{GLib.markup_escape_text(model)}</b> ({role}; {how})")
    sealed_all = all(privacy_module.kind_of(m) == privacy_module.E2EE for m in chosen)
    label = Gtk.Label(xalign=0, wrap=True, max_width_chars=90)
    label.set_markup(
        f"<b>{'🔐' if sealed_all else '🔒'} "
        f"Privacy Mode</b> — this goes only to "
        + " and ".join(models)
        + ", each attested before anything is sent to it. Web search is off, and the "
          "conversation stays private until it is closed.")
    box.pack_start(label, True, True, 0)
    return box


def _show_capture(view, image, max_w=1400, max_h=900):
    """Put the capture in `view` at its own size in device pixels, as ScreenshotViewer
    does: a plain pixbuf is drawn one pixel per logical pixel, so on a scale-2 screen the
    preview of a capture was twice its size and blurred. Shrunk to fit max_w x max_h
    logical pixels."""
    scale = max(1, view.get_scale_factor())
    pixbuf = _scaled_pixbuf(image, max_w * scale, max_h * scale)
    view.set_from_surface(Gdk.cairo_surface_create_from_pixbuf(pixbuf, scale, None))


def _scaled_pixbuf(image, max_w, max_h):
    from ..capture.selector import pil_to_pixbuf
    pixbuf = pil_to_pixbuf(image)
    w, h = pixbuf.get_width(), pixbuf.get_height()
    if w <= max_w and h <= max_h:
        return pixbuf
    scale = min(max_w / w, max_h / h)
    return pixbuf.scale_simple(max(1, int(w * scale)), max(1, int(h * scale)),
                               GdkPixbuf.InterpType.BILINEAR)


def plan_markup(config, plan, privacy=None, web_search=False):
    """"Models: glm-ocr on Ollama reads the text, then deepseek-v4 translates it." -
    which models a request goes to, and for what, said where it is composed. The
    provider is named where it is not NanoGPT, as in the chat window's model menu. With
    web search ticked, where the search query goes as well: that is data leaving too."""
    def named(model):
        provider = providers.provider_id(config, model)
        where = ("" if privacy or provider == providers.NANOGPT
                 else f" on {providers.KINDS[provider].short}")
        return f"<b>{GLib.markup_escape_text(str(model))}</b>{GLib.markup_escape_text(where)}"

    text = "Models: " + ", then ".join(
        f"{named(model)} {GLib.markup_escape_text(job)}" for model, job in plan) + "."
    if web_search and not privacy:
        if getattr(config, "web_search_craft_query", True):
            text += (f" Web search: {named(providers.role_model(config, 'text'))} writes a "
                     f"search query from it, and NanoGPT runs the search.")
        else:
            text += " Web search: a query made from it goes to NanoGPT, which runs it."
    return text


class ReviewRoute:
    """Where a review dialog's request will go, said on the dialog and kept up to date.

    The header's subtitle, the Send button, the Privacy Mode note, the web search box and
    the line naming the models all say the same thing, and set_route changes them
    together: the app calls it when Privacy Mode, the premium option or the settings
    change while the dialog is open, so it never shows a destination the request has
    stopped going to. `refused` is why nothing can be sent at all - Privacy Mode on and
    not able to be honoured - and holds Send until that changes.
    """

    # Offered in "Translate into", the default language first; any other can be typed.
    LANGUAGES = ("English", "Chinese (Simplified)", "Chinese (Traditional)", "Spanish",
                 "French", "German", "Japanese", "Korean", "Portuguese", "Russian",
                 "Italian", "Arabic", "Hindi", "Dutch", "Polish", "Turkish", "Ukrainian",
                 "Vietnamese", "Indonesian", "Thai", "Greek", "Hebrew", "Swedish", "Czech")

    def _language_box(self, language):
        """"Translate into", for this request alone: the setting is where it starts,
        and is not changed by it."""
        self._default_language = self._chosen_language = language
        self.language_combo = combo = Gtk.ComboBoxText.new_with_entry()
        for name in (language,) + tuple(n for n in self.LANGUAGES if n != language):
            combo.append_text(name)
        combo.set_active(0)
        # Kept as it changes: Send destroys the dialog before the request is made.
        combo.get_child().connect("changed", lambda entry: setattr(
            self, "_chosen_language", entry.get_text().strip()))
        combo.get_child().set_width_chars(16)
        combo.set_tooltip_text("The language to translate into, for this request: your "
                               "default is set in Settings > General")
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.pack_start(Gtk.Label(label="Translate into"), False, False, 0)
        box.pack_start(combo, False, False, 0)
        return box

    def target_language(self):
        """The language chosen for this request, or the default."""
        return (getattr(self, "_chosen_language", None)
                or getattr(self, "_default_language", None))

    def _build_route(self, header, config, web_search_default, offer_search=True):
        """`offer_search` False: no search box at all, for a request with nothing to
        search for (OCR's transcription); follow-ups have the chat window's."""
        self.header = header
        self.config = config
        self.privacy_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.plan = Gtk.Label(xalign=0, wrap=True, max_width_chars=110)
        self.plan.get_style_context().add_class("capture-meta")
        self.plan.set_no_show_all(True)
        self.search_check = web_search_toggle(config, web_search_default)
        self._offer_search = offer_search
        if not offer_search:
            self.search_check.set_active(False)
            self.search_check.set_no_show_all(True)
        self._search_wanted = self.search_check.get_active()
        self.search_check.connect("toggled", self._on_search_toggled)

    def _on_search_toggled(self, button):
        if button.get_sensitive():
            self._search_wanted = button.get_active()
        self._show_plan()

    def set_route(self, privacy, plan, refused=None):
        self.route_privacy, self.route_plan, self.route_refused = privacy, plan, refused
        self.header.set_subtitle(
            "Nothing can be sent" if refused else
            "Review before sending privately" if privacy else "Review before sending")
        self.send.set_label("_Send privately" if privacy else "_Send")
        self.send.set_sensitive(not refused)

        for child in self.privacy_slot.get_children():
            self.privacy_slot.remove(child)
        note = refused_note(refused) if refused else privacy_note(
            privacy, self._planned_models())
        if note is not None:
            self.privacy_slot.pack_start(note, False, False, 0)
            note.show_all()

        # Private, not to be sent, or no search able to run (switched off in Settings,
        # or no NanoGPT key): no search, whatever was ticked - not ticked, planned or
        # read for, only to be skipped at Send. Back to ordinary, the box is as the
        # user last left it.
        cannot = None if (privacy or refused) else websearch.unavailable(self.config)
        closed = bool(privacy or refused or cannot or not self._offer_search)
        self.search_check.set_sensitive(not closed)
        self.search_check.set_active(False if closed else self._search_wanted)
        self.search_check.set_tooltip_text(
            "Off in Privacy Mode: the search query would carry your text outside the "
            "attested enclave" if privacy or refused else
            cannot or "Look things up online before answering this request")
        self._show_plan()

    def _planned_models(self):
        """The models the plan names, as it stands: for the privacy note. A private
        request never searches, so a plan that turns on the search box is read
        unticked."""
        plan = getattr(self, "route_plan", None)
        if callable(plan):
            plan = plan(False)
        return [model for model, _job in plan or []]

    def _show_plan(self):
        plan = getattr(self, "route_plan", None)
        privacy = getattr(self, "route_privacy", None)
        web_search = self.search_check.get_active()
        if callable(plan):
            plan = plan(web_search)         # a route that turns on the search box
        if not plan:
            self.plan.hide()
            return
        self.plan.set_markup(plan_markup(self.config, plan, privacy, web_search))
        self.plan.set_tooltip_text(
            "The models under Settings > Privacy, in Privacy Mode." if privacy else
            "Chosen in Settings > General. In the conversation that follows, the model "
            "button in its header can send any message to another.")
        self.plan.show()


def use_saved_key_there(parent, name, saved_for, going_to):
    """Ask whether the API key kept for `name` - saved for the origin `saved_for` - is to
    go to the address it has been changed to, `going_to`: True only for Yes. No is the
    default, and what Escape and closing the dialog answer; then the key is not sent
    there (config.Config.key_withheld), and the message that refuses a request says how
    to send it. Asked when Settings is saved (Assistant._ask_keys_follow)."""
    host = (urlparse(going_to).hostname or going_to) if going_to else "the new address"
    dialog = Gtk.MessageDialog(transient_for=parent if isinstance(parent, Gtk.Window)
                               else None, modal=True, destroy_with_parent=True,
                               message_type=Gtk.MessageType.QUESTION,
                               text=f"Use the saved key with {host}?")
    dialog.format_secondary_text(
        f"The {name} API key was saved for {saved_for or 'another address'}, and "
        f"{name}'s address is now {going_to or 'another'}. With Yes the key is sent there, "
        f"and whoever runs that server can use it. With No it is not sent there - nor "
        f"anything that needs it - until you say so here or enter that address's own "
        f"key.")
    no = dialog.add_button("_No", Gtk.ResponseType.NO)
    dialog.add_button("_Yes", Gtk.ResponseType.YES)
    dialog.set_default_response(Gtk.ResponseType.NO)
    dialog.set_focus(no)
    try:
        return dialog.run() == Gtk.ResponseType.YES
    finally:
        dialog.destroy()


def send_in_the_clear(parent, entries, after_no):
    """Ask whether the secrets in `entries` - (what, address, secret), as
    Config.keys_in_the_clear gives them - may go over plain http to another machine on
    the local network: True only for Yes. No is the default, and what Escape and closing
    the dialog answer. `after_no`: what No does. The secrets themselves are never shown,
    nor a password written into an address (netguard.shown)."""
    one = len(entries) == 1
    listed = "\n".join(f"•  {what}: {netguard.shown(address)}"
                       for what, address, _secret in entries)
    dialog = Gtk.MessageDialog(transient_for=parent if isinstance(parent, Gtk.Window)
                               else None, modal=True, destroy_with_parent=True,
                               message_type=Gtk.MessageType.WARNING,
                               text="Send the key unencrypted?" if one
                               else "Send these unencrypted?")
    dialog.format_secondary_text(
        f"{'This goes' if one else 'These go'} over plain http, which is not encrypted, "
        f"to another machine on your network:\n\n{listed}\n\nAnyone on that network "
        f"can read {'it' if one else 'them'} on the way, a café's or a hotel's Wi-Fi "
        f"included. (Sent to this machine itself, localhost or 127.0.0.1, nothing leaves "
        f"it.) Send {'it' if one else 'them'} unencrypted? {after_no}")
    no = dialog.add_button("_No", Gtk.ResponseType.NO)
    dialog.add_button("_Yes", Gtk.ResponseType.YES)
    dialog.set_default_response(Gtk.ResponseType.NO)
    dialog.set_focus(no)
    try:
        return dialog.run() == Gtk.ResponseType.YES
    finally:
        dialog.destroy()


def held_back_words(config, key):
    """What Settings > Providers says of `key` while it is held back from the place its
    address names now (Config.key_withheld), or None when it is not."""
    from ..config import KEYED
    if not config.key_withheld(key):
        return None
    saved_for = config.key_saved_for(key)
    going_to = netguard.origin(config.key_address(key))
    host = urlparse(going_to).hostname or going_to or "the new address"
    said_no = (" You said No to sending it there." if going_to
               and config.key_declined_for(key) == going_to else "")
    return (f"The saved {KEYED[key].name} key is for {saved_for or 'another address'}, "
            f"not sent to {going_to or 'its address now'}.{said_no} To use a key at "
            f"{host}, enter it in its API key field, or ask again.")


def characters(count):
    """A text's length, as the compose dialogs show it: "1 character", "12 characters"."""
    return f"{count} {'character' if count == 1 else 'characters'}"


def refused_note(reason):
    """The compose dialogs' statement that nothing will be sent, and why."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    context = box.get_style_context()
    context.add_class("privacy-compose")
    context.add_class("bad")
    box.pack_start(Gtk.Image.new_from_icon_name("dialog-warning-symbolic",
                                                Gtk.IconSize.LARGE_TOOLBAR), False, False, 0)
    label = Gtk.Label(xalign=0, wrap=True, max_width_chars=90)
    label.set_text(reason)
    box.pack_start(label, True, True, 0)
    return box


class CaptureReviewDialog(ReviewRoute, Gtk.Window):
    """Preview a capture, optionally ask a question about it, then send.

    on_confirm(image, image_base64, info, prompt_or_None, web_search_bool)
    on_recrop(image) - optional; lets the user re-select from the same capture without
    taking a new screenshot.

    Black out... paints over parts of the capture (ui/redact.py). The blacked-out image
    replaces the capture outright: it is what is sent, what the chat window shows and
    saves, and what a re-crop starts from.
    """

    def __init__(self, image, operation, config, on_confirm,
                 ask_prompt=False, on_recrop=None, prompt_label="Your question",
                 web_search_default=None, privacy=None, plan=None, language=None,
                 prompt_default=None, offer_search=True):
        """`plan` is [(model, what it does)], in order (Assistant._capture_plan), so the
        models are known before anything goes; set_route keeps it current. It may be a
        function of whether the search box is ticked, called again as it is.

        on_recrop(image, state) is given the review as it stands - {"prompt",
        "web_search", "language"} - for the dialog made after the crop to start from:
        the question typed, the search ticked and the language chosen are not lost."""
        super().__init__(title=operation)
        self.image = image
        self.config = config
        self.on_confirm = on_confirm
        self.on_recrop = on_recrop
        self._done = False
        self._blacked_out = 0

        # Prepare once, here, so the dialog can report the true payload and the caller
        # does not repeat the work.
        self.image_base64, self.info = imaging.prepare_for_vision(image, config)

        self.set_default_size(880, 720)
        self.set_position(Gtk.WindowPosition.CENTER)

        header = Gtk.HeaderBar(show_close_button=True, title=operation)
        self.set_titlebar(header)
        self._build_route(header, config, web_search_default, offer_search)

        cancel = Gtk.Button.new_with_label("Cancel")
        cancel.connect("clicked", lambda _w: self.destroy())
        header.pack_start(cancel)

        if on_recrop is not None:
            recrop = Gtk.Button.new_with_mnemonic("_Re-crop")
            recrop.set_tooltip_text("Choose a different area of this same capture")
            recrop.connect("clicked", self._on_recrop)
            header.pack_start(recrop)

        self.redact_button = Gtk.Button.new_with_mnemonic("_Black out…")
        self.redact_button.set_tooltip_text(
            "Paint over anything that should not be sent - names, addresses, keys")
        self.redact_button.connect("clicked", lambda _w: self._on_redact())
        header.pack_start(self.redact_button)

        # Alt+S, as well as Enter in the question box and Ctrl+Enter anywhere.
        self.send = Gtk.Button.new_with_mnemonic("_Send")
        self.send.get_style_context().add_class("suggested-action")
        self.send.connect("clicked", lambda _w: self._confirm())
        header.pack_end(self.send)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(14)
        box.set_margin_end(14)
        box.set_margin_top(12)
        box.set_margin_bottom(14)
        self.add(box)
        box.pack_start(self.privacy_slot, False, False, 0)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.get_style_context().add_class("preview-frame")
        scrolled.set_hexpand(True)
        scrolled.set_vexpand(True)
        self.preview = preview = Gtk.Image()
        _show_capture(preview, image)
        # Moved to a screen of another scale, drawn again for it.
        preview.connect("notify::scale-factor",
                        lambda view, _spec: _show_capture(view, self.image))
        preview.set_margin_top(6)
        preview.set_margin_bottom(6)
        scrolled.add(preview)
        box.pack_start(scrolled, True, True, 0)

        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.meta = meta = Gtk.Label(label=imaging.describe(self.info), xalign=0)
        meta.get_style_context().add_class("capture-meta")
        meta_row.pack_start(meta, False, False, 0)
        meta_row.pack_start(Gtk.Box(), True, True, 0)
        if language:
            meta_row.pack_start(self._language_box(language), False, False, 0)
        meta_row.pack_start(self.search_check, False, False, 0)
        box.pack_start(meta_row, False, False, 0)
        box.pack_start(self.plan, False, False, 0)

        self.prompt_view = None
        if ask_prompt:
            label = Gtk.Label(label=prompt_label, xalign=0)
            label.get_style_context().add_class("dim-label")
            box.pack_start(label, False, False, 0)

            frame = Gtk.ScrolledWindow()
            frame.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            frame.set_min_content_height(64)
            frame.set_max_content_height(140)
            frame.get_style_context().add_class("preview-frame")
            self.prompt_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD)
            self.prompt_view.set_margin_start(8)
            self.prompt_view.set_margin_end(8)
            self.prompt_view.set_margin_top(6)
            self.prompt_view.set_margin_bottom(6)
            self.prompt_view.connect("key-press-event", self._on_key)
            if prompt_default:
                # One of the user's own actions: its prompt, ready to send or change.
                self.prompt_view.get_buffer().set_text(prompt_default)
            frame.add(self.prompt_view)
            box.pack_start(frame, False, False, 0)

        self.set_route(privacy, plan)
        self.connect("key-press-event", self._on_window_key)
        self.show_all()
        self.present()
        (self.prompt_view or self.send).grab_focus()

    def _prompt_text(self):
        if self.prompt_view is None:
            return None
        buf = self.prompt_view.get_buffer()
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()

    def _on_key(self, widget, event):
        if event.keyval in keys.ENTER and \
                not (event.state & Gdk.ModifierType.SHIFT_MASK):
            if keys.input_method_takes(widget, event):
                return True         # a candidate committed, not the question sent
            self._confirm()
            return True
        return False

    def _on_window_key(self, _widget, event):
        if keys.control_enter(event):
            self._confirm()
            return True
        if event.keyval == Gdk.KEY_Escape:
            if keys.input_method_takes(self.get_focus(), event):
                return True         # what was being composed abandoned, not the dialog
            self.destroy()
            return True
        return False

    def _on_redact(self):
        from .redact import RedactDialog
        if self._done:
            return
        self.redact_button.set_sensitive(False)

        def done(image, boxes):
            if self._done or not self.get_realized():
                return
            self.redact_button.set_sensitive(True)
            if image is None or not boxes:
                return
            self.image = image
            self._blacked_out += len(boxes)
            self.image_base64, self.info = imaging.prepare_for_vision(image, self.config)
            _show_capture(self.preview, image)
            self.meta.set_text(f"{imaging.describe(self.info)} · {self._blacked_out} "
                               f"area{'s' if self._blacked_out != 1 else ''} blacked out")

        RedactDialog(self, self.image, done, apply_label="Apply")

    def _on_recrop(self, _widget):
        if self._done:
            return
        self._done = True
        image = self.image
        state = {"prompt": self._prompt_text(), "web_search": self._search_wanted,
                 "language": self.target_language()}
        self.destroy()
        self.on_recrop(image, state)

    def _confirm(self):
        if self._done:
            return
        prompt = self._prompt_text()
        if self.prompt_view is not None and not prompt:
            self.prompt_view.grab_focus()
            return
        self._done = True
        web_search = self.search_check.get_active()
        if self.config is not None and getattr(self.config, "debug_save_captures", False):
            # What is sent, as it is sent: blacked out where it was, and never a capture
            # that was cancelled or re-cropped away.
            try:
                self.info["debug_path"] = imaging.save_sent_copy(self.image_base64)
            except OSError as e:
                print(f"[capture] could not keep a copy of the image sent: {e}")
        self.destroy()
        self.on_confirm(self.image, self.image_base64, self.info, prompt, web_search)


class TextReviewDialog(ReviewRoute, Gtk.Window):
    """Review/edit text, optionally ask a question about it, then send.

    on_confirm(text, prompt_or_None, web_search_bool)
    `plan`: as CaptureReviewDialog's - which models the text goes to, and for what.
    """

    def __init__(self, text, operation, on_confirm, ask_prompt=False,
                 prompt_label="Your question", config=None, web_search_default=None,
                 privacy=None, plan=None, language=None):
        super().__init__(title=operation)
        self.on_confirm = on_confirm
        self._done = False

        self.set_default_size(760, 600)
        self.set_position(Gtk.WindowPosition.CENTER)

        header = Gtk.HeaderBar(show_close_button=True, title=operation)
        self.set_titlebar(header)
        self._build_route(header, config, web_search_default)

        cancel = Gtk.Button.new_with_label("Cancel")
        cancel.connect("clicked", lambda _w: self.destroy())
        header.pack_start(cancel)

        # Alt+S, as well as Enter in the question box and Ctrl+Enter anywhere.
        self.send = Gtk.Button.new_with_mnemonic("_Send")
        self.send.get_style_context().add_class("suggested-action")
        self.send.connect("clicked", lambda _w: self._confirm())
        header.pack_end(self.send)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(14)
        box.set_margin_end(14)
        box.set_margin_top(12)
        box.set_margin_bottom(14)
        self.add(box)
        box.pack_start(self.privacy_slot, False, False, 0)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.get_style_context().add_class("preview-frame")
        scrolled.set_hexpand(True)
        scrolled.set_vexpand(True)
        self.textview = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD)
        self.textview.set_margin_start(8)
        self.textview.set_margin_end(8)
        self.textview.set_margin_top(6)
        self.textview.set_margin_bottom(6)
        self.textview.get_buffer().set_text(text or "")
        scrolled.add(self.textview)
        box.pack_start(scrolled, True, True, 0)

        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        counter = Gtk.Label(label=characters(len(text or "")), xalign=0)
        counter.get_style_context().add_class("capture-meta")
        meta_row.pack_start(counter, False, False, 0)
        meta_row.pack_start(Gtk.Box(), True, True, 0)
        if language:
            meta_row.pack_start(self._language_box(language), False, False, 0)
        meta_row.pack_start(self.search_check, False, False, 0)
        box.pack_start(meta_row, False, False, 0)
        box.pack_start(self.plan, False, False, 0)
        self.textview.get_buffer().connect(
            "changed", lambda b: counter.set_text(characters(b.get_char_count())))

        self.prompt_view = None
        if ask_prompt:
            label = Gtk.Label(label=prompt_label, xalign=0)
            label.get_style_context().add_class("dim-label")
            box.pack_start(label, False, False, 0)

            frame = Gtk.ScrolledWindow()
            frame.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            frame.set_min_content_height(64)
            frame.set_max_content_height(140)
            frame.get_style_context().add_class("preview-frame")
            self.prompt_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD)
            self.prompt_view.set_margin_start(8)
            self.prompt_view.set_margin_end(8)
            self.prompt_view.set_margin_top(6)
            self.prompt_view.set_margin_bottom(6)
            self.prompt_view.connect("key-press-event", self._on_key)
            frame.add(self.prompt_view)
            box.pack_start(frame, False, False, 0)

        self.set_route(privacy, plan)
        self.connect("key-press-event", self._on_window_key)
        self.show_all()
        self.present()
        (self.prompt_view or self.textview).grab_focus()

    def _on_key(self, widget, event):
        if event.keyval in keys.ENTER and \
                not (event.state & Gdk.ModifierType.SHIFT_MASK):
            if keys.input_method_takes(widget, event):
                return True         # a candidate committed, not the question sent
            self._confirm()
            return True
        return False

    def _on_window_key(self, _widget, event):
        if keys.control_enter(event):
            self._confirm()
            return True
        if event.keyval == Gdk.KEY_Escape:
            if keys.input_method_takes(self.get_focus(), event):
                return True         # what was being composed abandoned, not the dialog
            self.destroy()
            return True
        return False

    def _confirm(self):
        if self._done:
            return
        buf = self.textview.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()
        if not text:
            return
        prompt = None
        if self.prompt_view is not None:
            pbuf = self.prompt_view.get_buffer()
            prompt = pbuf.get_text(pbuf.get_start_iter(), pbuf.get_end_iter(), False).strip()
            if not prompt:
                self.prompt_view.grab_focus()
                return
        self._done = True
        web_search = self.search_check.get_active()
        self.destroy()
        self.on_confirm(text, prompt, web_search)


class SettingsDialog(Gtk.Dialog):
    TEXT_FIELDS = [
        ("default_language", "Target language", "Used for translation and replies"),
    ]
    # (config key, label, must accept images, the setting naming its provider)
    MODEL_FIELDS = [
        ("text_model", "Text model", False, "text_provider"),
        ("premium_text_model", "Premium text model", False, "premium_text_provider"),
        ("vision_model", "Vision model (OCR)", True, "vision_provider"),
    ]

    # (config key, label, must accept images) - browsed among TEE models only.
    PRIVATE_FIELDS = [
        ("private_text_model", "Private text model", False),
        ("private_premium_model", "Private premium model", False),
        ("private_vision_model", "Private vision model", True),
    ]

    SEARCH_OPTION_LABELS = {
        ("web_search_context_size", "low"): "low — 3 results",
        ("web_search_context_size", "medium"): "medium — 5 results",
        ("web_search_context_size", "high"): "high — 8 results",
    }

    MODEL_TOOLTIPS = {
        "text_model": ("Answers clipboard operations, translations and follow-ups - and "
                       "questions about an image: with the image itself if it accepts "
                       "images, otherwise from the vision model's reading of it."),
        "vision_model": ("Reads images: OCR, stage one of Translate image selection, and "
                         "the transcription and description a text model that cannot "
                         "see images answers from. Wants a cheap, literal reader."),
    }

    def __init__(self, parent, config, client, encyclopedia=None, notify=None,
                 hotkeys=None):
        super().__init__(title="Settings", transient_for=parent, modal=True)
        self.config = config
        # The running HotkeyManager, for Settings > Shortcuts to say how keys are bound
        # here and which could not be.
        self.hotkeys = hotkeys
        self.client = client
        # The app's own encyclopedia, so that an import started here replaces the one
        # every window is reading, and `notify` says when it is done - it can take a
        # minute, and Settings may well be closed by then.
        self.encyclopedia = encyclopedia
        self.notify = notify or (lambda message, urgency="low": None)
        self._closed = False
        self.connect("destroy", lambda _w: setattr(self, "_closed", True))
        # What was answered in this dialog about a saved key whose address now names
        # another place: (key, origin) -> True to send it there. Kept for the dialog's
        # life, by Test connection, a model list, Check attestation, Ask again... and
        # Save alike, and saved with it (Assistant._ask_keys_follow).
        self.key_answers = {}
        # The secrets set to go over plain http to another machine as Settings opened,
        # as (name, what, address, secret): those confirmed for it (Config.key_in_clear)
        # are sent; the rest are held back until confirmed (nothing is taken as
        # confirmed: the author, Nov 14 2026), listed under Keys held back with
        # Confirm.... Save asks about neither again; a Test connection, a model list or
        # Check attestation, which send at once, ask about one held back. And those said
        # Yes to since (_may_send_plain), which Save records (values()).
        self._plain_at_open = config.secrets_in_the_clear()
        self._plain_confirmed = [entry for entry in self._plain_at_open
                                 if config.clear_agreed(entry[0], entry[2])]
        self._plain_allowed = []
        self.set_default_size(680, -1)
        self.add_button("_Cancel", Gtk.ResponseType.CANCEL)
        self.save_button = save = self.add_button("_Save", Gtk.ResponseType.OK)
        save.get_style_context().add_class("suggested-action")

        content = self.get_content_area()
        content.set_spacing(10)
        content.set_margin_start(16)
        content.set_margin_end(16)
        content.set_margin_top(12)
        content.set_margin_bottom(12)

        # Settings fits a window half a 1280 px screen wide - a tiling compositor's half
        # tile (Hyprland) - and a screen 800 px high, with nothing cut off: its tabs
        # scroll rather than set its width, and each page scrolls across and down rather
        # than make the dialog as large as its widest row and its tallest page. Up to
        # 4.4.0 its least width was the Reference page's, some 875 px, and the window's
        # right edge was cut off in a half tile; its least height, the tallest page's
        # (846 px under GNOME's theme), put Save and Cancel half off the bottom of an
        # 800 px screen.
        notebook = self.notebook = Gtk.Notebook()
        notebook.set_scrollable(True)
        content.pack_start(notebook, True, True, 0)
        notebook.append_page(self._roomy(self._build_general()), Gtk.Label(label="General"))
        notebook.append_page(self._roomy(self._build_providers()),
                             Gtk.Label(label="Providers"))
        # Scrolled too since the note under "Name the provider behind each TEE reply"
        # made it the tallest page, and the dialog taller with it.
        notebook.append_page(self._scrolled(self._build_privacy()),
                             Gtk.Label(label="Privacy"))
        notebook.append_page(self._roomy(self._build_search()), Gtk.Label(label="Web search"))
        notebook.append_page(self._roomy(self._build_reference()),
                             Gtk.Label(label="Reference"))
        from .notesnook_page import NotesnookPage
        self.notesnook_page = NotesnookPage(config, self._combo, self._label)
        notebook.append_page(self._roomy(self.notesnook_page), Gtk.Label(label="Notesnook"))
        from .shortcuts import ShortcutsPage
        notebook.append_page(self._scrolled(self._build_actions()),
                             Gtk.Label(label="Actions"))
        self.shortcuts_page = ShortcutsPage(config, hotkeys)
        notebook.append_page(self._roomy(self.shortcuts_page), Gtk.Label(label="Shortcuts"))
        notebook.append_page(self._roomy(self._build_advanced()), Gtk.Label(label="Advanced"))

        # Not a warning to click through: an address that would send a key in the
        # clear is refused, here and again wherever a request is made (netguard.py).
        # Under the pages, since the General page's choice of provider and the
        # Providers page's address can each be what is wrong.
        self.url_warning = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        self.url_warning.get_style_context().add_class("warning-text")
        self.url_warning.set_no_show_all(True)
        content.pack_start(self.url_warning, False, False, 0)
        # Why Save is held, when the reason is on a page other than the one open - or
        # is a check still being made - beside the button, not only where it arose.
        self.save_held = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        self.save_held.get_style_context().add_class("dim-label")
        self.save_held.set_no_show_all(True)
        content.pack_start(self.save_held, False, False, 0)

        # Save asks first, where it must: before a key goes unencrypted, and about a
        # saved key whose address was moved (_on_response).
        self.connect("response", self._on_response)
        # Opened as large as its pages would have it, as before, but never larger than
        # the work area of the screen it opens on: only its least size went.
        content.show_all()
        width = max(680, self.get_preferred_width()[1])
        height = self.get_preferred_height()[1]
        room = self._room(parent)
        if room is not None:
            width, height = min(width, room[0]), min(height, room[1])
        self.set_default_size(width, height)
        self.show_all()
        self._sync_url_warning()
        self._sync_search_sensitivity()
        self._sync_privacy()

    # ---- what a key is sent to ---------------------------------------------------

    def _ask_moved_keys(self, staged, saving=False):
        """Each saved key whose address, as typed, names another place than it was
        saved for (key_withheld), the key itself left as it was: whether to send it
        there (use_saved_key_there, No the default), every answer kept for the dialog
        (key_answers); a Yes takes it there in `staged`. Asked even about a place said
        No to at an earlier Save, unless `saving`: a Test connection, a model list or
        Check attestation sends the key now, and nothing else would say why it was not
        sent; at Save a No once said is not asked again (Config.key_declined)."""
        from ..config import KEYED, SECRETS
        for key in SECRETS:
            kept = getattr(self.config, key, "") or ""
            if not kept or (getattr(staged, key, "") or "") != kept \
                    or not staged.key_withheld(key):
                continue
            going_to = netguard.origin(staged.key_address(key))
            answer = self.key_answers.get((key, going_to))
            if answer is None:
                if saving and self.config.key_declined_for(key) == going_to:
                    continue
                answer = use_saved_key_there(self, KEYED[key].name,
                                             staged.key_saved_for(key), going_to)
                self.key_answers[(key, going_to)] = answer
            if answer:
                staged.key_origins = dict(staged.key_origins or {}, **{key: going_to})

    @staticmethod
    def _same_secret(entry, other):
        """The same secret to the same scheme, host and port."""
        return entry[3] == other[3] and \
            netguard.origin(entry[2]) == netguard.origin(other[2])

    def _may_send_plain(self, staged, after_no, held_too=False):
        """Before `staged` sends a secret over plain http to another machine on the
        local network (Config.keys_in_the_clear), where anyone on it can read it: asked
        first, every such secret at once, No the default (send_in_the_clear). Not one
        confirmed for it, nor one said Yes to in this dialog, nor (unless `held_too`) one
        set to go there as Settings opened: held back, listed with Confirm..., and Save
        does not ask about it again. True unless No."""
        known = self._plain_confirmed + self._plain_allowed
        if not held_too:
            known = known + self._plain_at_open
        new = []
        for entry in staged.secrets_in_the_clear():
            if not any(self._same_secret(entry, other) for other in known + new):
                new.append(entry)
        if not new:
            return True
        if not send_in_the_clear(self, [entry[1:] for entry in new], after_no):
            return False
        self._plain_allowed += new
        return True

    def _cleared(self, staged):
        """Config.key_in_clear as Save records it from `staged`: each secret confirmed
        for plain http to its address, or said Yes to here, and none for one typed anew."""
        agreed = dict(self.config.key_in_clear) \
            if isinstance(self.config.key_in_clear, dict) else {}
        for entry in staged.secrets_in_the_clear():
            name, _what, address, _secret = entry
            if any(self._same_secret(entry, other) for other in self._plain_allowed):
                agreed[name] = netguard.origin(address)
            elif not any(self._same_secret(entry, other) for other in self._plain_confirmed):
                agreed.pop(name, None)
        return agreed

    def _ready_to_send(self, staged):
        """`staged`, the settings as typed, asked about as Save would ask before a Test
        connection, a model list or Check attestation sends them (_ask_moved_keys,
        _may_send_plain, one held back included); None when nothing is to be sent."""
        self._ask_moved_keys(staged)
        if not self._may_send_plain(staged, "No sends nothing.", held_too=True):
            return None
        staged.key_in_clear = self._cleared(staged)     # a Yes goes with what is sent
        return staged

    def _on_response(self, _dialog, response):
        """Save: a saved key whose address was moved is asked about (but not one said
        No to at an earlier Save), and a secret about to go unencrypted to another
        machine; No to that keeps the dialog open, to change the address or the key."""
        if response != Gtk.ResponseType.OK:
            return
        staged = self._staged()
        self._ask_moved_keys(staged, saving=True)
        if not self._may_send_plain(staged, "No goes back to Settings, to change the "
                                            "address or the key."):
            self.stop_emission_by_name("response")
            self.save_held.set_text("Not saved: a key or password would have gone "
                                    "unencrypted. Change the address or the key, or "
                                    "Save again and choose Yes.")
            self.save_held.show()

    def _held_back_box(self):
        """On the Providers page, each saved key held back from the place its address
        names (Config.key_withheld) as Settings opened: where it is for, where it is
        not sent, and Ask again... (Save keeps the answer). None when none is."""
        from ..config import KEYED, SECRETS
        held = [key for key in SECRETS if held_back_words(self.config, key)]
        in_clear = [entry for entry in self._plain_at_open
                    if entry not in self._plain_confirmed]
        if not held and not in_clear:
            return None
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        title = Gtk.Label(xalign=0)
        title.set_markup("<b>Keys held back</b>")
        box.pack_start(title, False, False, 0)
        self.held_back = {}
        for key in held:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            words = Gtk.Label(label=held_back_words(self.config, key), xalign=0,
                              wrap=True, max_width_chars=64)
            row.pack_start(words, True, True, 0)
            again = Gtk.Button.new_with_label("Ask again…")
            again.set_valign(Gtk.Align.CENTER)
            going_to = netguard.origin(self.config.key_address(key))

            def ask(_widget, key=key, going_to=going_to, words=words):
                answer = use_saved_key_there(self, KEYED[key].name,
                                             self.config.key_saved_for(key), going_to)
                self.key_answers[(key, going_to)] = answer
                words.set_text(f"With Save, the saved {KEYED[key].name} key goes to "
                               f"{going_to}." if answer
                               else held_back_words(self.config, key))

            again.connect("clicked", ask)
            row.pack_end(again, False, False, 0)
            box.pack_start(row, False, False, 0)
            self.held_back[key] = (words, again)
        for entry in in_clear:
            name, what, address, _secret = entry
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            held_words = (f"{what} would go over plain http, unencrypted, to "
                          f"{netguard.origin(address)}, another machine on your network, "
                          f"so it is not sent until you confirm it (or use the server's "
                          f"https:// address).")
            words = Gtk.Label(label=held_words, xalign=0, wrap=True, max_width_chars=64)
            row.pack_start(words, True, True, 0)
            confirm = Gtk.Button.new_with_label("Confirm…")
            confirm.set_valign(Gtk.Align.CENTER)

            def ask_clear(_widget, entry=entry, words=words, held_words=held_words):
                if send_in_the_clear(self, [entry[1:]], "Save keeps your answer."):
                    if entry not in self._plain_allowed:
                        self._plain_allowed.append(entry)
                    words.set_text(f"With Save, {entry[1][0].lower()}{entry[1][1:]} is "
                                   f"sent over plain http to {netguard.origin(entry[2])}.")
                else:
                    words.set_text(held_words)

            confirm.connect("clicked", ask_clear)
            row.pack_end(confirm, False, False, 0)
            box.pack_start(row, False, False, 0)
            self.held_back[name] = (words, confirm)
        return box

    @staticmethod
    def _page():
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(14)
        box.set_margin_end(14)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        return box

    @staticmethod
    def _combo():
        """A drop-down that opens below itself with every option showing.

        A GtkComboBox left to its default opens its menu over itself, lined up on the
        chosen option, and is allowed to shrink but not to flip - so one near the top
        or bottom of the dialog opened as a sliver of one option and scroll arrows.
        With a wrap width it is placed the way any other menu is: below, or above
        when there is no room below.
        """
        combo = Gtk.ComboBoxText()
        combo.set_wrap_width(1)
        return combo

    @staticmethod
    def _label(text):
        label = Gtk.Label(label=text, xalign=1)
        label.get_style_context().add_class("dim-label")
        return label

    # ---- general ----------------------------------------------------------

    def _build_general(self):
        page = self._page()
        grid = Gtk.Grid(row_spacing=8, column_spacing=12)
        page.pack_start(grid, False, False, 0)

        self.entries = {}
        self.provider_combos = {}
        self.model_levels = {}
        row = 0
        for key, label_text, tooltip in self.TEXT_FIELDS:
            entry = Gtk.Entry(hexpand=True)
            entry.set_text(str(getattr(self.config, key, "")))
            if tooltip:
                entry.set_tooltip_text(tooltip)
            grid.attach(self._label(label_text), 0, row, 1, 1)
            grid.attach(entry, 1, row, 3, 1)
            self.entries[key] = entry
            row += 1

        for key, label_text, vision_only, provider_key in self.MODEL_FIELDS:
            # Each model beside the provider it is asked of, so OCR can run on the
            # machine next door while the answers come from somewhere else.
            combo = self._combo()
            for provider in providers.ORDER:
                combo.append(provider, providers.KINDS[provider].short)
            chosen = getattr(self.config, provider_key, providers.NANOGPT)
            combo.set_active_id(chosen if chosen in providers.KINDS else providers.NANOGPT)
            combo.set_tooltip_text("The provider this model is asked of. Their keys and "
                                   "addresses are on the Providers page.")
            combo.connect("changed", lambda _w: self._sync_url_warning())
            entry = Gtk.Entry(hexpand=True)
            entry.set_text(str(getattr(self.config, key, "")))
            if key in self.MODEL_TOOLTIPS:
                entry.set_tooltip_text(self.MODEL_TOOLTIPS[key])
            browse = Gtk.Button.new_with_label("Browse…")
            browse.set_tooltip_text("Search the provider's model list")
            browse.connect("clicked", self._on_browse, key, vision_only)
            # How private the model is where it is asked (levels.py), read from the
            # provider's address as it stands here.
            level = Gtk.Label(xalign=0)
            level.get_style_context().add_class("privacy-badge")
            grid.attach(self._label(label_text), 0, row, 1, 1)
            grid.attach(combo, 1, row, 1, 1)
            grid.attach(entry, 2, row, 1, 1)
            grid.attach(browse, 3, row, 1, 1)
            grid.attach(level, 4, row, 1, 1)
            self.entries[key] = entry
            self.provider_combos[key] = (combo, provider_key)
            self.model_levels[key] = level
            entry.connect("changed", lambda _w: self._sync_levels())
            combo.connect("changed", lambda _w: self._sync_levels())
            row += 1

        test_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.test_button = Gtk.Button.new_with_label("Test connection")
        self.test_button.connect("clicked", self._on_test)
        test_row.pack_start(self.test_button, False, False, 0)
        self.test_result = Gtk.Label(label="", xalign=0, wrap=True)
        self.test_result.get_style_context().add_class("dim-label")
        test_row.pack_start(self.test_result, True, True, 0)
        page.pack_start(test_row, False, False, 0)
        return page

    # ---- providers --------------------------------------------------------

    def _build_providers(self):
        """Each provider's key and, where it has one to give, its address. Which model
        goes to which is chosen beside the models, on the General page."""
        page = self._page()
        grid = Gtk.Grid(row_spacing=8, column_spacing=12)
        page.pack_start(grid, False, False, 0)
        keychain = getattr(self.config, "keychain", None)
        keyring_problem = getattr(self.config, "keychain_error", None) or (
            keychain.problem() if keychain is not None else None)

        row = 0
        for provider in providers.ORDER:
            kind = providers.KINDS[provider]
            heading = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
            heading.set_markup(
                f"<b>{GLib.markup_escape_text(kind.name)}</b>"
                + (f"  <small>{GLib.markup_escape_text(kind.note)}</small>"
                   if kind.note else ""))
            heading.set_margin_top(6 if row else 0)
            grid.attach(heading, 0, row, 2, 1)
            row += 1
            # NanoGPT's address is known, and OpenRouter's: only a server of the
            # user's own has one to type.
            if kind.url_key and kind.id != providers.NANOGPT:
                entry = Gtk.Entry(hexpand=True)
                entry.set_text(str(getattr(self.config, kind.url_key, "")))
                entry.set_placeholder_text(kind.placeholder)
                entry.set_tooltip_text(
                    "It must be https, unless it is on this machine or its local network.")
                entry.connect("changed", lambda _w: self._sync_url_warning())
                grid.attach(self._label("Address"), 0, row, 1, 1)
                grid.attach(entry, 1, row, 1, 1)
                self.entries[kind.url_key] = entry
                row += 1
            if kind.key_key:
                entry = Gtk.Entry(hexpand=True)
                entry.set_text(str(getattr(self.config, kind.key_key, "")))
                entry.set_visibility(False)
                entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
                entry.set_tooltip_text(
                    "Kept in your desktop's keyring (GNOME Keyring, KWallet)")
                if keyring_problem:
                    entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY,
                                                  "dialog-warning-symbolic")
                    entry.set_icon_tooltip_text(
                        Gtk.EntryIconPosition.SECONDARY,
                        f"{keyring_problem} A key typed here is used until the app "
                        f"quits.")
                grid.attach(self._label("API key"), 0, row, 1, 1)
                grid.attach(entry, 1, row, 1, 1)
                self.entries[kind.key_key] = entry
                row += 1
        held = self._held_back_box()
        if held is not None:
            page.pack_start(held, False, False, 0)
        return page

    def url_problem(self):
        """Why the providers' addresses as they stand here may not be used, or None."""
        return providers.refused(self._staged())

    @staticmethod
    def _scrolled(page):
        """A page that can grow taller than a screen - six custom actions - scrolls:
        the notebook asks for its tallest page on every page, and Save and Cancel went
        off the bottom of a 1080-pixel screen."""
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_propagate_natural_width(True)
        scrolled.set_propagate_natural_height(True)
        scrolled.set_max_content_height(560)
        scrolled.add(page)
        return scrolled

    @staticmethod
    def _roomy(page):
        """A page that scrolls across where the dialog is narrower than its widest row (a
        half tile) and down where it is shorter than the page (an 800 px screen), and is
        as large as the page otherwise: its least size is not the dialog's."""
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_propagate_natural_width(True)
        scrolled.set_propagate_natural_height(True)
        scrolled.add(page)
        return scrolled

    @staticmethod
    def _room(parent):
        """The most Settings opens at: the work area of the monitor it opens on (its
        parent's, else the primary or first) less a margin on each side - 5%, at least
        16 px - or None where no monitor is known."""
        display = Gdk.Display.get_default()
        if display is None:
            return None
        monitor = None
        surface = parent.get_window() if parent is not None else None
        if surface is not None:
            monitor = display.get_monitor_at_window(surface)
        if monitor is None:
            monitor = display.get_primary_monitor() or (
                display.get_monitor(0) if display.get_n_monitors() else None)
        if monitor is None:
            return None
        area = monitor.get_workarea()
        across = max(16, int(area.width * 0.05))
        down = max(16, int(area.height * 0.05))
        return max(1, area.width - 2 * across), max(1, area.height - 2 * down)

    def _sync_levels(self):
        """Each model's privacy beside it on the General page, read from where it is
        asked as this dialog has it: "Highest", "Partial" or "Not private", and its
        note."""
        if not hasattr(self, "model_levels") or len(self.model_levels) \
                < len(self.MODEL_FIELDS):
            return
        try:
            staged = self._staged()
        except Exception:               # half built
            return
        for key, label in self.model_levels.items():
            combo, _provider_key = self.provider_combos[key]
            model = self.entries[key].get_text().strip()
            source = providers.get(staged, combo.get_active_id() or providers.NANOGPT)
            found = levels.privacy_at(model, source.chat_url, source.protocol)
            note = found.label()[1]
            if found.kind == "tee":
                # Attested in Privacy Mode alone: here it is an ordinary model.
                found = levels.NONE
                note = ("Not private here: a TEE/ model is attested only in Privacy Mode "
                        "(Settings > Privacy); outside it, it is sent as an ordinary model, "
                        "and nano-gpt can read your text.")
            label.set_text({"highest": "🔐 Highest", "partial": "🔒 Partial"}.get(
                found.level, "Not private") if model else "")
            label.set_tooltip_text(note + "\n\n" + levels.PRIVACY_LEVELS)

    def _sync_url_warning(self, _entry=None):
        if not hasattr(self, "url_warning"):        # still being built
            return
        self._sync_levels()
        problem = self.url_problem()
        self.url_warning.set_text(problem or "")
        self.url_warning.set_visible(bool(problem))
        if hasattr(self, "privacy_problems"):       # built: Save follows what is typed
            self._sync_privacy()

    def _on_browse(self, _widget, key, vision_only, private_only=False):
        waiting = self._proxy_unsaved()
        if waiting:                     # the model lists would be fetched the other way
            note = Gtk.MessageDialog(transient_for=self, modal=True, text=waiting,
                                     message_type=Gtk.MessageType.INFO,
                                     buttons=Gtk.ButtonsType.OK)
            note.run()
            note.destroy()
            return
        kind = "TEE " if private_only else ""
        combo = self.provider_combos.get(key, (None, None))[0]
        # The settings as typed, so that an address or a key entered a moment ago can
        # be browsed with before it is saved - asked about first, as Save would.
        staged = self._ready_to_send(self._staged())
        if staged is None:
            return
        browser = ModelBrowser(self, staged,
                               title=f"Choose a {kind}{'vision ' if vision_only else ''}"
                                     f"model",
                               vision_only=vision_only, private_only=private_only,
                               current=self.entries[key].get_text().strip(),
                               provider=(combo.get_active_id() if combo is not None
                                         else providers.NANOGPT))
        browser.run()
        chosen, source = browser.selected_id, browser.provider
        browser.destroy()
        if chosen:
            self.entries[key].set_text(chosen)
            if combo is not None:
                combo.set_active_id(source)

    # ---- privacy ----------------------------------------------------------

    # ---- Actions: the user's own ------------------------------------------------

    ACTION_SOURCES = (("clipboard", "Clipboard text"), ("selection", "Highlighted text"),
                      ("region", "A screen region"))
    EXAMPLE_ACTIONS = (
        ("Summarise", "Summarise this in a few sentences.", "clipboard"),
        ("Proofread", "Proofread this. Give the corrected text first, in its own "
                      "language, then a short list of what you changed and why.",
         "clipboard"),
        ("Explain this screen", "Explain what this shows, and what I can do about "
                                "anything on it that has gone wrong.", "region"),
    )

    def _build_actions(self):
        page = self._page()
        intro = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        intro.set_markup(
            "<small>Your own actions: a prompt of yours, applied to the clipboard text, "
            "the text you have highlighted, or a screen region, from the tray menu or a "
            "shortcut of its own - in Settings &gt; Shortcuts once the action is saved. "
            "In the prompt, <tt>{text}</tt> stands for the text; without it, the text "
            "goes after the prompt. A screen region is reviewed with the prompt as its "
            "question, to send or change. Answers come from your answering model, "
            "privately in Privacy Mode.</small>")
        intro.get_style_context().add_class("dim-label")
        page.pack_start(intro, False, False, 0)
        self.action_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.pack_start(self.action_list, False, False, 0)
        self._action_rows = []
        for action in sorted((a for a in getattr(self.config, "custom_actions", None) or []
                              if isinstance(a, dict) and isinstance(a.get("slot"), int)),
                             key=lambda a: a["slot"]):
            self._add_action_row(action)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.add_action_button = Gtk.Button.new_with_label("Add an action")
        self.add_action_button.connect("clicked", lambda _w: self._add_action_row())
        buttons.pack_start(self.add_action_button, False, False, 0)
        self.example_actions_button = Gtk.Button.new_with_label("Add the examples")
        self.example_actions_button.set_tooltip_text(
            "Summarise, Proofread and Explain this screen, to start from")
        self.example_actions_button.connect("clicked", lambda _w: self._add_examples())
        buttons.pack_start(self.example_actions_button, False, False, 0)
        page.pack_start(buttons, False, False, 0)
        self._sync_action_buttons()
        return page

    def _free_action_slot(self):
        from ..hotkeys import CUSTOM_SLOTS
        used = {row["slot"] for row in self._action_rows}
        return next((n for n in range(1, CUSTOM_SLOTS + 1) if n not in used), None)

    def _add_action_row(self, action=None):
        slot = action["slot"] if action else self._free_action_slot()
        if slot is None:
            return None
        action = action or {}
        frame = Gtk.Frame()
        grid = Gtk.Grid(row_spacing=6, column_spacing=10)
        for side in ("start", "end", "top", "bottom"):
            getattr(grid, f"set_margin_{side}")(8)
        frame.add(grid)
        name = Gtk.Entry(hexpand=True)
        name.set_placeholder_text("Its name, as the tray menu shows it")
        name.set_text(str(action.get("name") or ""))
        source = Gtk.ComboBoxText()
        for source_id, label in self.ACTION_SOURCES:
            source.append(source_id, label)
        source.set_active_id(action.get("source") or "clipboard")
        prompt = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD)
        prompt.get_buffer().set_text(str(action.get("prompt") or ""))
        scroller = Gtk.ScrolledWindow(hexpand=True)
        scroller.set_min_content_height(64)
        scroller.set_shadow_type(Gtk.ShadowType.IN)
        scroller.add(prompt)
        remove = Gtk.Button.new_from_icon_name("user-trash-symbolic", Gtk.IconSize.BUTTON)
        remove.set_tooltip_text("Take this action out")
        row = {"slot": slot, "frame": frame, "name": name, "source": source,
               "prompt": prompt}
        remove.connect("clicked", lambda _w: self._remove_action_row(row))
        grid.attach(self._label("Name"), 0, 0, 1, 1)
        grid.attach(name, 1, 0, 1, 1)
        grid.attach(remove, 2, 0, 1, 1)
        grid.attach(self._label("Works on"), 0, 1, 1, 1)
        grid.attach(source, 1, 1, 1, 1)
        grid.attach(self._label("Prompt"), 0, 2, 1, 1)
        grid.attach(scroller, 1, 2, 2, 1)
        self._action_rows.append(row)
        self.action_list.pack_start(frame, False, False, 0)
        frame.show_all()
        self._sync_action_buttons()
        return row

    def _remove_action_row(self, row):
        self._action_rows.remove(row)
        row["frame"].destroy()
        self._sync_action_buttons()

    def _add_examples(self):
        have = {row["name"].get_text().strip().lower() for row in self._action_rows}
        for name, prompt, source in self.EXAMPLE_ACTIONS:
            if name.lower() in have:
                continue
            slot = self._free_action_slot()
            if slot is None:
                break
            self._add_action_row({"slot": slot, "name": name, "prompt": prompt,
                                  "source": source})

    def _sync_action_buttons(self):
        if not hasattr(self, "add_action_button"):
            return
        room = self._free_action_slot() is not None
        self.add_action_button.set_sensitive(room)
        self.example_actions_button.set_sensitive(room)

    def _actions_value(self):
        """The actions as typed: those with a name and a prompt, by slot."""
        out = []
        for row in sorted(getattr(self, "_action_rows", []), key=lambda r: r["slot"]):
            buffer = row["prompt"].get_buffer()
            prompt = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(),
                                     False).strip()
            name = row["name"].get_text().strip()
            if name and prompt:
                out.append({"slot": row["slot"], "name": name, "prompt": prompt,
                            "source": row["source"].get_active_id() or "clipboard"})
        return out

    def _build_privacy(self):
        page = self._page()

        self.privacy_enabled = Gtk.CheckButton.new_with_label(
            "Privacy Mode — send everything to attested TEE models only")
        self.privacy_enabled.set_active(bool(self.config.privacy_mode))
        self.privacy_enabled.connect("toggled", lambda _w: self._sync_privacy())
        page.pack_start(self.privacy_enabled, False, False, 0)

        note = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        note.set_markup(
            "<small>Every operation - translation, OCR, questions and their follow-ups - "
            "goes to the models below instead of the ones on the General page, and only "
            "after its enclave has proved itself. The premium model answers instead of "
            "the text model when the premium option is on, and a conversation's model "
            "menu can switch to another private model at the same level of privacy or "
            "higher, never a lower one. Web search is off.\n\n"
            "<b>Highest privacy</b>: NanoGPT's <b>private/</b> models and every model of "
            "<b>Tinfoil</b>'s (chosen as Tinfoil::model, preliminary) are <b>end-to-end "
            "encrypted</b>: sealed on this machine to a key only the attested enclave "
            "holds.\n"
            "<b>Partial privacy</b>: NanoGPT's <b>TEE/</b> models are attested before "
            "anything is sent to them - most as RedPill's gateway, which passes each "
            "request on to the machine that runs the model - and their replies are "
            "checked where their provider signs them; your text still passes nano-gpt's "
            "gateway in the clear. <b>Chutes</b>' -TEE models (Chutes::model, "
            "preliminary) are end-to-end encrypted to an attested instance, but the "
            "program holding the key there is Chutes' closed binary, admitted by its "
            "signature, not measured.\n\n"
            "A conversation keeps the privacy it started with: switching this off, or "
            "choosing other models, changes only the conversations that start "
            "afterwards. Switching it on makes the open ones private from their next "
            "message.</small>")
        note.get_style_context().add_class("dim-label")
        page.pack_start(note, False, False, 0)

        grid = Gtk.Grid(row_spacing=8, column_spacing=12)
        page.pack_start(grid, False, False, 0)
        self.privacy_kinds = {}
        for row, (key, label_text, vision_only) in enumerate(self.PRIVATE_FIELDS):
            entry = Gtk.Entry(hexpand=True)
            entry.set_text(str(getattr(self.config, key, "")))
            entry.connect("changed", lambda _w: self._sync_privacy())
            browse = Gtk.Button.new_with_label("Browse…")
            browse.set_tooltip_text("Choose among NanoGPT's, Tinfoil's or Chutes' "
                                    "private models")
            browse.connect("clicked", self._on_browse, key, vision_only, True)
            kind = Gtk.Label(xalign=0)
            kind.get_style_context().add_class("privacy-badge")
            grid.attach(self._label(label_text), 0, row, 1, 1)
            grid.attach(entry, 1, row, 1, 1)
            grid.attach(kind, 2, row, 1, 1)
            grid.attach(browse, 3, row, 1, 1)
            self.entries[key] = entry
            self.privacy_kinds[key] = kind

        self.privacy_strict = Gtk.CheckButton.new_with_label(
            "Strict: refuse an enclave that proves less than it could")
        self.privacy_strict.set_tooltip_text(
            "Without this, an enclave that proved itself but not fully - no GPU evidence, "
            "an Intel TCB that is not up to date, Intel's or NVIDIA's services out of "
            "reach, an older release - is used, and the banner turns amber to say what "
            "fell short. Strict refuses it, and nothing is sent. After a reply that "
            "came back unsigned or not compared from a model that signs its replies, "
            "it also attests that model again before sending it anything more, as "
            "every conversation does after a reply whose check failed.")
        self.privacy_strict.set_active(bool(getattr(self.config, "privacy_strict", False)))
        page.pack_start(self.privacy_strict, False, False, 0)

        # Off by default, and said plainly beside it (SealedLore's author, Nov 11 2026):
        # the one request that goes to RedPill directly, not through nano-gpt.
        self.tee_upstreams = Gtk.CheckButton.new_with_label(
            "Name the provider behind each TEE reply")
        self.tee_upstreams.set_active(bool(getattr(self.config, "tee_name_upstreams",
                                                   False)))
        page.pack_start(self.tee_upstreams, False, False, 0)
        self.tee_upstreams_note = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        self.tee_upstreams_note.set_markup(
            "<small>" + GLib.markup_escape_text(privacy_module.UPSTREAMS_NOTE) + "</small>")
        self.tee_upstreams_note.get_style_context().add_class("dim-label")
        page.pack_start(self.tee_upstreams_note, False, False, 0)

        self.privacy_problems = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        self.privacy_problems.get_style_context().add_class("warning-text")
        page.pack_start(self.privacy_problems, False, False, 0)
        # Private models at different levels, which an operation on a capture would put
        # in one conversation: said, Save not held for it (_sync_privacy).
        self.privacy_mixed = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        self.privacy_mixed.get_style_context().add_class("warning-text")
        page.pack_start(self.privacy_mixed, False, False, 0)

        self.e2ee_status = e2ee = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        e2ee.get_style_context().add_class("dim-label")
        page.pack_start(e2ee, False, False, 0)
        self._sdk_asked = False
        self._show_e2ee()
        # All pages are built when Settings opens. Only this one shows the SDK
        # status. Save may need the answer sooner, even on another page.
        page.connect("map", self._check_e2ee)

        check_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.attest_button = Gtk.Button.new_with_label("Check attestation")
        self.attest_button.set_tooltip_text(
            "Attest the private models' enclaves now, exactly as a conversation will before "
            "it sends anything. Attestation is free; nothing is sent to the models.")
        self.attest_button.connect("clicked", self._on_check_attestation)
        check_row.pack_start(self.attest_button, False, False, 0)
        page.pack_start(check_row, False, False, 0)
        self.attest_result = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        self.attest_result.set_selectable(True)
        page.pack_start(self.attest_result, False, False, 0)
        return page

    def _check_e2ee(self, _page=None):
        if self._sdk_asked:
            return
        self._sdk_asked = True
        if sealed.known() is None:
            sealed.check(lambda _answer: GLib.idle_add(self._on_e2ee_known))
        else:
            GLib.idle_add(self._on_e2ee_known)

    def _show_e2ee(self):
        """Whether Tinfoil's client can be used, as far as is known yet."""
        answer = sealed.known()
        if answer is None:
            text = "checking…"
        elif answer[0]:
            where = f" from {vendored_location()}" if vendored_location() else ""
            text = f"available ({answer[1]}{where})"
        else:
            text = answer[1]
        self.e2ee_status.set_markup("<small>End-to-end encryption: "
                                    + GLib.markup_escape_text(text) + "</small>")

    def _on_e2ee_known(self):
        if not self._closed:
            self._show_e2ee()
            self._sync_privacy()
        return False                    # one-shot idle callback

    def _staged(self):
        """The settings as they stand in this dialog, without touching the real ones."""
        return self.config.detached(**self.values())

    def _sync_privacy(self):
        """Say what each private model is, and hold Save while what is typed could not
        be used: an API URL that is not https, or Privacy Mode on and not able to be
        honoured - saving that would only make every operation refuse."""
        for key, label in self.privacy_kinds.items():
            model = self.entries[key].get_text().strip()
            kind = privacy_module.kind_of(model)
            level = privacy_module.level_of(model)
            context = label.get_style_context()
            for tone in ("ok", "bad"):
                context.remove_class(f"privacy-{tone}")
            if kind == privacy_module.E2EE:
                label.set_text("🔐 E2EE · " + ("highest" if level.level == "highest"
                                               else "partial"))
                context.add_class("privacy-ok")
            elif kind == privacy_module.TEE:
                label.set_text("🔒 TEE · partial")
                context.add_class("privacy-ok")
            else:
                label.set_text("not private" if model else "")
                context.add_class("privacy-bad")
            label.set_tooltip_text(privacy_module.describe(model)[1] or
                                   "Privacy Mode can use NanoGPT's TEE/ and private/ "
                                   "models, Tinfoil's, and Chutes' -TEE ones only")
        # Not waiting to hear whether Tinfoil's client can be used: _on_e2ee_known comes
        # back here when that is known. Until then Save waits too, if it matters.
        enabled = self.privacy_enabled.get_active()
        private = {key: self.entries[key].get_text().strip() for key in self.privacy_kinds}
        unsure = sealed.known() is None and any(
            privacy_module.needs_tinfoil(model) for model in private.values())
        if enabled and unsure:
            self._check_e2ee()
        found = privacy_module.problems(self._staged(), wait=False)
        # Models at different levels of privacy, which would share a conversation about
        # a capture (the vision model reads it for the answering one): such operations
        # are refused (PrivacySession.start); said here, Save not held for it.
        mixed = privacy_module.held_below(
            [("text", private.get("private_text_model", "")),
             ("vision", private.get("private_vision_model", ""))]) or \
            privacy_module.held_below(
                [("premium", private.get("private_premium_model", "")),
                 ("vision", private.get("private_vision_model", ""))])
        if found:
            text = " ".join(found)
            if enabled:
                text = "Privacy Mode cannot be switched on: " + text[0].lower() + text[1:]
            self.privacy_problems.set_text(text)
        else:
            self.privacy_problems.set_text("")
        self.privacy_problems.set_visible(bool(found))
        self.privacy_mixed.set_text("Operations on a capture or a picture will be "
                                    "refused: " + mixed if mixed else "")
        self.privacy_mixed.set_visible(bool(mixed))
        held = None
        if self.url_problem():
            pass                        # said in full under the pages already
        elif enabled and found:
            held = "Save waits until Privacy Mode can be used: see the Privacy page."
        elif self.proxy_problem():
            held = "Save waits until the proxy address can be used: see the Advanced page."
        elif enabled and unsure:
            held = ("Checking whether the end-to-end encrypted models can be used here; "
                    "Save waits for the answer…")
        self.save_held.set_text(held or "")
        self.save_held.set_visible(bool(held))
        self.save_button.set_sensitive(not (enabled and (found or unsure))
                                       and not self.url_problem()
                                       and not self.proxy_problem())

    def _on_check_attestation(self, _widget):
        import threading
        waiting = self._proxy_unsaved()
        if waiting:
            self.attest_result.set_text(waiting)
            return
        staged = self._ready_to_send(
            self.config.detached(**dict(self.values(), privacy_mode=True)))
        if staged is None:
            self.attest_result.set_text("Nothing was sent.")
            return
        self.attest_button.set_sensitive(False)
        self.attest_result.set_text("Attesting…")

        def worker():
            lines, tips = [], []
            try:
                session = privacy_module.PrivacySession.start(
                    staged, uses=("text", "premium", "vision"))
            except privacy_module.PrivacyError as e:
                GLib.idle_add(self._show_attestation, [f"✗ {e}"], [])
                return
            for model in session.models():
                try:
                    attestation = session.ensure(model)
                except privacy_module.ModelRetired:
                    lines.append(f"✗ {model}: no longer offered by nano-gpt's Private "
                                 f"Mode — choose another private model")
                except privacy_module.PrivacyError as e:
                    lines.append(f"✗ {model}: {e}")
                else:
                    # What was attested leads the details, and what that leaves to
                    # someone's word: RedPill's gateway is not the machine that runs it.
                    what = privacy_module.what_was_attested(attestation)
                    lines.append(f"✓ {model}: {attestation.headline} — "
                                 f"{what + ' ' if what else ''}{attestation.detail}")
                    tips += [f"{model} — {tip}"
                             for tip in privacy_module.shortfall_tips(attestation)]
            GLib.idle_add(self._show_attestation, lines, tips)

        threading.Thread(target=worker, daemon=True).start()

    def _show_attestation(self, lines, tips=()):
        if self._closed:
            return False
        self.attest_result.set_text("\n".join(lines))
        # What each shortfall costs (privacy.shortfall_tips), as plain text.
        self.attest_result.set_tooltip_text("\n\n".join(tips) or None)
        self.attest_button.set_sensitive(True)
        return False

    # ---- web search -------------------------------------------------------

    def _build_search(self):
        page = self._page()

        self.search_enabled = Gtk.CheckButton.new_with_label(
            "Enable web search by default")
        self.search_enabled.set_active(bool(self.config.web_search_enabled))
        self.search_enabled.connect("toggled", lambda _w: self._sync_search_sensitivity())
        page.pack_start(self.search_enabled, False, False, 0)

        note = Gtk.Label(xalign=0, wrap=True, max_width_chars=72)
        note.set_markup(
            "<small>The app searches the web itself and hands the results to the model, "
            "so the query is what you asked and the sources can be listed. The search "
            "runs on NanoGPT, with its API key, whichever provider answers. "
            "This is only the default: every request can be switched with the "
            "<b>Search the web</b> box on the send dialog, and follow-ups with the "
            "magnifier in the chat window.</small>")
        note.get_style_context().add_class("dim-label")
        page.pack_start(note, False, False, 0)

        self.search_craft = Gtk.CheckButton.new_with_label(
            "Let the model write the search query")
        self.search_craft.set_active(bool(
            getattr(self.config, "web_search_craft_query", True)))
        self.search_craft.set_tooltip_text(
            "Turns the question and what was captured into a search query first — the "
            "exception name rather than the whole stack trace, the error code rather "
            "than \"what does this mean\". Costs one cheap call per searched request.")
        page.pack_start(self.search_craft, False, False, 0)

        self.search_citations = Gtk.CheckButton.new_with_label(
            "List the sources searched")
        self.search_citations.set_active(bool(
            getattr(self.config, "web_search_citations", True)))
        self.search_citations.set_tooltip_text(
            "Ends answers with a Sources section listing the pages the search returned. "
            "The app searches the web itself, so these are the results it fetched rather "
            "than a list the model was asked to remember.")
        page.pack_start(self.search_citations, False, False, 0)

        self.search_grid = Gtk.Grid(row_spacing=8, column_spacing=12)
        page.pack_start(self.search_grid, False, False, 0)

        self.search_combos = {}
        rows = [
            ("web_search_mode", "Mode", llm_module.WEB_SEARCH_MODES),
            ("web_search_provider", "Provider", llm_module.WEB_SEARCH_PROVIDERS),
            ("web_search_context_size", "Results", llm_module.WEB_SEARCH_CONTEXT_SIZES),
            ("web_search_valyu_search_type", "Valyu search type",
             llm_module.WEB_SEARCH_VALYU_TYPES),
        ]
        for row, (key, label_text, options) in enumerate(rows):
            combo = self._combo()
            for option in options:
                combo.append(option, self.SEARCH_OPTION_LABELS.get((key, option), option))
            combo.set_active_id(str(getattr(self.config, key, "") or options[0]))
            if combo.get_active_id() is None:
                combo.set_active(0)
            label = self._label(label_text)
            self.search_grid.attach(label, 0, row, 1, 1)
            self.search_grid.attach(combo, 1, row, 1, 1)
            self.search_combos[key] = (combo, label)

        # Provider-specific rows appear only for their provider.
        self.search_combos["web_search_provider"][0].connect(
            "changed", lambda _w: self._sync_search_sensitivity())
        self.search_combos["web_search_mode"][0].connect(
            "changed", lambda _w: self._sync_search_sensitivity())
        return page

    def _sync_search_sensitivity(self):
        # Greyed only by Mode off, which no request overrides: "Enable by default" is
        # only where the send dialog's box starts, and a request ticked there is
        # searched with every setting here, ticked by default or not.
        on = (self.search_combos["web_search_mode"][0].get_active_id() or "") != "off"
        for key, (combo, label) in self.search_combos.items():
            if key != "web_search_mode":
                combo.set_sensitive(on)
                label.set_sensitive(on)
        self.search_citations.set_sensitive(on)
        self.search_craft.set_sensitive(on)
        provider = self.search_combos["web_search_provider"][0].get_active_id() or ""
        for key, owner in (("web_search_valyu_search_type", "valyu"),):
            combo, label = self.search_combos[key]
            visible = provider == owner
            combo.set_visible(visible)
            label.set_visible(visible)
            combo.set_no_show_all(not visible)
            label.set_no_show_all(not visible)

    # ---- reference ----------------------------------------------------------

    def _build_reference(self):
        page = self._page()

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.pack_start(self._label("Dictionaries folder"), False, False, 0)
        self.dictionaries_dir = Gtk.Entry(hexpand=True)
        self.dictionaries_dir.set_text(self.config.dictionaries_dir or "")
        self.dictionaries_dir.set_tooltip_text(
            "Searched with everything inside it for DSL (.dsl, .dsl.dz) and StarDict "
            "(.ifo) dictionaries - the formats GoldenDict reads")
        # Not on every keystroke: half a path can be a folder with the whole disk in it.
        self.dictionaries_dir.connect("activate", lambda _w: self._list_dictionaries())
        self.dictionaries_dir.connect("focus-out-event",
                                      lambda *_a: self._list_dictionaries() and False)
        row.pack_start(self.dictionaries_dir, True, True, 0)
        choose = Gtk.Button.new_with_label("Choose…")
        choose.connect("clicked", self._on_choose_dictionaries)
        row.pack_start(choose, False, False, 0)
        page.pack_start(row, False, False, 0)

        note = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        note.set_markup(
            "<small><b>Look up word</b> searches the ticked dictionaries and shows every "
            "entry, as GoldenDict does, in the order listed here - drag a dictionary by "
            "its handle, or nudge it with its arrows. Anything you ask about them goes to "
            "the answering model with the entries. The files are read where they are. "
            "The first lookup "
            "indexes them into ~/.cache/da-assistant - about 15 seconds for 2 GB - and "
            "again only when a file changes.</small>")
        note.get_style_context().add_class("dim-label")
        page.pack_start(note, False, False, 0)

        scrolled = self.dictionary_scroller = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_min_content_height(320)
        scrolled.get_style_context().add_class("preview-frame")
        self.dictionary_list = Gtk.ListBox()
        self.dictionary_list.set_selection_mode(Gtk.SelectionMode.NONE)
        # Dropped on: a row dragged by its handle lands where it is let go.
        self.dictionary_list.drag_dest_set(Gtk.DestDefaults.ALL, [_DICTIONARY_TARGET],
                                           Gdk.DragAction.MOVE)
        self.dictionary_list.connect("drag-motion", self._on_dictionary_drag_motion)
        self.dictionary_list.connect("drag-leave", self._on_dictionary_drag_leave)
        self.dictionary_list.connect("drag-data-received", self._on_dictionary_dropped)
        scrolled.add(self.dictionary_list)
        page.pack_start(scrolled, True, True, 0)
        self._dictionary_checks = {}
        self._listed_folder = None
        self.dictionaries_listing = None        # the listing under way (offloop.Job)
        self._list_dictionaries()

        page.pack_start(Gtk.Separator(), False, False, 6)
        self.encyclopedia_enabled = Gtk.CheckButton.new_with_label(
            "Search Encyclopedia and Ask Encyclopedia")
        self.encyclopedia_enabled.set_active(bool(self.config.encyclopedia_enabled))
        self.encyclopedia_enabled.set_tooltip_text(
            "For those with the 2015 encyclopedia DVD: read it, and have questions "
            "answered from it. Off, neither is in the tray menu and Ctrl+Shift+7 and 8 "
            "are left to other programs.")
        self.encyclopedia_enabled.connect(
            "toggled", lambda _w: self._sync_encyclopedia_sensitivity())
        page.pack_start(self.encyclopedia_enabled, False, False, 0)
        # Everything below follows the box above, as web search's settings follow its.
        section = self.encyclopedia_section = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.pack_start(section, False, False, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.pack_start(self._label("Encyclopedia DVD folder"), False, False, 0)
        self.encyclopedia_dir = Gtk.Entry(hexpand=True)
        self.encyclopedia_dir.set_text(self.config.encyclopedia_dir or "")
        self.encyclopedia_dir.set_tooltip_text(
            "The encyclopedia DVD's data folder: the one holding "
            "ARTICLE_DATA.zip, INSTALL_DATA.zip, IMAGE_DATA and MEDIA1_DATA to MEDIA4_DATA")
        row.pack_start(self.encyclopedia_dir, True, True, 0)
        choose = Gtk.Button.new_with_label("Choose…")
        choose.connect("clicked", self._on_choose_encyclopedia)
        row.pack_start(choose, False, False, 0)
        self.import_button = Gtk.Button.new_with_label("Import")
        self.import_button.set_tooltip_text(
            "Read the DVD's articles into a searchable database of the app's own, "
            "about 1 GB in ~/.local/share/da-assistant. About a minute. Pictures and "
            "films stay where they are and are read from this folder.")
        self.import_button.connect("clicked", self._on_import)
        row.pack_start(self.import_button, False, False, 0)
        # The import under way ended now - one stuck reading the DVD's copy on a share
        # that has gone too, which is let go of (Encyclopedia.stop_import).
        self.import_stop = Gtk.Button.new_with_label("Stop")
        self.import_stop.set_tooltip_text("Stop the import: what it has built so far is "
                                          "removed, and the import before it kept")
        self.import_stop.set_no_show_all(True)
        self.import_stop.connect("clicked", self._on_stop_import)
        row.pack_start(self.import_stop, False, False, 0)
        section.pack_start(row, False, False, 0)

        self.import_progress = Gtk.ProgressBar(show_text=True)
        self.import_progress.set_no_show_all(True)
        section.pack_start(self.import_progress, False, False, 0)
        self.encyclopedia_status = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        self.encyclopedia_status.get_style_context().add_class("dim-label")
        section.pack_start(self.encyclopedia_status, False, False, 0)

        from ..reference.encyclopedia import AUDIENCE_NAMES
        asking = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.encyclopedia_strict = Gtk.CheckButton.new_with_label(
            "Ask Encyclopedia: Strict - the model is told to answer from the encyclopedia "
            "alone")
        self.encyclopedia_strict.set_active(bool(self.config.encyclopedia_strict))
        self.encyclopedia_strict.set_tooltip_text(
            "The default for new Ask Encyclopedia windows; each can switch it. Strict: "
            "where the encyclopedia has nothing, the model is told to say so rather than "
            "fill in.")
        asking.pack_start(self.encyclopedia_strict, False, False, 0)
        asking.pack_start(Gtk.Box(), True, True, 0)
        asking.pack_start(self._label("Written for"), False, False, 0)
        self.encyclopedia_audience = self._combo()
        for key, name in AUDIENCE_NAMES.items():
            self.encyclopedia_audience.append(key, name)
        self.encyclopedia_audience.set_active_id(self.config.encyclopedia_audience or "adult")
        if self.encyclopedia_audience.get_active_id() is None:
            self.encyclopedia_audience.set_active_id("adult")
        asking.pack_start(self.encyclopedia_audience, False, False, 0)
        section.pack_start(asking, False, False, 0)
        self._sync_encyclopedia_sensitivity()
        self._show_encyclopedia_status()
        if self.encyclopedia is not None and self.encyclopedia.importing:
            self._watch_import()
        return page

    def _sync_encyclopedia_sensitivity(self):
        self.encyclopedia_section.set_sensitive(self.encyclopedia_enabled.get_active())

    def _on_choose_encyclopedia(self, _widget):
        dialog = Gtk.FileChooserNative.new("Choose the encyclopedia DVD's data folder", self,
                                           Gtk.FileChooserAction.SELECT_FOLDER,
                                           "_Choose", "_Cancel")
        from .. import disk
        # Not waited for on a share that has gone: the chooser looks at it as it opens.
        current = disk.start_folder(self.encyclopedia_dir.get_text().strip())
        if current:
            dialog.set_current_folder(current)
        # the folder chosen kept out of the desktop's recent files list (recentguard)
        if recentguard.run(dialog) == Gtk.ResponseType.ACCEPT:
            self.encyclopedia_dir.set_text(dialog.get_filename() or "")
        dialog.destroy()

    def _show_encyclopedia_status(self):
        if self.encyclopedia is None:
            self.encyclopedia_status.set_text("")
            self.import_button.set_sensitive(False)
            return
        text = ("<small>Ask Encyclopedia: "
                + GLib.markup_escape_text(self.encyclopedia.describe()))
        from ..reference import ruffle
        if not ruffle.version():
            text += (". Flash animations need Ruffle: run tools/install-ruffle.sh from "
                     "the assistant's folder")
        self.encyclopedia_status.set_markup(text + "</small>")

    def _on_stop_import(self, _widget):
        if self.encyclopedia is not None:
            # A moment for it to end and remove what it built; let go of after that.
            self.encyclopedia.stop_import(wait=1)

    def _on_import(self, _widget):
        import threading

        from .. import disk
        folder = os.path.expanduser(self.encyclopedia_dir.get_text().strip())
        # Not looked at here on a share, which may have gone: the import says so then.
        if not folder or (not disk.remote(folder) and not os.path.isdir(folder)):
            self.encyclopedia_status.set_text("Choose the DVD's data folder first")
            return
        encyclopedia, notify = self.encyclopedia, self.notify
        # Set by Stop (stop_import): an import stopped is over for the user, who has the
        # Import button back. What it says once its thread comes back - a share's
        # question still running at Stop, ended ten seconds on - was said all the same:
        # "Encyclopedia import failed: … did not answer", well after the Stop.
        stopped = threading.Event()

        def worker():
            try:
                meta = encyclopedia.import_from(folder, cancel=stopped)
            except Exception as e:
                errors.record(f"Encyclopedia import failed: {e!r}")
                if stopped.is_set():
                    return                  # stopped: nothing more is said of it
                GLib.idle_add(notify, f"Encyclopedia import failed: {errors.describe(e)}",
                              "normal")
            else:
                total = sum(int(meta[k]) for k in ("EB", "EBI", "EBK"))
                GLib.idle_add(notify, f"Encyclopedia imported: {total:,} "
                                      f"{'article' if total == 1 else 'articles'}")

        # Set before the thread starts, so the watcher below sees it running.
        encyclopedia.importing = (0.0, "Starting…")
        threading.Thread(target=worker, daemon=True).start()
        self._watch_import()

    def _watch_import(self):
        self.import_button.set_sensitive(False)
        self.import_progress.show()
        self.import_stop.show()

        def tick():
            if self._closed:
                return False
            state = self.encyclopedia.importing
            if state is None:
                self.import_progress.hide()
                self.import_stop.hide()
                self.import_button.set_sensitive(True)
                self._show_encyclopedia_status()
                return False
            fraction, message = state
            self.import_progress.set_fraction(fraction)
            self.import_progress.set_text(message)
            return True

        GLib.timeout_add(250, tick)

    def _on_choose_dictionaries(self, _widget):
        dialog = Gtk.FileChooserNative.new("Choose your dictionaries folder", self,
                                           Gtk.FileChooserAction.SELECT_FOLDER,
                                           "_Choose", "_Cancel")
        from .. import disk
        current = disk.start_folder(self.dictionaries_dir.get_text().strip())
        if current:
            dialog.set_current_folder(current)
        if recentguard.run(dialog) == Gtk.ResponseType.ACCEPT:
            self.dictionaries_dir.set_text(dialog.get_filename() or "")
            self._list_dictionaries()
        dialog.destroy()

    def _list_dictionaries(self):
        """A row per dictionary in the folder, in lookup order: ticked unless disabled,
        with arrows to move it up and down.

        Listed off the main loop (offloop.run): the listing looks through the folder and
        opens each dictionary in it, and the folder may be on a share - it was done on
        the main loop each time Settings opened, the times it opens by itself included.
        Until the rows come, Save keeps the order and what is off as they were
        (_dictionary_values)."""
        from .. import offloop
        from ..reference.dictionaries import Library
        folder = self.dictionaries_dir.get_text().strip()
        if folder == self._listed_folder:
            return
        self._listed_folder = folder
        # Keep what was unticked and moved here before the folder changed back and
        # forth.
        disabled = set(self.config.dictionaries_disabled or [])
        disabled |= {path for path, check in self._dictionary_checks.items()
                     if not check.get_active()}
        order = self._dictionary_order() or list(self.config.dictionaries_order or [])
        self._dictionary_note("Looking in the folder…" if folder else "No folder chosen")
        if not folder:
            return
        self._listings = number = getattr(self, "_listings", 0) + 1
        staged = self.config.detached(dictionaries_dir=folder, dictionaries_order=order)

        def listed(found):
            if not self._closed and number == self._listings:
                self.dictionaries_listing = None
                self._show_dictionary_rows(found, disabled, folder)

        def failed(error):
            if not self._closed and number == self._listings:
                self.dictionaries_listing = None
                self._dictionary_note(f"The dictionaries could not be listed: "
                                      f"{errors.describe(error)}")

        self.dictionaries_listing = offloop.run(
            lambda: Library(staged).available(), listed, failed,
            what="The dictionaries folder", name="da-assistant-dictionaries")

    def _dictionary_note(self, text):
        """The list emptied, with `text` in it."""
        for child in self.dictionary_list.get_children():
            child.destroy()
        self._dictionary_checks = {}
        label = Gtk.Label(label=text, xalign=0, wrap=True)
        label.get_style_context().add_class("dim-label")
        label.set_margin_start(8)
        label.set_margin_top(6)
        self.dictionary_list.add(label)
        self.dictionary_list.show_all()

    def _show_dictionary_rows(self, found, disabled, folder):
        if not found:
            self._dictionary_note("No DSL or StarDict dictionaries in this folder" if folder
                                  else "No folder chosen")
            return
        for child in self.dictionary_list.get_children():
            child.destroy()
        self._dictionary_checks = {}
        for path, name in found:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            handle = Gtk.EventBox()
            handle.add(Gtk.Image.new_from_icon_name(_DRAG_ICON, Gtk.IconSize.MENU))
            handle.set_tooltip_text("Drag to move it up or down the list")
            handle.set_margin_start(6)
            handle.drag_source_set(Gdk.ModifierType.BUTTON1_MASK, [_DICTIONARY_TARGET],
                                   Gdk.DragAction.MOVE)
            handle.connect("drag-begin", self._on_dictionary_drag_begin, row)
            handle.connect("drag-data-get",
                           lambda _w, _c, data, _i, _t, p=path:
                           data.set(data.get_target(), 8, p.encode("utf-8")))
            handle.connect("realize", lambda w: w.get_window().set_cursor(
                Gdk.Cursor.new_from_name(w.get_display(), "grab")))
            row.pack_start(handle, False, False, 0)
            check = Gtk.CheckButton.new_with_label(name)
            check.set_tooltip_text(path)
            check.set_active(path not in disabled)
            row.pack_start(check, True, True, 0)
            for icon, step, tip in (("go-up-symbolic", -1, "Earlier in the results"),
                                    ("go-down-symbolic", 1, "Later in the results")):
                button = Gtk.Button.new_from_icon_name(icon, Gtk.IconSize.MENU)
                button.set_relief(Gtk.ReliefStyle.NONE)
                button.set_tooltip_text(tip)
                button.connect("clicked", self._move_dictionary, row, step)
                row.pack_start(button, False, False, 0)
            row.dictionary_path = path
            self.dictionary_list.add(row)
            self._dictionary_checks[path] = check
        self.dictionary_list.show_all()

    def _move_dictionary(self, _button, row, step):
        listed = row.get_parent()
        index = listed.get_index() + step
        if 0 <= index < len(self._dictionary_checks):
            self.dictionary_list.remove(listed)
            self.dictionary_list.insert(listed, index)

    def _place_dictionary(self, path, index):
        """Move the dictionary at `path` to position `index` in the list, counted as the
        list stands before it moves - where a drop between two rows puts it."""
        rows = self.dictionary_list.get_children()
        moving = next((r for r in rows if getattr(r.get_child(), "dictionary_path", None)
                       == path), None)
        if moving is None:
            return
        if moving.get_index() < index:
            index -= 1                      # its own place closes up behind it
        self.dictionary_list.remove(moving)
        self.dictionary_list.insert(moving, max(0, min(index, len(rows) - 1)))

    def _drop_index(self, y):
        """Where a drop at `y` puts a row: before the row under it, or after it when
        in its lower half; after the last row below the list's end."""
        row = self.dictionary_list.get_row_at_y(y)
        if row is None:
            return len(self.dictionary_list.get_children())
        allocation = row.get_allocation()
        after = y > allocation.y + allocation.height / 2
        return row.get_index() + (1 if after else 0)

    def _on_dictionary_drag_begin(self, handle, context, row):
        # The row itself follows the pointer, so it is plain which is moving.
        try:
            import cairo
            allocation = row.get_allocation()
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, allocation.width,
                                         allocation.height)
            row.get_parent().draw(cairo.Context(surface))
            Gtk.drag_set_icon_surface(context, surface)
        except Exception:
            Gtk.drag_set_icon_name(context, _DRAG_ICON, 0, 0)

    def _on_dictionary_drag_motion(self, listbox, context, _x, y, time):
        row = listbox.get_row_at_y(y)
        if row is not None:
            listbox.drag_highlight_row(row)
        else:
            listbox.drag_unhighlight_row()
        # Near the top or bottom of what shows, the list scrolls: a dictionary can be
        # dragged from the bottom of a long list to the top of it in one go.
        adjustment = self.dictionary_scroller.get_vadjustment()
        top = adjustment.get_value()
        bottom = top + adjustment.get_page_size()
        if y < top + 32:
            adjustment.set_value(max(adjustment.get_lower(), top - 18))
        elif y > bottom - 32:
            adjustment.set_value(min(adjustment.get_upper() - adjustment.get_page_size(),
                                     top + 18))
        Gdk.drag_status(context, Gdk.DragAction.MOVE, time)
        return True

    def _on_dictionary_drag_leave(self, listbox, _context, _time):
        listbox.drag_unhighlight_row()

    def _on_dictionary_dropped(self, listbox, _context, _x, y, data, _info, _time):
        listbox.drag_unhighlight_row()
        path = (data.get_data() or b"").decode("utf-8", "replace")
        if path:
            self._place_dictionary(path, self._drop_index(y))

    def _dictionary_order(self):
        """The paths of the listed dictionaries, as they are ordered now."""
        return [getattr(listed.get_child(), "dictionary_path", None)
                for listed in self.dictionary_list.get_children()
                if getattr(listed.get_child(), "dictionary_path", None)]

    def _dictionary_values(self):
        """(dictionaries_order, dictionaries_disabled) to save: the dictionaries listed,
        as ordered and ticked here, and what was saved for any that are not listed now.

        Built from the rows alone, a Settings saved while the folder could not be read -
        a drive not mounted yet, a folder renamed - wiped the order and every dictionary
        switched off, and they did not come back with the folder. A dictionary not
        listed stays in the order, after the listed ones, and stays off if it was."""
        listed = self._dictionary_order()
        order = listed + [path for path in (self.config.dictionaries_order or [])
                          if path not in listed]
        disabled = {path for path, check in self._dictionary_checks.items()
                    if not check.get_active()}
        disabled |= {path for path in (self.config.dictionaries_disabled or [])
                     if path not in self._dictionary_checks}
        return order, sorted(disabled)

    # ---- advanced ---------------------------------------------------------

    def _build_advanced(self):
        page = self._page()

        self.upscale = Gtk.CheckButton.new_with_label(
            "Upscale small captures before sending (improves OCR accuracy)")
        self.upscale.set_active(bool(self.config.upscale_small_captures))
        page.pack_start(self.upscale, False, False, 0)

        self.debug_captures = Gtk.CheckButton.new_with_label(
            "Save every image sent to ~/.cache/da-assistant/captures")
        self.debug_captures.set_active(bool(self.config.debug_save_captures))
        page.pack_start(self.debug_captures, False, False, 0)

        grid = Gtk.Grid(row_spacing=8, column_spacing=12)
        page.pack_start(grid, False, False, 0)

        self.hotkey_mode = self._combo()
        for value, text in (("auto", "automatic — best for this session"),
                            ("x11", "X11 key grabs"),
                            ("portal", "GlobalShortcuts portal"),
                            ("desktop", "the desktop's own keybindings"),
                            ("off", "off — no global shortcuts")):
            self.hotkey_mode.append(value, text)
        self.hotkey_mode.set_active_id(self.config.hotkey_mode or "auto")
        if self.hotkey_mode.get_active_id() is None:
            self.hotkey_mode.set_active_id("auto")
        self.hotkey_mode.set_tooltip_text(
            "How the keys in Settings > Shortcuts are bound. Automatic grabs them itself "
            "on X11, asks the GlobalShortcuts portal on KDE Plasma and GNOME, and "
            "otherwise writes them into the desktop's own keybindings. Choose another "
            "only if automatic gets it wrong.")
        grid.attach(self._label("Shortcuts by"), 0, 0, 1, 1)
        grid.attach(self.hotkey_mode, 1, 0, 1, 1)

        self.max_tokens = Gtk.SpinButton.new_with_range(256, 32768, 256)
        self.max_tokens.set_value(int(self.config.max_tokens or 4096))
        self.max_tokens.set_tooltip_text(
            "How long an answer may be. A model asked for a reasoning effort gets room to "
            "think on top of this, so its thinking cannot use up the answer's share.")
        grid.attach(self._label("Max response tokens"), 0, 1, 1, 1)
        grid.attach(self.max_tokens, 1, 1, 1, 1)

        self.reasoning_effort = self._combo()
        for value, text in (("none", "none — only where a model can switch it off"),
                            ("low", "low — fastest, cheapest"), ("medium", "medium"),
                            ("high", "high — thinks longest")):
            self.reasoning_effort.append(value, text)
        self.reasoning_effort.set_active_id(
            getattr(self.config, "reasoning_effort", "low") or "low")
        if self.reasoning_effort.get_active_id() is None:
            self.reasoning_effort.set_active_id("low")
        self.reasoning_effort.set_tooltip_text(
            "How hard models that always reason (GLM 5.3, Kimi K3, Claude's :thinking "
            "models...) think before answering. Low is fast and does well at "
            "translation, OCR and most questions; higher levels are slower and cost more "
            "thinking tokens. Each model gets the nearest level it offers. Models that "
            "reason only when asked are never sent it, since asking would switch their "
            "thinking on.\n\n"
            "None only works for models that support switching their thinking off. "
            "Those that cannot - GLM 5.3 and Kimi K3 among them - think at their lowest "
            "level instead.")
        grid.attach(self._label("Reasoning effort"), 0, 2, 1, 1)
        grid.attach(self.reasoning_effort, 1, 2, 1, 1)

        self.prompt_caching = self._combo()
        for value, text in (("off", "off"), ("5m", "for 5 minutes"), ("1h", "for 1 hour")):
            self.prompt_caching.append(value, text)
        self.prompt_caching.set_active_id(getattr(self.config, "prompt_caching", "off")
                                          or "off")
        if self.prompt_caching.get_active_id() is None:
            self.prompt_caching.set_active_id("off")
        self.prompt_caching.set_tooltip_text(
            "Claude models only: each request asks for the conversation so far to be "
            "kept, so that the next one in the same conversation - a follow-up, with "
            "the capture again - is read from the cache. Writing costs more than the "
            "input it keeps (1.25 times for five minutes, twice for an hour), and "
            "reading far less (a tenth). It pays in long conversations about a "
            "picture; on NanoGPT it is billed pay-as-you-go, outside a subscription.")
        grid.attach(self._label("Prompt caching"), 0, 4, 1, 1)
        grid.attach(self.prompt_caching, 1, 4, 1, 1)

        self.proxy_entry = Gtk.Entry(hexpand=True)
        self.proxy_entry.set_text(str(getattr(self.config, "proxy", "") or ""))
        self.proxy_entry.set_placeholder_text(
            "http://proxy:3128 or socks5h://proxy:1080 - empty: the system's")
        self.proxy_entry.set_tooltip_text(
            "Every request the app makes goes through this proxy - the models, the web "
            "search, attestation - except to this machine and its own network. "
            "socks5h:// has the proxy look names up itself, as an .onion address needs. "
            "Empty, the environment's proxy settings are used, if any.")
        self.proxy_entry.connect("changed", lambda _w: self._sync_proxy())
        grid.attach(self._label("Proxy"), 0, 3, 1, 1)
        grid.attach(self.proxy_entry, 1, 3, 1, 1)
        self.proxy_warning = Gtk.Label(xalign=0, wrap=True, max_width_chars=78)
        self.proxy_warning.get_style_context().add_class("warning-text")
        self.proxy_warning.set_no_show_all(True)
        page.pack_start(self.proxy_warning, False, False, 0)
        return page

    def proxy_problem(self):
        entry = getattr(self, "proxy_entry", None)
        return proxy_module.problem(entry.get_text()) if entry is not None else None

    def _proxy_unsaved(self):
        """Why a request from this dialog must wait: the proxy typed here is not the one
        in force. That one is set for the whole process, and every request reads it
        (proxy.py), so a test made now went the way the saved settings say - direct,
        from this machine's own address, with Tor typed and not yet saved."""
        entry = getattr(self, "proxy_entry", None)
        typed = entry.get_text().strip() if entry is not None else ""
        if typed != (getattr(self.config, "proxy", "") or "").strip():
            return ("The proxy was changed here and is not saved yet: save first, so that "
                    "this goes the way everything else will.")
        return None

    def _sync_proxy(self):
        problem = self.proxy_problem()
        self.proxy_warning.set_text(problem or "")
        self.proxy_warning.set_visible(bool(problem))
        if hasattr(self, "privacy_problems"):
            self._sync_privacy()

    # ---- connection test --------------------------------------------------

    def _on_test(self, _widget):
        import threading
        waiting = self._proxy_unsaved()
        if waiting:
            self.test_result.set_text(waiting)
            return
        # Tried out on a copy, with a client of its own. This used to write the staged
        # values into the live config and put the old ones back when the test returned -
        # so Save, clicked while it was still running, was undone a moment later, in
        # memory and then on disk by whatever saved next.
        staged = self._ready_to_send(self._staged())
        if staged is None:
            self.test_result.set_text("Nothing was sent.")
            return
        self.test_button.set_sensitive(False)
        self.test_result.set_text("Contacting the provider…")
        client = type(self.client)(staged)

        def worker():
            ok, message = client.test_connection()
            GLib.idle_add(self._show_test_result, ok, message)

        threading.Thread(target=worker, daemon=True).start()

    def _show_test_result(self, ok, message):
        if self._closed:
            return False
        self.test_result.set_text(("OK — " if ok else "Failed — ") + message)
        self.test_button.set_sensitive(True)
        return False

    def values(self):
        out = {key: entry.get_text().strip() for key, entry in self.entries.items()}
        for combo, provider_key in self.provider_combos.values():
            out[provider_key] = combo.get_active_id() or providers.NANOGPT
        out["upscale_small_captures"] = self.upscale.get_active()
        out["debug_save_captures"] = self.debug_captures.get_active()
        out["hotkey_mode"] = self.hotkey_mode.get_active_id() or "auto"
        out.update(self.shortcuts_page.values())
        out.update(self.notesnook_page.values())
        out["max_tokens"] = int(self.max_tokens.get_value())
        out["proxy"] = self.proxy_entry.get_text().strip()
        out["prompt_caching"] = self.prompt_caching.get_active_id() or "off"
        out["reasoning_effort"] = self.reasoning_effort.get_active_id() or "low"
        out["web_search_enabled"] = self.search_enabled.get_active()
        out["web_search_citations"] = self.search_citations.get_active()
        out["web_search_craft_query"] = self.search_craft.get_active()
        out["privacy_mode"] = self.privacy_enabled.get_active()
        out["privacy_strict"] = self.privacy_strict.get_active()
        out["tee_name_upstreams"] = self.tee_upstreams.get_active()
        out["dictionaries_dir"] = self.dictionaries_dir.get_text().strip()
        out["encyclopedia_enabled"] = self.encyclopedia_enabled.get_active()
        out["encyclopedia_dir"] = self.encyclopedia_dir.get_text().strip()
        out["encyclopedia_strict"] = self.encyclopedia_strict.get_active()
        out["encyclopedia_audience"] = self.encyclopedia_audience.get_active_id() or "adult"
        out["dictionaries_order"], out["dictionaries_disabled"] = self._dictionary_values()
        out["custom_actions"] = self._actions_value()
        # A key given to an action since taken out goes with it, so that the next
        # action in its slot does not inherit it.
        from ..hotkeys import CUSTOM_ACTIONS
        defined = {f"custom_{action['slot']}" for action in out["custom_actions"]}
        out["hotkeys"] = {name: key for name, key in (out.get("hotkeys") or {}).items()
                          if name not in CUSTOM_ACTIONS or name in defined}
        for key, (combo, _label) in self.search_combos.items():
            value = combo.get_active_id()
            if value:
                out[key] = value
        # Last, so the secrets set above (which let a confirmation for the old one go)
        # are in place before it: what is confirmed for plain http, with this dialog's
        # answers (_cleared).
        out["key_in_clear"] = self._cleared(self.config.detached(**out))
        return out
