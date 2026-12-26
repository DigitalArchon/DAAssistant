"""Main application: tray, action dispatch, and the operations."""

import os
import re
import unicodedata

from . import gtkcompat
from gi.repository import Gdk, GLib, Gtk

from . import (APP_ID, APP_NAME, clipboard, coredumps, errors, icon as app_icon, imaging,
                ipc, netguard, notices, proxy, models as catalogue,
                privacy as privacy_module, prompts, providers, recentguard, webkitguard)
from .capture import CANCELLED, CaptureManager
from .config import Config
from . import keychain
from .keychain import KeychainError
from .hotkeys import (ACTIONS, CUSTOM_ACTIONS, ENCYCLOPEDIA_ACTIONS, NOTES_ACTIONS,
                      HotkeyManager, custom_defined, labels as action_labels,
                      migrate as migrate_hotkeys, switched_off)
from .llm import LLMClient, LLMError
from .reference.encyclopedia import Encyclopedia
from .reference.dictionaries import Library
from .ui.dialogs import (CaptureReviewDialog, SettingsDialog, TextReviewDialog,
                         use_saved_key_there)
from .ui.tray import NO_TRAY, Tray

# How long quitting may take: what has not ended by then is left, and the process ends.
QUIT_SECONDS = 5

# The longest word in a major English dictionary:
# pneumonoultramicroscopicsilicovolcanoconiosis.
LONGEST_WORD = 45
# The most words Search Encyclopedia takes from the clipboard unasked: an article's
# title or a name, not a sentence.
FEW_WORDS = 6
# What is trimmed from the ends of what the clipboard holds: quotes and brackets.
ENCLOSING = " \"'()[]{}«»“”‘’"
# The boundaries str.splitlines recognises. Check before split() folds them into
# spaces, without making a list of every line on a large clipboard.
LINE_BREAK = re.compile(r"[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
# A bare domain such as example.org. Require two letters after the dot so that
# initials (U.S.A.) and decimals (3.14) still pass.
BARE_DOMAIN = re.compile(r"\b[\w-]+\.[^\W\d_]{2,}\b")


def few_words(text, most=FEW_WORDS, strip=ENCLOSING):
    """`text` as a word or a short phrase to search for, `strip` trimmed from its ends
    and its spaces made single - or None when it is not likely one: more than `most`
    words, a line break, a path, link, address or assignment, no letter at all, or a "word"
    longer than any English word. A paragraph copied an hour ago is not what the user
    wants searched for."""
    text = (text or "").strip()
    if LINE_BREAK.search(text):
        return None
    words = text.strip(strip).split()
    if not 0 < len(words) <= most or any(len(w) > LONGEST_WORD for w in words):
        return None
    phrase = " ".join(words)
    if any(c in phrase for c in "/\\@=") or BARE_DOMAIN.search(phrase):
        return None
    if not any(c.isalpha() for c in phrase):
        return None
    return phrase


# The most words Ask Encyclopedia takes from the clipboard unasked, and the marks that
# may be in them besides letters, digits and spaces: a question's punctuation.
QUESTION_WORDS = 25
QUESTION_MARKS = frozenset(".,;:!?'\"()-–—…‘’“”«»¿¡،؛؟。、「」『』，；：！？（）")


def a_question(text, most=QUESTION_WORDS):
    """`text` as a question to ask, its spaces made single and the quotes around it
    trimmed - or None when it is not likely one (few_words): more than `most` words,
    or a mark a question has no use for - a / or \\, @, #, <, =, {, $ and the like,
    the marks of code, a path, a link or an address."""
    phrase = few_words(text, most=most, strip=" \"“”‘’«»")
    if phrase is None or any(unicodedata.category(c)[0] not in "LMN" and c != " "
                             and c not in QUESTION_MARKS for c in phrase):
        return None
    return phrase


def one_word(text):
    """`text` as a single word to look up, its quotes, brackets and punctuation trimmed
    from its ends - or None when it is not likely one (few_words): a space or tab
    inside makes it two."""
    return few_words(text, most=1, strip=ENCLOSING + ".,;:!?")


def _open_chats():
    """Include encyclopedia readers, without loading WebKit just to check for chats."""
    from . import ui
    chat = getattr(ui, "chat", None)
    if chat is None:
        return []
    return [w for w in Gtk.Window.list_toplevels() if isinstance(w, chat.ChatWindow)]


class Assistant:
    def __init__(self, initial_action=None):
        """`initial_action` is done once the main loop runs: the app was started by a
        shortcut's --action, there being no instance running to hand it to."""
        # Before any worker thread exists: see collector.py.
        from . import collector
        collector.install()
        self.config = Config()
        # A keyring that did not answer in time (keychain.NotAnswering) is read again
        # once it does: unlocked, its password given after the app went on without it.
        self._keyring_pending = False
        keychain.when_answering(lambda: GLib.idle_add(self._keyring_answered))
        proxy.apply(self.config)
        self.client = LLMClient(self.config)
        # What private models' enclaves proved lately, for every private conversation to
        # share: a window opened soon after another need not ask again.
        self.attested = privacy_module.KeptAttestations()
        self._import_private_client()
        self.capture = CaptureManager()
        self.dictionaries = Library(self.config)
        self.encyclopedia = Encyclopedia(self.config)
        self._reader = None                 # the Search Encyclopedia window, while open
        self.hotkeys = HotkeyManager(self.config, self.dispatch,
                                     on_change=self._refresh_menu_keys)
        if initial_action:
            GLib.idle_add(self.dispatch, initial_action)
        self._action_items = {}
        self._notifier = notices.Notifier(APP_NAME)
        self._settings_dialog = None
        self._quitting = False
        # The review dialogs open now, each with how to bring what it says about where
        # its request goes up to date: see _watch_review.
        self._reviews = []

        self._load_css()

        # From here on a failure inside a GTK callback is something the user can see and
        # send back, rather than a traceback written to a stderr nobody is reading.
        errors.install(self.notify)

        self.service = ipc.Service(self.dispatch)
        self.is_primary = self.service.acquire()

        # Before the shortcuts start: a config from before they could be chosen keeps
        # the keys it had working.
        if self.is_primary:
            migrate_hotkeys(self.config)
        self.menu = self._build_menu()
        # After the menu: it shows each action's key as soon as it is bound. Only in
        # the instance that stays: a second one exits, and must not grab keys or
        # rewrite the desktop's keybindings on its way out.
        if self.is_primary:
            self.hotkeys.start()
        # Applies to every window the app opens: chat, settings, the selector.
        Gtk.Window.set_default_icon_name(app_icon.name())
        self.tray = Tray(APP_ID, APP_NAME, self.menu)
        # Asked a little later: a session that is still starting may not have its panel
        # - or the shell's extension - up yet.
        GLib.timeout_add_seconds(5, self._check_tray)

        self._tell_start()

    def _tell_start(self):
        """What the start has to say, in one notice: a config or proxy problem, the
        keyring's, and the first-run hint where nothing can be sent yet - but not while
        a locked keyring holds the keys back (they may well be there)."""
        # One notice for all of it: each notification replaces the last, so a keyring
        # problem shown first was gone the moment the first-run hint arrived.
        problems = []
        if self.config.load_error:
            problems.append(f"Config problem, using defaults: {self.config.load_error}")
        problems += self.config.load_warnings
        if proxy.refusal():
            problems.append(f"The proxy in Settings cannot be used, so nothing is sent "
                            f"until it can, or is taken out: {proxy.refusal()}")
        if self.config.keychain_error and self._keyring_waiting():
            # Locked, its prompt unanswered: the keys are read once it answers.
            problems.append(f"{self.config.keychain_error} The API keys kept in it are "
                            "used once it answers.")
        elif self.config.keychain_error and self._keyring_locked():
            # Locked, and not asked to unlock at the start: the first action that
            # needs a key asks for its password (_require_api_key).
            problems.append(f"{self.config.keychain_error} It asks for its password when "
                            "you first use the assistant.")
        elif self.config.keychain_error:
            problems.append(f"{self.config.keychain_error} API keys, and passwords in "
                            "addresses, cannot be kept between runs.")
        if providers.unready(self.config) and not self._keyring_locked():
            GLib.idle_add(self._first_run_hint, problems)
        elif providers.unready(self.config):
            # its keys may well be there, held back: not "no API key is set"
            GLib.idle_add(self._startup_notice, " ".join(problems))
        else:
            if problems:
                GLib.idle_add(self._startup_notice, " ".join(problems))
            self._warm_catalogue()

    # ---- setup ------------------------------------------------------------

    def _load_css(self):
        path = os.path.join(os.path.dirname(__file__), "ui", "style.css")
        if not os.path.exists(path):
            return
        provider = Gtk.CssProvider()
        try:
            provider.load_from_path(path)
        except GLib.Error as e:
            print(f"[ui] stylesheet failed to load: {e}")
            return
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        from .ui import tones
        tones.install()             # status colours for the theme in force, and kept so

    def _warm_catalogue(self):
        """Refresh the model catalogue in the background, if it is stale.

        An image query asks it whether the answering text model accepts images, and
        must not wait on the network to find out (models.accepts_images).
        """
        import threading

        def worker():
            for provider in self._catalogue_providers():
                try:
                    catalogue.fetch(self.config, provider=provider.id)
                except Exception as e:
                    print(f"[models] catalogue not refreshed: {e}")
            # Whether the answering model can see is read from it: a review dialog
            # opened before it came may be planning a reading that is no longer needed.
            GLib.idle_add(self._refresh_reviews)

        threading.Thread(target=worker, daemon=True).start()

    def _catalogue_providers(self):
        """The providers whose model lists are worth fetching now. In Privacy Mode only
        those of its private models - nano-gpt's, which lists the private models,
        Tinfoil's and Chutes' (whose lists are fetched without a key): every request
        goes there, and asking the others for theirs - with their keys - would contact
        services the mode promises to leave alone."""
        if self.config.privacy_mode:
            used = []
            for key in ("private_text_model", "private_premium_model",
                        "private_vision_model"):
                service = privacy_module.service_of(getattr(self.config, key, "") or "")
                kind = service if service in providers.KINDS else providers.NANOGPT
                if kind not in used:
                    used.append(kind)
            return [providers.get(self.config, kind) for kind in used]
        return list(providers.in_use(self.config))

    def _check_tray(self):
        """Say so when nothing on this desktop will show the tray icon: the app would
        otherwise seem not to have started at all."""
        if self.tray.unseen():
            self.notify(NO_TRAY, urgency="normal")
        return False

    def _first_run_hint(self, problems=()):
        hint = (f"{providers.unready(self.config) or 'Not set up yet.'} "
                f"Settings are in the tray menu.")
        self.notify(" ".join([*problems, hint]), urgency="normal" if problems else "low")
        return False

    def _startup_notice(self, message):
        self.notify(message, urgency="normal")
        return False

    def _import_private_client(self):
        """Check Tinfoil's client off the main loop for the active set of models.

        Even a new install has private/ models filled in. Checking them while
        Privacy Mode is off kept some 1,200 unused modules in the tray process.
        """
        if self.config.privacy_mode:
            needs = any(privacy_module.needs_tinfoil(getattr(self.config, key, ""))
                        for key in ("private_text_model", "private_premium_model",
                                    "private_vision_model"))
        else:
            needs = any(getattr(self.config, key, "") == providers.TINFOIL
                        for _model, key in providers.ROLES.values())
        if needs:
            from . import sealed
            if sealed.known() is None:
                sealed.check()

    def _keyring_waiting(self):
        waiting = getattr(self.config.keychain, "waiting", None)
        return bool(waiting()) if callable(waiting) else False

    def _keyring_locked(self):
        locked = getattr(self.config.keychain, "locked", None)
        return bool(locked()) if callable(locked) else False

    def _keyring_answered(self):
        """The keyring has answered a call it was given up on (keychain.when_answering):
        unlocked once the app had gone on without it. The keys kept in it are read
        again (Config.secrets_again), and used from now on - but not while Settings is
        open: its fields are what the config had as it opened, and a Save would then
        take each key out that the keyring has just given back. Read once it closes.
        An idle callback."""
        if getattr(self, "_settings_dialog", None) is not None:
            self._keyring_pending = True
            return False
        self._keyring_pending = False
        if not self.config.secrets_again():
            return False
        proxy.apply(self.config)
        if not providers.unready(self.config):
            self._warm_catalogue()
        self._refresh_reviews()
        self._settings_changed_in_chats()
        self.notify("The keyring has answered: the API keys kept in it are used now.")
        return False

    def _build_menu(self):
        menu = Gtk.Menu()
        self._action_items = {}
        for name, label, _suggested in ACTIONS:
            item = Gtk.MenuItem(label=label)
            item.connect("activate", lambda _w, n=name: self.dispatch(n))
            menu.append(item)
            self._action_items[name] = item
            if name == "ask_anything":
                # First, and on its own: a conversation with nothing captured.
                menu.append(Gtk.SeparatorMenuItem())

        menu.append(Gtk.SeparatorMenuItem())

        self.premium_item = Gtk.CheckMenuItem(label="Use premium text model")
        self.premium_item.set_active(bool(self.config.use_premium))
        self.premium_item.connect("toggled", self._on_premium_toggled)
        menu.append(self.premium_item)

        self.privacy_item = Gtk.CheckMenuItem(label="Privacy Mode (TEE models only)")
        self.privacy_item.set_active(bool(self.config.privacy_mode))
        self._privacy_handler = self.privacy_item.connect("toggled",
                                                          self._on_privacy_toggled)
        menu.append(self.privacy_item)

        settings_item = Gtk.MenuItem(label="Settings…")
        settings_item.connect("activate", lambda _w: self.show_settings())
        menu.append(settings_item)

        diagnostics_item = Gtk.MenuItem(label="Diagnostics…")
        diagnostics_item.connect("activate", lambda _w: self.show_diagnostics())
        menu.append(diagnostics_item)

        menu.append(Gtk.SeparatorMenuItem())

        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", lambda _w: self.quit())
        menu.append(quit_item)

        menu.show_all()
        self._sync_optional_items()
        self._sync_custom_items()
        return menu

    def _refresh_menu_keys(self):
        """Each action's key beside it in the menu, as bound now - in the portal's
        case, as the desktop says it bound it."""
        named = action_labels(self.config)
        for name, _label, _suggested in ACTIONS:
            item = self._action_items.get(name)
            if item is None:
                continue
            label = named.get(name, name)
            key = self.hotkeys.trigger_label(name)
            item.set_label(f"{label}\t{key}" if key else label)
        self._warn_lost_shift()

    def _warn_lost_shift(self):
        """Once a run: GNOME holds shortcuts that no key press matches, as 3.4.0 left
        them (hotkeys.shift_lost) - said, with where to change them, since nothing the
        app sends now will make GNOME ask again."""
        problems = getattr(self.hotkeys, "problems", None)
        if not isinstance(problems, dict):
            return
        lost = [name for name, problem in problems.items()
                if str(problem).startswith("GNOME holds")]
        if not lost or getattr(self, "_lost_shift_said", False):
            return
        self._lost_shift_said = True
        from . import shortcuts
        keys = ", ".join(shortcuts.label(self.hotkeys.wanted[name]) for name in lost
                         if name in self.hotkeys.wanted)
        self.notify(f"GNOME keeps {keys} as keys no press matches (set by version 3.4.0). "
                    f"Change them in GNOME's Settings > Apps > DA Assistant.",
                    urgency="normal")

    def _sync_custom_items(self):
        """The user's own actions in the menu, under their own names; slots with none
        are not shown."""
        defined = custom_defined(self.config)
        named = action_labels(self.config)
        for name in CUSTOM_ACTIONS:
            item = self._action_items.get(name)
            if item is not None:
                item.set_label(named[name])
                item.set_visible(name in defined)

    def _sync_optional_items(self):
        """The encyclopedia's items and Ask Your Notes, in the menu while they are on."""
        off = switched_off(self.config)
        for name in (*ENCYCLOPEDIA_ACTIONS, *NOTES_ACTIONS):
            if name in self._action_items:
                self._action_items[name].set_visible(name not in off)

    # ---- helpers ----------------------------------------------------------

    def notify(self, message, urgency="low"):
        """Replace the previous notification rather than stacking a new one - sent
        without waiting for the notification server (notices.py)."""
        notifier = getattr(self, "_notifier", None)
        if notifier is not None and notifier.show(message, urgency):
            return
        print(f"[{APP_NAME}] {message}")

    def _on_premium_toggled(self, widget):
        self.config.use_premium = widget.get_active()
        self._refresh_reviews()
        try:
            self.config.save()
        except OSError as e:
            self.notify(f"Could not save settings: {e}", urgency="normal")
            return
        self.notify(f"Text model: {self.config.active_text_model()}")

    def _on_privacy_toggled(self, widget):
        self.config.privacy_mode = widget.get_active()
        self._import_private_client()
        self._refresh_reviews()
        unsaved = ""
        try:
            self.config.save()
        except OSError as e:
            # In force all the same, open conversations included. Going back on it here
            # left Privacy Mode on for new conversations, the tray ticked, and the open
            # ones sending their next message - a web search too - to the ordinary
            # models.
            unsaved = f" Not saved ({e}): this holds until the app quits."
        if not self.config.privacy_mode:
            self._release_privacy_holds()
            self.notify("Privacy Mode off for new conversations. Open private "
                        "conversations stay private until they are closed." + unsaved)
            return
        found = privacy_module.problems(self.config, wait=False)
        held = self._make_open_windows_private()
        if found:
            self.notify("Privacy Mode is on, but cannot be used yet: " + " ".join(found)
                        + " Choose models in Settings > Privacy."
                        + (f" {held[1]} open conversation{'s' if held[1] != 1 else ''} "
                           f"will send nothing until then." if held[1] else "") + unsaved,
                        urgency="normal")
            return
        answers = (self.config.private_premium_model if self.config.use_premium
                   else self.config.private_text_model)
        upgraded = held[0]
        self.notify(f"Privacy Mode on: {answers} answers and "
                    f"{self.config.private_vision_model} reads images, each attested "
                    f"before anything is sent. Web search is off."
                    + (f" {upgraded} open conversation{'s go' if upgraded != 1 else ' goes'} "
                       f"private from {'their' if upgraded != 1 else 'its'} next message."
                       if upgraded else "") + unsaved,
                    urgency="normal" if unsaved else "low")

    def _make_open_windows_private(self):
        """Privacy Mode switched on: every open conversation goes private from its next
        message (ChatWindow.go_private) - the encyclopedia's kept reader among them, so
        a citation followed from a private answer is read and asked about privately.
        One whose private models cannot be used holds its Send instead, never falling
        back to the ordinary models. Returns (made private, held)."""
        upgraded = held = 0
        for window in _open_chats():
            if window.privacy is not None or window._destroyed:
                continue
            try:
                session = privacy_module.PrivacySession.start(
                    self.config, uses=window.privacy_uses(), wait=False,
                    kept=getattr(self, "attested", None))
            except privacy_module.PrivacyError as e:
                window.hold_for_privacy(str(e).removesuffix(" Nothing was sent."))
                held += 1
                continue
            upgraded += window.go_private(session)
        return upgraded, held

    def _settings_changed_in_chats(self):
        """Every open conversation names the model its next message goes to, and offers
        the search, as the settings now have them (ChatWindow.settings_changed)."""
        for window in _open_chats():
            window.settings_changed()

    def _release_privacy_holds(self):
        for window in _open_chats():
            window.release_privacy_hold()

    def _sync_privacy_item(self):
        """Settings can change privacy_mode too; keep the tray's tick honest without
        firing its handler, which would save and notify a second time."""
        self.privacy_item.handler_block(self._privacy_handler)
        try:
            self.privacy_item.set_active(bool(self.config.privacy_mode))
        finally:
            self.privacy_item.handler_unblock(self._privacy_handler)

    def _start_privacy(self, uses=("text", "vision")):
        """This operation's PrivacySession, None when Privacy Mode is off, or False when
        it is on and cannot be honoured - in which case the user has been told, and the
        operation must not go ahead on the ordinary models instead. `uses` is which of
        the private models the operation needs; see PrivacySession."""
        try:
            return privacy_module.PrivacySession.start(
                self.config, uses=uses, wait=False, kept=getattr(self, "attested", None))
        except privacy_module.PrivacyError as e:
            self.notify(str(e), urgency="normal")
            return False

    def _watch_review(self, dialog, route, uses, plan_for):
        """Keep what a review dialog says about where its request goes true until Send.

        `route` is the dialog's {"privacy": session or None}, which its on_confirm sends
        with. Switching Privacy Mode on while the dialog is open makes the request
        private - here, at once, so the dialog says so before Send rather than after -
        and switching it off leaves an opened private request private, as
        _confirm_privacy always has. `uses()` is which private models it needs, and
        `plan_for(privacy)` names the models - as a list, or as a function of whether
        the search box is ticked, for a route that turns on it (see _capture_plan).
        """
        def refresh():
            privacy, refused = route["privacy"], None
            if privacy is not None and self.config.privacy_mode and \
                    not privacy.matches(self.config):
                # Strict, a model or the key changed in Settings before Send: the
                # request goes with the settings as they are now (_confirm_privacy).
                privacy = route["privacy"] = None
            if privacy is None and self.config.privacy_mode:
                try:
                    privacy = route["privacy"] = privacy_module.PrivacySession.start(
                        self.config, uses=uses(), wait=False,
                        kept=getattr(self, "attested", None))
                except privacy_module.PrivacyError as e:
                    refused = (str(e).removesuffix(" Nothing was sent.")
                               + " Nothing will be sent until you choose models that "
                                 "can be used in Settings > Privacy, or switch Privacy "
                                 "Mode off.")
            plan = None if refused else plan_for(privacy)
            dialog.set_route(privacy, plan, refused)
            if privacy is not None and not refused:
                # The models the plan names, attested while the dialog is read rather than
                # at Send. A private request never searches: read unticked.
                named = plan(False) if callable(plan) else plan
                privacy.attest_ahead([model for model, _job in named or []])

        self._reviews.append(refresh)
        dialog.connect("destroy", lambda _w: self._reviews.remove(refresh))
        # Once now, too: a dialog made again by Re-crop is given the route as it was
        # when the crop began, and Privacy Mode or the settings may have changed since.
        refresh()

    def _refresh_reviews(self):
        """Privacy Mode, the premium option or the settings changed: every open review
        dialog says again where its request goes."""
        for refresh in list(getattr(self, "_reviews", ())):
            refresh()

    def _confirm_privacy(self, privacy, uses=("text", "vision")):
        """The session to send with, decided at Send. Privacy only ever tightens here:
        a dialog opened in Privacy Mode sends privately even if it was switched off
        since, and one opened outside it is upgraded if it was switched on - nothing
        has been sent yet, so it is not too late. And a session the settings have moved
        on from - Strict switched on, a private model changed - is made again from
        them, since nothing has gone with it yet either."""
        if privacy is not None:
            if not self.config.privacy_mode or privacy.matches(self.config):
                return privacy
        return self._start_privacy(uses)

    def dispatch(self, action):
        if getattr(self, "_quitting", False):
            return False                    # a key or --action as the app ends
        if getattr(self.hotkeys, "captured", None) and self.hotkeys.captured(action):
            return False                    # a key Settings > Shortcuts was waiting for
        handler = {
            "ask_anything": self.ask_anything,
            "translate_text": self.translate_text,
            "ocr_translate": self.ocr_translate,
            "query_text": self.query_text,
            "query_image": self.query_image,
            "ocr_only": self.ocr_only,
            "look_up_word": self.look_up_word,
            "search_encyclopedia": self.search_encyclopedia,
            "ask_encyclopedia": self.ask_encyclopedia,
            "ask_notes": self.ask_notes,
            "settings": self.show_settings,
            "diagnostics": self.show_diagnostics,
            **{name: (lambda n=name: self.run_custom_action(n)) for name in CUSTOM_ACTIONS},
        }.get(action)
        if handler is None:
            self.notify(f"Unknown action: {action}")
            return False
        if action in ENCYCLOPEDIA_ACTIONS and not self.config.encyclopedia_enabled:
            # A desktop binding installed while it was on, or --action by hand.
            self.notify("The encyclopedia is off - turn it on in Settings > Reference",
                        urgency="normal")
            return False
        if action in NOTES_ACTIONS and not self.config.notesnook_enabled:
            self.notify("Notesnook is off - turn it on in Settings > Notesnook",
                        urgency="normal")
            return False
        handler()
        return False

    def _open_chat(self, title, prompt, display, image_base64=None, first_model=None,
                   image_first=True, web_search=None, preflight=None, system=None,
                   privacy=None, screenshot=None, plain_display=None):
        """`plain_display`, with a preflight whose `display` says it is under way, is
        what the question shows should it fail or be stopped."""
        from .ui.chat import ChatWindow
        first = {"role": "user", "content": prompt, "display": display}
        if plain_display is not None:
            first["plain_display"] = plain_display
        ChatWindow(
            self, title, [first],
            image_base64=image_base64, first_model=first_model,
            image_first=image_first, autostart=True,
            web_search=web_search, preflight=preflight, system=system,
            privacy=privacy, screenshot=screenshot)

    def _answer_role(self):
        """Which model answers a conversation: the premium one when the premium option
        is on, else the text model - private versions of each in Privacy Mode."""
        return "premium" if self.config.use_premium else "text"

    def _require_api_key(self):
        """Whether every provider in use can be sent to: its address set, and its key
        if it wants one. Settings are opened when not. Keys a locked keyring held back
        at the start are asked for now, the user having asked for something that needs
        them: its prompt for the password, once (keychain.users_own); once answered, the
        keys are read and used (_keyring_answered)."""
        missing = providers.unready(self.config)
        if not missing:
            return True
        if self.config.keychain_error and self._keyring_locked():
            with keychain.users_own():
                self.config.secrets_again()
            missing = providers.unready(self.config)
            if not missing:
                return True
            if self.config.keychain_error:
                self.notify(self.config.keychain_error, urgency="normal")
                return False
        self.notify(missing, urgency="normal")
        self.show_settings()
        return False

    # ---- capture plumbing -------------------------------------------------

    def _start_capture(self, title, ask_prompt, build, web_search_default=None,
                       transcribe_first=False, system=None, answer_by_text=False,
                       image=None, language=None, prompt_default=None,
                       offer_search=True):
        """Capture -> review -> send. `build(prompt)` returns (prompt_text, display).
        `image`, a picture from the clipboard, is reviewed in place of a capture.
        `language`, a {"language": ...} the operation's build and `system` - which may
        then be a function - read, makes the dialog offer "Translate into" and fills it
        in at Send. `prompt_default` is the question box's text to start with.
        `offer_search` False leaves the search box off the review dialog: OCR's first
        request is the vision model's transcription, and a query could be made only
        from its instructions. Its follow-ups can still be searched, from the chat
        window.

        The first step goes to the model chosen for its job, and the conversation then
        belongs to the answering model - text or premium, private versions of each in
        Privacy Mode - which the chat window's model menu can change at any message. The
        capture stays with the conversation throughout: see ChatWindow.

          OCR (neither flag)  the vision model transcribes; that is the first answer,
                              pure transcription, and follow-ups go to the answering
                              model.
          transcribe_first    the vision model transcribes, and the answering model
                              works on the text. See _transcribe_preflight.
          answer_by_text      the answering model answers a question about the image.
                              See _image_answer.
        """
        if image is None and self.capture.busy() and not self.capture.let_go_if_stuck():
            # A shortcut pressed again while the picker is up: the one open is brought
            # forward, rather than a second picker opened over it - unless it is the
            # desktop's, up a while: then it is let go of, and a new one begins.
            self.capture.present()
            return
        if not self._require_api_key():
            return
        uses = self._capture_uses(answer_by_text)
        privacy = self._start_privacy(uses)
        if privacy is False:
            return

        def on_error(message):
            if message == CANCELLED:
                return
            self.notify(f"Screenshot failed: {message}", urgency="normal")
            print(f"[capture] {message}")

        def on_image(image):
            self._review_capture(image, title, ask_prompt, build, on_error,
                                 web_search_default, transcribe_first, system, privacy,
                                 answer_by_text, language, prompt_default, offer_search)

        if image is not None:
            on_image(image)             # a picture from the clipboard: nothing to capture
        else:
            self.capture.select_region(on_image, on_error)

    def _review_capture(self, image, title, ask_prompt, build, on_error,
                        web_search_default=None, transcribe_first=False, system=None,
                        privacy=None, answer_by_text=False, language=None,
                        prompt_default=None, offer_search=True):
        def on_recrop(original, state=None):
            from .capture import CropDialog
            state = state or {}
            if language is not None and state.get("language"):
                language["language"] = state["language"]

            def review_again(picture):
                # The review as it was left: the question typed, the search ticked and
                # the language chosen come back with the new crop. And the route as it
                # stands: a dialog made private since it opened stays private.
                self._review_capture(
                    picture, title, ask_prompt, build, on_error,
                    state.get("web_search", web_search_default), transcribe_first,
                    system, route["privacy"], answer_by_text, language,
                    state.get("prompt") or prompt_default, offer_search)

            def crop_failed(message):
                # Cancelling the crop goes back to the review it came from, capture and
                # all, rather than dropping both without a word.
                if message == CANCELLED:
                    review_again(original)
                else:
                    on_error(message)

            CropDialog(original, review_again, crop_failed, title=f"{title} — re-crop")

        route = {"privacy": privacy}
        dialog = None                   # read by on_confirm, once it has been made

        def on_confirm(image, image_base64, info, prompt, web_search):
            if info.get("debug_path"):
                print(f"[capture] sent image saved to {info['debug_path']}")
            session = self._confirm_privacy(route["privacy"],
                                            self._capture_uses(answer_by_text))
            if session is False:
                return
            if language is not None and dialog is not None:
                language["language"] = dialog.target_language() or language["language"]
            chosen_system = system() if callable(system) else system
            # What the chat window shows and saves: the crop as taken, not the copy
            # scaled for the model. Held in memory only; see ChatWindow.
            screenshot = imaging.screenshot_png(image)
            if answer_by_text:
                self._image_answer(title, image_base64, prompt, web_search, session,
                                   screenshot)
                return
            prompt_text, display = build(prompt)
            if transcribe_first:
                # The preflight transcribes, and the answering model translates the
                # text. The image stays with the conversation, for a follow-up that
                # needs it, but the translation itself is given only the text.
                self._open_chat(
                    title, prompt_text, display, image_base64=image_base64,
                    image_first=False, web_search=web_search, system=chosen_system,
                    preflight=self._transcribe_preflight(image_base64, build),
                    privacy=session, screenshot=screenshot,
                    plain_display=build(None, plain=True)[1])
            else:
                # OCR: the vision model's transcription is the first answer, and the
                # answering model takes the follow-ups.
                reader = session.vision_model if session else self.config.model("vision")
                self._open_chat(title, prompt_text, display,
                                image_base64=image_base64, first_model=reader,
                                web_search=web_search, system=chosen_system,
                                privacy=session, screenshot=screenshot)

        def plan_for(session):
            # A function of the search box, which the dialog calls as it is ticked: a
            # question to a model that sees takes the vision model in only for a search.
            return lambda web_search: self._capture_plan(
                transcribe_first, answer_by_text, session, web_search)

        dialog = CaptureReviewDialog(image, title, self.config, on_confirm,
                                     ask_prompt=ask_prompt, on_recrop=on_recrop,
                                     web_search_default=web_search_default,
                                     privacy=privacy, plan=plan_for(privacy),
                                     language=language and language["language"],
                                     prompt_default=prompt_default,
                                     offer_search=offer_search)
        self._offer_lookups(getattr(dialog, "prompt_view", None))
        self._watch_review(dialog, route, lambda: self._capture_uses(answer_by_text),
                           plan_for)

    def _capture_uses(self, answer_by_text):
        """Which private models a capture needs, were it private: the vision model for
        its first step, and the answering model for what follows - but a question to a
        private model that sees needs no reading of the capture, since a private request
        never searches, so the vision model is not attested for it. Should a follow-up
        go to a model that cannot see, the window enlists the vision model then."""
        answer = self._answer_role()
        if answer_by_text and self.config.privacy_mode:
            model = {"text": self.config.private_text_model,
                     "premium": self.config.private_premium_model}[answer].strip()
            if catalogue.accepts_images(self.config, model or
                                        self.config.private_text_model.strip()):
                return (answer,)
        return ("vision", answer)

    def _capture_plan(self, transcribe_first, answer_by_text, privacy, web_search=False):
        """[(model, what it does)] for this capture, in order: for the review dialog to
        say, before anything is sent, which models the capture goes to. The same
        choices as the operations themselves make - _image_answer's among them."""
        reader = privacy.vision_model if privacy else self.config.model("vision")
        answerer = self._image_answerer(privacy)
        if transcribe_first:
            return [(reader, "reads the text"), (answerer, "translates it")]
        if not answer_by_text:
            return [(reader, "transcribes the text")]
        if catalogue.accepts_images(self.config, answerer):
            if web_search:
                return [(reader, "reads the text for the search"),
                        (answerer, "answers, seeing the image")]
            return [(answerer, "answers, seeing the image")]
        return [(reader, "reads and describes the image"),
                (answerer, "answers from that reading")]

    def _image_answerer(self, privacy):
        """The model that answers: see _answer_role."""
        if privacy is not None:
            return privacy.model_for(self._answer_role())
        return self.config.model(self._answer_role())

    def _image_answer(self, title, image_base64, question, web_search, privacy,
                      screenshot=None):
        """Answer a question about a capture with the answering model.

        If that model accepts images, it is given the image itself, and nothing else
        sees the capture - unless the question is to be searched on the web, which
        cannot see the image: then the OCR model reads it first, for the search and
        for beside the question (see _read_preflight). If it does not accept images - or
        the catalogue does not list it - the vision model reads the image first,
        transcribing its text and describing what it shows, and the answering model
        answers from that reading. Either way the capture stays with the conversation,
        so a follow-up sent to a model that can see is given it.
        """
        language = self.config.default_language
        answerer = self._image_answerer(privacy)

        def system_for(transcribed):
            # Chosen at each message by whether its model sees (ChatWindow's
            # _request_system): the conversation can move to one that cannot, or back.
            return lambda sees: (prompts.query_image_system(language, transcribed)
                                 if sees else prompts.query_described_system(language))

        if catalogue.accepts_images(self.config, answerer):
            self._open_chat(
                title, prompts.query_image(question), question,
                image_base64=image_base64, web_search=web_search,
                system=system_for(transcribed=web_search),
                preflight=self._read_preflight(
                    image_base64,
                    lambda q, extracted=None: (prompts.query_image(q, extracted), q),
                    question) if web_search else None,
                privacy=privacy, screenshot=screenshot)
            return
        reader = privacy.vision_model if privacy else self.config.model("vision")
        self._open_chat(
            title, question, f"{question}\n\n_Reading the image with {reader}…_",
            plain_display=question, image_base64=image_base64, image_first=False,
            web_search=web_search, system=system_for(transcribed=True),
            preflight=self._describe_preflight(image_base64, question),
            privacy=privacy, screenshot=screenshot)

    # The preflights below are run by the chat window, with the privacy session and the
    # search setting of the request they run for (ChatWindow._preflight): never ones of
    # their own, fixed when they were made. One that failed or was stopped is made again
    # with the next request, and by then the window may have gone private - the capture
    # must then go only to the session's vision model, as everything else does.

    def _describe_preflight(self, image_base64, question):
        """The vision model reads the image for a text model that cannot see it: the
        text, verbatim, and a description of the rest. Shown under the question, so the
        reader can see what the answer was given to work from."""
        def preflight(cancel, status, privacy=None, web_search=False):
            status("Reading and describing the image…")
            if privacy is None:
                reader = self.config.model("vision")
                reading = self.client.complete(
                    reader, [{"role": "user", "content": prompts.IMAGE_BRIEF}],
                    image_base64=image_base64, cancel=cancel)
            else:
                reader = privacy.vision_model
                privacy.enlist(reader)
                reading = self.client.complete(
                    reader, [{"role": "user", "content": prompts.IMAGE_BRIEF}],
                    image_base64=image_base64, cancel=cancel, privacy=privacy,
                    status=status)
            if cancel.is_set():
                return None
            reading = (reading or "").strip()
            if not reading:
                raise LLMError("The vision model returned nothing about the image",
                               model=reader)
            shown = "\n".join(f"> {line}" for line in reading.splitlines()[:40])
            return {"content": prompts.query_described(question, reading),
                    "display": f"{question}\n\n_Read from the image by {reader}:_\n\n"
                               f"{shown}",
                    "search_query": f"{question} {prompts.excerpt(reading)}".strip(),
                    # The chat window keeps it, so a later follow-up to a model that
                    # cannot see is not sent to the vision model a second time.
                    "reading": reading}

        return preflight

    def _ocr(self, image_base64, cancel, status, privacy):
        """The OCR model's reading of a capture: the session's vision model in Privacy
        Mode, attested and checked like any other private request."""
        if privacy is None:
            return self.client.complete(
                self.config.model("vision"),
                [{"role": "user", "content": prompts.OCR}],
                image_base64=image_base64, cancel=cancel)
        privacy.enlist(privacy.vision_model)
        return self.client.complete(
            privacy.vision_model, [{"role": "user", "content": prompts.OCR}],
            image_base64=image_base64, cancel=cancel, privacy=privacy, status=status)

    def _transcribe_preflight(self, image_base64, build):
        """Vision model transcribes, then the text model does the real work.

        Two stages, because doing it in one vision pass is worse in practice: the cheap,
        accurate OCR models are usually poor translators, so the transcription and the
        translation want different models.

        Note that a question about an image does not go through here. Splitting that one
        costs more than it saves: whatever the transcription failed to mention is simply
        gone by the time anything reasons about it, so it gets its own vision model and
        the image itself. See query_image.
        """
        def preflight(cancel, status, privacy=None, web_search=False):
            status("Reading text from the image…")
            extracted = self._ocr(image_base64, cancel, status, privacy)
            if cancel.is_set():
                return None
            extracted = (extracted or "").strip()
            if not extracted or extracted.upper().startswith("NO TEXT FOUND"):
                raise LLMError("No readable text was found in the selection")
            prompt_text, display = build(extracted)
            # The window keeps the transcription as the capture's reading: it is in the
            # conversation, in the turn built from it, so a follow-up to a model that
            # cannot see does not send the capture to the vision model a second time.
            return {"content": prompt_text, "display": display, "reading": extracted}

        return preflight

    def _read_preflight(self, image_base64, build, question):
        """Read the image with the OCR model, and put the text beside the question.

        Made only for a question to be searched on the web (_image_answer): a search
        cannot see the image at all, so without this it could only search for the
        question. Once made, the reading goes beside the question as well - a literal
        reading from a model doing nothing else keeps an error code, a version or a
        stack frame exact. Without a search, a model that sees reads the capture itself
        and is asked nothing twice.

        Unlike _transcribe_preflight this adds to the request rather than replacing it:
        the image still goes to the model that answers. If nothing readable comes back,
        or the reading fails, the question goes out unchanged and the picture speaks for
        itself: the model answering has it, and only the search is the poorer. Made
        again for a request that no longer searches, it is not needed, and nothing is
        read.
        """
        def preflight(cancel, status, privacy=None, web_search=False):
            if not web_search:
                return None
            status("Reading the text in the image…")
            try:
                extracted = self._ocr(image_base64, cancel, status, privacy)
            except (LLMError, privacy_module.PrivacyError) as e:
                if cancel.is_set():
                    return None
                errors.record(f"Reading a capture's text for the search failed: {e}")
                status(f"The text in the image could not be read for the search ({e}); "
                       f"searching for the question alone")
                return None
            if cancel.is_set():
                return None
            extracted = (extracted or "").strip()
            if not extracted or extracted.upper().startswith("NO TEXT FOUND"):
                return None
            prompt_text, display = build(question, extracted)
            # The query is built from the two things worth searching for, rather than
            # read back out of the prompt: the prompt carries labels the model needs and
            # a search engine trips over. See websearch.query_from.
            return {"content": prompt_text, "display": display,
                    "search_query": f"{question} {prompts.excerpt(extracted)}".strip()}

        return preflight

    def _start_clipboard(self, title, ask_prompt, build, web_search_default=None,
                         system=None, job="answers", source="clipboard", picture=None,
                         language=None):
        """Clipboard -> review -> send, to the answering model; `job` is what it does
        with the text, for the review dialog to say ("translates it").

        `source` "selection" reads the highlighted text instead of the clipboard. A
        picture on the clipboard goes to `picture(image)` - the operation's image twin,
        reviewed as a capture would be - rather than being refused."""
        if not self._require_api_key():
            return
        if source == "selection":
            text = clipboard.get_selection()
            if not text:
                hint = clipboard.unreadable_hint(selection=True)
                if clipboard.read_too_much(selection=True):
                    self.notify(hint, urgency="normal")     # there was, and too much
                else:
                    self.notify("Nothing is highlighted. Select some text first"
                                + (f". {hint}" if hint else ""), urgency="normal")
                return
            kind = "text"
        else:
            text, kind = clipboard.get_text()
        if kind == "image" and picture is not None:
            image = clipboard.get_image()
            if image is not None:
                picture(image)
                return
        privacy = self._start_privacy((self._answer_role(),))
        if privacy is False:
            return
        if kind != "text":
            message = {
                "image": "The clipboard holds an image, not text",
                "file": "The clipboard holds a file, not text",
            }.get(kind, "The clipboard is empty")
            if kind == "empty":
                # It may well not be: see clipboard.unreadable_hint.
                hint = clipboard.unreadable_hint()
                if hint:
                    message = f"Could not read the clipboard. {hint}"
            self.notify(message, urgency="normal")
            return

        route = {"privacy": privacy}
        dialog = None                   # read by on_confirm, once it has been made

        def on_confirm(edited_text, prompt, web_search):
            session = self._confirm_privacy(route["privacy"], (self._answer_role(),))
            if session is False:
                return
            if language is not None and dialog is not None:
                language["language"] = dialog.target_language() or language["language"]
            prompt_text, display = build(edited_text, prompt)
            self._open_chat(title, prompt_text, display, web_search=web_search,
                            system=system() if callable(system) else system,
                            privacy=session)

        def plan_for(session):
            return [(self._image_answerer(session), job)]

        dialog = TextReviewDialog(text, title, on_confirm, ask_prompt=ask_prompt,
                                  config=self.config,
                                  web_search_default=web_search_default,
                                  privacy=privacy, plan=plan_for(privacy),
                                  language=language and language["language"])
        self._offer_lookups(getattr(dialog, "textview", None),
                            getattr(dialog, "prompt_view", None))
        self._watch_review(dialog, route, lambda: (self._answer_role(),), plan_for)

    # ---- the five operations ---------------------------------------------

    def ask_anything(self):
        """A conversation with nothing captured: the user types, and can attach pictures
        and text files as they go. Answered like any other - by the answering model,
        privately in Privacy Mode - and searched only if web search is on by default."""
        if not self._require_api_key():
            return
        privacy = self._start_privacy((self._answer_role(),))
        if privacy is False:
            return
        from .ui.chat import ChatWindow
        ChatWindow(self, "Ask anything", [],
                   system=prompts.ask_anything_system(self.config.default_language),
                   privacy=privacy)

    def ocr_only(self):
        # Same reasoning as translation: transcription reads the image in front of it,
        # so a search cannot contribute. Still available per request and for follow-ups.
        self._start_capture(
            "OCR", ask_prompt=False,
            build=lambda _p: (prompts.OCR,
                              "_Transcribe all text in the selected region._"),
            web_search_default=False, offer_search=False)

    def ocr_translate(self, image=None):
        # The language this request is translated into: the dialog's "Translate into",
        # which starts on the setting, fills it in at Send.
        chosen = {"language": self.config.default_language}

        def build(extracted=None, plain=False):
            # Called twice: once before the capture is sent, to label the turn, and
            # again by the preflight with the transcribed text. `plain` is the label
            # without the note that the reading is under way, for when it fails.
            language = chosen["language"]
            if plain:
                return ("", f"_Translate the text from the selection into {language}._")
            if not extracted:
                return ("", f"_Reading the selection and translating it into "
                            f"{language}…_")
            return (prompts.translate_text(extracted),
                    f"_Translate the text from the selection into {language}._\n\n"
                    + "\n".join(f"> {line}" for line in
                                 extracted.strip().splitlines()[:20]))

        self._start_capture("OCR + Translate", ask_prompt=False, build=build,
                            web_search_default=False, transcribe_first=True,
                            system=lambda: prompts.translate_system(chosen["language"]),
                            image=image, language=chosen)

    def query_image(self, image=None):
        # Answered by the selected text model: with the image itself when it accepts
        # images, otherwise from the vision model's reading of it. See _image_answer.
        self._start_capture("Query image", ask_prompt=True,
                            build=lambda prompt, extracted=None: (prompt, prompt),
                            answer_by_text=True, image=image)

    def translate_text(self):
        chosen = {"language": self.config.default_language}
        self._start_clipboard(
            "Translate text", ask_prompt=False,
            build=lambda text, _p: (
                prompts.translate_text(text),
                f"_Translate the clipboard text into {chosen['language']}._\n\n"
                f"> {text[:400]}{'…' if len(text) > 400 else ''}"),
            # Translation works from the text it was given; a search only adds cost and
            # latency. Still available per request, and for follow-ups.
            web_search_default=False,
            system=lambda: prompts.translate_system(chosen["language"]),
            job="translates it", language=chosen,
            picture=lambda image: self.ocr_translate(image=image))

    def query_text(self):
        language = self.config.default_language
        self._start_clipboard(
            "Query text", ask_prompt=True,
            build=lambda text, prompt: (prompts.query_text(text, prompt),
                                        prompt),
            system=prompts.query_text_system(language),
            picture=lambda image: self.query_image(image=image))

    def run_custom_action(self, name):
        """One of the user's own actions (Settings > Actions): its prompt, applied to
        the clipboard text, the highlighted text, or a screen region - reviewed and
        sent as the built-in operations are, and answered by the answering model. A
        picture on the clipboard is reviewed as a capture and the prompt applied to it."""
        action = custom_defined(self.config).get(name)
        if action is None:
            self.notify("That action is not set up (Settings > Actions)", urgency="normal")
            return
        title = str(action["name"]).strip()
        instruction = str(action["prompt"]).strip()
        system = prompts.query_text_system(self.config.default_language)

        def on_picture(image=None):
            # Answered as Query image is, with the action's prompt as the question -
            # in the question box, to send as it is or change first.
            self._start_capture(title, ask_prompt=True,
                                build=lambda prompt, extracted=None: (prompt, prompt),
                                answer_by_text=True, system=system, image=image,
                                prompt_default=instruction)

        source = action.get("source") or "clipboard"
        if source == "region":
            on_picture()
            return
        self._start_clipboard(
            title, ask_prompt=False,
            build=lambda text, _p: (
                prompts.custom_action(instruction, text),
                f"_{title}_\n\n> {text[:400]}{'…' if len(text) > 400 else ''}"),
            system=system, source="selection" if source == "selection" else "clipboard",
            picture=on_picture)

    def look_up_selection(self, kind, what):
        """A word or a phrase selected and right-clicked, wherever the app shows text:
        looked up in a window of its own (ui/lookups.py)."""
        if kind == "dictionary":
            self.look_up_word(word=what)
        elif kind == "encyclopedia":
            self.search_encyclopedia(query=what, new_window=True)

    def _offer_lookups(self, *textviews):
        """The right-click lookups in these text views' menus too."""
        from .ui import lookups
        for view in textviews:
            if isinstance(view, Gtk.TextView):
                lookups.attach_to_textview(view, self.config, self.look_up_selection)

    def look_up_word(self, word=None):
        """A dictionary window, GoldenDict-style, that can answer questions.

        The lookup itself never leaves this machine, so it needs no API key; questions
        asked about it go to the answering model with the entries as context - privately
        in Privacy Mode, like any other conversation. The word is `word` when one was
        right-clicked, and otherwise comes from the clipboard when it holds a single
        word (one_word), as GoldenDict's clipboard scan does. Either waits in the search
        box, selected, once it has been looked up: typing replaces it.
        """
        if not self.config.dictionaries_dir:
            self.notify("Choose your dictionaries folder in Settings > Reference first",
                        urgency="normal")
            self.show_settings()
            return
        privacy = self._start_privacy((self._answer_role(),))
        if privacy is False:
            return
        from .ui.chat import ChatWindow
        ChatWindow(self, "Look up", [], web_search=False,
                   system=prompts.lookup_system(self.config.default_language),
                   privacy=privacy, lookup=self.dictionaries.look_up,
                   dictionary_list=self.dictionaries.listing,
                   lookup_share=self.dictionaries.answers,
                   lookup_word=word or self._from_clipboard(one_word))

    def _encyclopedia_ready(self):
        if self.encyclopedia.available():
            return True
        self.notify("Import your encyclopedia DVD in Settings > Reference first",
                    urgency="normal")
        self.show_settings()
        return False

    def search_encyclopedia(self, target=None, highlight=None, query=None,
                            new_window=False):
        """Read the encyclopedia, and ask about what you tag. One window, kept: a
        citation in an Ask Encyclopedia answer opens its article here, at what was
        quoted, rather than in a window of its own each time.

        The clipboard waits in the search box, selected, rather than being searched for
        at once: Enter takes it, typing replaces it - when it holds a few words
        (few_words), not a paragraph, a path or a link. A `query` - a phrase right-clicked
        elsewhere - is searched for at once, in a `new_window`, which is the one kept
        from then on.
        """
        if not self._encyclopedia_ready():
            return
        reader = self._reader
        if reader is not None and not reader._destroyed and not new_window:
            if target is not None:
                reader.open(target, highlight)
            else:
                reader.offer(self._from_clipboard(few_words))
            return
        privacy = self._start_privacy((self._answer_role(),))
        if privacy is False:
            return
        copied = query if query else None if target else self._from_clipboard(few_words)

        def closed(window):
            # A newer reader may already have taken over. Don't keep the closed
            # window's conversation, tags and article history alive in the tray.
            if self._reader is window:
                self._reader = None

        from .ui.encyclopedia_windows import SearchEncyclopediaWindow
        self._reader = SearchEncyclopediaWindow(self, self.encyclopedia, query=copied,
                                                target=target, highlight=highlight,
                                                privacy=privacy, search_now=bool(query))
        self._reader.connect("destroy", closed)

    def ask_encyclopedia(self):
        """Ask a question and have it answered from the encyclopedia - planned, searched,
        checked and quoted - rather than from whatever else the model learned. The
        search never leaves this machine; what is sent is the question and the
        passages found, privately in Privacy Mode. A question on the clipboard waits in
        the message box, selected (a_question: 25 words at most, no marks but a
        question's)."""
        if not self._encyclopedia_ready():
            return
        privacy = self._start_privacy((self._answer_role(),))
        if privacy is False:
            return
        from .ui.encyclopedia_windows import AskEncyclopediaWindow
        AskEncyclopediaWindow(self, self.encyclopedia, privacy=privacy,
                              question=self._from_clipboard(a_question))

    def ask_notes(self):
        """Ask a question and have it answered from the user's own notes in Notesnook,
        planned, searched, checked and quoted as Ask Encyclopedia does it
        (ui/notes_windows.py). What is sent is the question and the passages found, to a
        private model, whether Privacy Mode is on or not, unless Settings > Notesnook
        allows any (_start_notes_privacy)."""
        if not self.config.notesnook_key:
            self.notify("Add Notesnook's key in Settings > Notesnook first",
                        urgency="normal")
            self.show_settings()
            return
        privacy = self._start_notes_privacy()
        if privacy is False:
            return
        from .ui.notes_windows import AskNotesWindow
        AskNotesWindow(self, privacy=privacy, question=self._from_clipboard(a_question))

    def _start_notes_privacy(self):
        """_start_privacy for Ask Your Notes, which is private even with Privacy Mode off."""
        if self.config.privacy_mode or self.config.notes_any_model:
            return self._start_privacy((self._answer_role(),))
        try:
            return privacy_module.PrivacySession.start(
                self.config.detached(privacy_mode=True), uses=(self._answer_role(),),
                wait=False, kept=getattr(self, "attested", None))
        except privacy_module.PrivacyError as e:
            why = str(e).removesuffix(" Nothing was sent.").removeprefix(
                "Privacy Mode is on, but ")
            self.notify(f"Ask Your Notes sends your notes to private models only: {why} "
                        f"Choose one in Settings > Privacy, or allow other models in "
                        f"Settings > Notesnook.", urgency="normal")
            return False

    @staticmethod
    def _from_clipboard(pick):
        """Filter clipboard text with `pick` before filling a search or message box.
        Leave other kinds of clipboard content alone."""
        text, kind = clipboard.get_text()
        return pick(text) if kind == "text" else None

    # ---- menu items -------------------------------------------------------

    def _ask_keys_follow(self, values, parent):
        """Settings' `values` about to be saved: for each API key kept for an address
        they put on another server - the address changed in Settings, or edited into
        config.json since - with the key itself left as it was, whether it is to go
        there (use_saved_key_there, No the default). (origins, declined): the key
        origins to save, with the Yes answers' new ones, and the places said No to
        (Config.key_declined), each None when unchanged. A key goes on going only where
        it was saved for until it is told otherwise (Config.key_withheld). A key changed
        here is for the address it is saved with, and is not asked about.

        The dialog has asked already, as Save was pressed (SettingsDialog.key_answers):
        its answers stand. One it has none for is asked here; but not a place said No
        to at an earlier Save - a question repeated at every Save is soon answered Yes
        without reading (the DA apps' standard, Nov 2026) - which Settings > Providers
        shows held back, with Ask again...."""
        from .config import KEYED, SECRETS
        staged = self.config.detached(**values)
        origins = dict(self.config.key_origins or {}) \
            if isinstance(self.config.key_origins, dict) else {}
        declined = dict(self.config.key_declined or {}) \
            if isinstance(self.config.key_declined, dict) else {}
        answers = getattr(parent, "key_answers", None)
        answers = answers if isinstance(answers, dict) else {}
        said_yes = said_no = False
        for key in SECRETS:
            kept = getattr(self.config, key, "") or ""
            if not kept or values.get(key, kept) != kept or not staged.key_withheld(key):
                continue
            going_to = netguard.origin(staged.key_address(key))
            answer = answers.get((key, going_to))
            if answer is None:
                if self.config.key_declined_for(key) == going_to:
                    continue
                answer = use_saved_key_there(parent, KEYED[key].name,
                                             staged.key_saved_for(key), going_to)
            if answer:
                origins[key] = going_to
                declined.pop(key, None)
                said_yes = True
            elif declined.get(key) != going_to:
                declined[key] = going_to
                said_no = True
        return (origins if said_yes else None,
                declined if said_yes or said_no else None)

    def show_settings(self):
        # run() spins its own main loop, so a hotkey or --action=settings can arrive
        # while the dialog is up. Bring that one forward instead of stacking another.
        if self._settings_dialog is not None:
            self._settings_dialog.present()
            return
        dialog = self._settings_dialog = SettingsDialog(
            None, self.config, self.client, encyclopedia=self.encyclopedia,
            notify=self.notify, hotkeys=self.hotkeys)
        try:
            # Quit closes it (_end_dialogs), and nothing of it is saved then: Save after
            # Quit set the shortcuts up again for an app that was ending.
            if dialog.run() == Gtk.ResponseType.OK and not self._quitting_now():
                values = dialog.values()
                # The dialog holds Save while the address is refused; this is for
                # whatever gets a response out of it all the same.
                refused = (providers.refused(self.config.detached(**values))
                           or proxy.problem(values.get("proxy")))
                if refused:
                    self.notify(f"Settings not saved. {refused}", urgency="normal")
                    return
                # Asked before anything changes: a kept key whose address this moves
                # to another server goes there only if the answer is Yes.
                follows, declined = self._ask_keys_follow(values, dialog)
                before = (self.config.hotkey_mode, dict(self.config.hotkeys or {}),
                          switched_off(self.config), action_labels(self.config))
                was_private = bool(self.config.privacy_mode)
                # Only what changed: a setting set is one save() may write over whatever
                # the file says now, and a key set is one the keyring is asked to take -
                # which, with no keyring, warned on every save about a key nobody had
                # touched.
                for key, value in values.items():
                    if getattr(self.config, key, None) != value:
                        setattr(self.config, key, value)
                if follows is not None:
                    self.config.key_origins = follows
                if declined is not None:
                    self.config.key_declined = declined
                try:
                    # the user's own doing: a locked keyring is asked for its password
                    # here, once (keychain.users_own), never by a save made by itself
                    with keychain.users_own():
                        self.config.save()
                except OSError as e:
                    # In force all the same, as a key the keyring cannot take is: going
                    # back on them here switched Privacy Mode on for new conversations
                    # but not the open ones, and left the tray's tick as it was.
                    self.notify(f"Could not save settings: {e} They are used until the "
                                "app quits.", urgency="normal")
                except KeychainError as e:
                    # Everything else is saved; the key - or a password written into
                    # an address - is in memory until the app quits.
                    self.notify(f"Settings saved, but an API key or password could not "
                                f"be kept: {e} It is used until the app quits.",
                                urgency="normal")
                else:
                    self.notify("Settings saved")
                proxy.apply(self.config)
                # A key or an address entered just now: the lists the next requests are
                # shaped by (models.ensure_listed), fetched in the background.
                if not providers.unready(self.config):
                    self._warm_catalogue()
                self._refresh_reviews()
                self._settings_changed_in_chats()
                self._sync_privacy_item()
                if self.config.privacy_mode:
                    # Switched on here, or its models fixed for windows held waiting.
                    self._make_open_windows_private()
                elif was_private:
                    self._release_privacy_holds()
                self._sync_optional_items()
                self._sync_custom_items()
                self._refresh_menu_keys()
                # Only when they changed: tearing the grabs down, asking the portal
                # for a new session or rewriting the desktop's keybindings is not
                # free, and most saves are about something else entirely. The
                # encyclopedia's two keys come and go with it, and the user's own
                # actions' names are what the desktop shows each of theirs under.
                after = (self.config.hotkey_mode, dict(self.config.hotkeys or {}),
                         switched_off(self.config), action_labels(self.config))
                if after != before:
                    self.hotkeys.stop()
                    self.hotkeys.start()
                    self._report_hotkeys()
        finally:
            self._settings_dialog = None
            dialog.destroy()
            if getattr(self, "_keyring_pending", False):
                GLib.idle_add(self._keyring_answered)

    def _report_hotkeys(self):
        """Say which shortcuts could not be bound as asked, if any - where the portal
        binds them, once the desktop has answered, which is after start() returns."""
        def say():
            message = self.hotkeys.report()
            if message:
                self.notify(message, urgency="normal")
        self.hotkeys.when_answered(say)

    def show_diagnostics(self):
        from . import session, theming
        lines = [session.summary()]
        lines += theming.summary()
        lines += [
            f"Capture chain : {' -> '.join(self.capture.describe_chain()) or 'none'}",
            f"Last used     : {self.capture.last_backend or '(none yet)'}",
            f"Tray backend  : {self.tray.kind}",
            f"Hotkeys       : {self.hotkeys.mode} ({self.hotkeys.detail})",
            f"WebKit view   : {gtkcompat.webkit_status()}",
            f"Dictionaries  : {self.config.dictionaries_dir or '(no folder chosen)'}",
            f"Encyclopedia  : {self.encyclopedia.describe()}",
        ]
        from . import bundle
        if bundle.status():
            lines.append(f"Fallbacks     : {bundle.status()}")
        advice = gtkcompat.webkit_advice()
        if advice:
            lines.append(advice)
        lines += privacy_module.summary_lines(self.config, wait=False)
        lines += [
            f"Config file   : {self.config.config_file}",
            f"Keyring       : {self.config.keychain_error or self.config.keychain.describe()}",
            f"Error log     : {errors.log_path()}",
            f"Telemetry     : {session.telemetry()}",
        ]
        text = "\n".join(lines)
        dialog = Gtk.Dialog(title="Diagnostics", modal=True)
        dialog.set_default_size(660, -1)
        dialog.add_button("Copy", 1)
        dialog.add_button("Close", Gtk.ResponseType.CLOSE)
        view = Gtk.TextView(editable=False, monospace=True)
        view.get_buffer().set_text(text)
        view.set_margin_start(14)
        view.set_margin_end(14)
        view.set_margin_top(12)
        view.set_margin_bottom(12)
        dialog.get_content_area().pack_start(view, True, True, 0)
        dialog.show_all()
        if dialog.run() == 1:
            clipboard.set_text(text)
            self.notify("Diagnostics copied")
        dialog.destroy()

    def _quitting_now(self):
        return bool(getattr(self, "_quitting", False))

    @staticmethod
    def _end_dialogs():
        """Answer every dialog that is open as closed: each waits in a loop of its own
        (Gtk.Dialog.run, a file chooser's), and Gtk.main_quit ends only the app's - so
        Quit with Settings, a question or a chooser open left the app running, and
        whatever was pressed in it next was done, for an app that was ending."""
        for window in Gtk.Window.list_toplevels():
            if isinstance(window, Gtk.Dialog) and window.get_visible():
                try:
                    window.response(Gtk.ResponseType.DELETE_EVENT)
                except Exception as e:  # noqa: BLE001 - the others are ended all the same
                    print(f"[app] a dialog not closed as the app quit: {e!r}")

    def quit(self):
        # First: not dumpable on the way out, and nothing asked of the portal from here
        # on makes it so - the connections close before any answer comes. See
        # coredumps.py.
        coredumps.quitting()
        self._quitting = True
        # However it goes from here, the process ends (_end_regardless).
        if getattr(self, "_running", False):
            _end_regardless(QUIT_SECONDS)
        # Quitting with a chat window still loading is not a WebKit crash; say so, or
        # the next start would wrongly fall back to plain text. See webkitguard.
        webkitguard.note_clean_exit()
        self._end_dialogs()
        self.hotkeys.stop()
        self.service.release()
        # An encyclopedia import still running is stopped, and its half-built
        # database removed: cut off as the app ended, it stayed, gigabytes of it. Not
        # waited for long: one stuck reading the DVD's copy on a share that has gone has
        # its files removed all the same.
        self.encyclopedia.stop_import(wait=1)
        Gtk.main_quit()

    def run(self):
        print(f"{APP_NAME} started")
        print(f"  capture chain : {' -> '.join(self.capture.describe_chain()) or 'none'}")
        print(f"  tray backend  : {self.tray.kind}")
        from . import theming
        print(f"  gtk theme     : {theming.theme_line()}")
        unbound = set(self.hotkeys.problems) & set(self.hotkeys.wanted)
        print(f"  hotkeys       : {self.hotkeys.mode} ({self.hotkeys.detail}), "
              f"{len(self.hotkeys.wanted) - len(unbound)} of "
              f"{len(self.hotkeys.wanted)} bound")
        if self.hotkeys.problems or self.hotkeys.error:
            print(f"  not bound     : {self.hotkeys.error or self.hotkeys.problems}")
        self._running = True
        try:
            Gtk.main()
        finally:
            # GTK writes the recent files list from its model as the loop ends: put back
            # what a file chooser of the app's changed in it (recentguard)
            recentguard.put_back()

    def leave(self, code):
        """Once the main loop has ended, the app ends. Python would first wait for every
        worker thread that is not a daemon - the pools that attest a model's instances
        (privacy.py, chutes.py), and each task queued in them - minutes with the tray
        icon gone, and the bus name held all the while, so that the app started again
        said it was running already. With any of them still at work the process ends
        here, after the exit handlers have run; what they were doing was for an app that
        is no longer there. Otherwise it ends as usual. As DA Media Browser's _leave."""
        return leave(code)


def leave(code):
    """See Assistant.leave."""
    import atexit
    import sys
    import threading
    main = threading.main_thread()
    if not any(thread.is_alive() and not thread.daemon and thread is not main
               for thread in threading.enumerate()):
        return code
    atexit._run_exitfuncs()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # noqa: BLE001 - closed or gone: nothing to flush
            pass
    os._exit(code)


def _end_regardless(seconds):
    """End the process `seconds` from now, if it is still here: Quit always ends the
    app, whatever on the main loop may be waiting still. A daemon thread, which goes
    with the process when it ends first."""
    import sys
    import threading
    import time

    def watch():
        time.sleep(seconds)
        print(f"[app] quitting took more than {seconds} seconds: the process ends now")
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except Exception:  # noqa: BLE001 - closed or gone: nothing to flush
                pass
        os._exit(0)

    threading.Thread(target=watch, daemon=True, name="da-assistant-quit").start()
