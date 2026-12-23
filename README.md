# DA Assistant

A system-tray assistant for Linux that translates and answers questions about whatever is
on your screen or in your clipboard, using NanoGPT, OpenRouter, Anthropic's own API,
Chutes, Tinfoil, an Ollama server of your own, or any other OpenAI-compatible chat API.

> [!NOTE]
> Everything you capture, copy or attach is sent to the providers you choose: check what
> is in a screenshot before you send it (anything in it can be blacked out first), and
> read [Privacy Mode](MANUAL.md#privacy-mode) if that matters to you. [Security and
> privacy](docs/security-and-privacy.md) says what the app sends where, what it keeps,
> and what it cannot protect you from, and [SECURITY.md](SECURITY.md) how to report a
> vulnerability. Answers are written by language models and can be wrong, even when they
> sound sure.

## What it does

Nine operations, from the tray menu or a global shortcut you choose:

| Action | Suggested key | What it does |
|---|---|---|
| Translate clipboard text | `Ctrl+Shift+1` | Translates the clipboard into your language |
| Translate image selection | `Ctrl+Shift+2` | Reads the text in a screen region, then translates it |
| Query clipboard text | `Ctrl+Shift+3` | Ask a question about the clipboard |
| Query image selection | `Ctrl+Shift+4` | Ask a question about a screen region |
| OCR only | `Ctrl+Shift+5` | Reads the text in a screen region, word for word |
| Look up word | `Ctrl+Shift+6` | Every entry your own dictionaries (DSL, StarDict) have for a word |
| Search Encyclopedia | `Ctrl+Shift+7` | Read your encyclopedia DVD - [off by default](#the-encyclopedia) |
| Ask Encyclopedia | `Ctrl+Shift+8` | Answers from the encyclopedia, citing it, and flags quotations not found in it word for word - [off by default](#the-encyclopedia) |
| Ask Your Notes | `Ctrl+Shift+0` | Answers from your own notes in Notesnook, citing them - [off by default](#notesnook) |

**Ask anything**, at the top of the tray menu, opens a chat with nothing captured, to
type into straight away (suggested key `Ctrl+Shift+9`). **Your own actions** - a prompt
of yours, applied to the clipboard, the highlighted text or a screen region - join them
from **Settings > Actions**, each in the tray menu and with a shortcut of its own if you
like.

No shortcut is set until you choose one - see [Shortcuts](#shortcuts).

Answers open in a chat window that streams as it writes, renders Markdown, and takes
follow-up questions. Any chat can take attached pictures and text files (Markdown, JSON,
logs, code). Pictures, and screen regions you ask about, can have anything sensitive
blacked out first, and are re-encoded from their pixels alone, so no metadata goes with
them. You choose which model does each job, and can switch models
mid-conversation. Web search is optional, per request. **Privacy Mode** sends everything
only to models running in an attested trusted execution environment, proving each one
before anything is sent - for most `TEE/` models what is attested is RedPill's gateway,
which passes each request on to the machine that runs the model, and the app says so;
its default models are end-to-end encrypted, so the provider relays only ciphertext. Select a word anywhere the app shows text and right-click it to
look it up in your dictionaries, or in the encyclopedia. Requests can go through a proxy.

The [manual](MANUAL.md) covers all of it in detail.

## Installing

### The AppImage

The simplest way: one file, with its own Python and everything else it needs from Python.

```bash
chmod +x DA_Assistant-*-x86_64.AppImage
./DA_Assistant-*-x86_64.AppImage --probe     # what it found on this machine
./DA_Assistant-*-x86_64.AppImage             # start it: look for the icon in the tray
```

It needs a system with GLib 2.80 or newer: Ubuntu 24.04 / Linux Mint 22, Debian 13, or
current Fedora, Arch and CachyOS. GTK 3 and WebKitGTK come from the system, so they get
its security updates. Install WebKitGTK for the full chat view (without it, answers show
as plain text):

| Distribution | Install |
|---|---|
| Ubuntu, Mint, Debian | `sudo apt install gir1.2-webkit2-4.1` |
| Fedora | `sudo dnf install webkit2gtk4.1` |
| Arch, CachyOS | `sudo pacman -S webkit2gtk-4.1` |

Every release can be rebuilt from its source and checked byte for byte against the one
published; [packaging/README.md](packaging/README.md) says how.

### From source

Python 3.10+, GTK 3, and the packages below. End-to-end encrypted models need Python
3.11 or newer for their client (`tools/install-private-mode.sh`, below; its lock is
made for 3.12).

**Debian / Ubuntu / Linux Mint**
```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 \
  gir1.2-webkit2-4.1 gir1.2-notify-0.7 gir1.2-ayatanaappindicator3-0.1 \
  python3-pil python3-requests python3-markdown python3-pygments python3-xlib \
  python3-cryptography python3-keyring
```

**Arch / CachyOS**
```bash
sudo pacman -S python-gobject gtk3 webkit2gtk-4.1 libnotify \
  libayatana-appindicator python-pillow python-requests \
  python-markdown python-pygments python-xlib python-cryptography python-keyring
```

**Fedora**
```bash
sudo dnf install python3-gobject gtk3 webkit2gtk4.1 libnotify \
  libayatana-appindicator-gtk3 python3-pillow python3-requests \
  python3-markdown python3-pygments python3-xlib python3-cryptography python3-keyring
```

Then:

```bash
./run-assistant --probe     # what it found on this machine
./run-assistant             # start it
```

On Wayland, install `wl-clipboard` (KDE needs it only for your own actions on the
highlighted text: its clipboard is read through Klipper), and on KDE, `spectacle` for
selecting screen regions.
For a SOCKS proxy, add PySocks and socksio: `python3-socks python3-socksio`
(Debian, Ubuntu, Mint), `python3-pysocks python3-socksio` (Fedora), `python-pysocks
python-socksio` (Arch). Privacy Mode's default models are end-to-end encrypted, which
needs Tinfoil's client, and Tinfoil's own API its V3 verifier too: the AppImage carries
both, and from source `tools/install-private-mode.sh` installs both, pinned by hash (run
it again after updating). The manual has the details:
[What it uses from the system](MANUAL.md#what-it-uses-from-the-system).

## First run

1. Open **Settings** from the tray icon.
2. Under **Providers**, enter the API key of the provider you use: NanoGPT, OpenRouter,
   Anthropic, Chutes or Tinfoil (their addresses are filled in). For an Ollama server,
   or another OpenAI-compatible endpoint, enter its address instead. Chutes' and
   Tinfoil's end-to-end encrypted models are preliminary; how private each model is -
   the highest, partial or not private - is shown wherever it is chosen.
3. Under **General**, choose the three models, each with its provider beside it:
   **Browse…** lists everything that provider offers, with prices. They need not share
   one: the vision model can be on your own Ollama server and the text model elsewhere.
4. Press **Test connection**: it shows the provider's own error message if anything is
   wrong.

An address must be `https://`. Plain `http://` is accepted only for a server on this
machine or your local network; anything else is refused, so a key never crosses the
internet unencrypted; before one first goes over plain http to another machine on your
network, Settings asks. A key goes only to the address it was saved for: change the
address, and Settings asks before the key follows it. Privacy Mode and web search are
NanoGPT's and need its key; the manual has [what each provider does](MANUAL.md#providers).

Your settings are kept in `~/.config/da-assistant/config.json`. API keys are not: they
go into your desktop's keyring (GNOME Keyring, or KWallet on Plasma), which encrypts
them. Without a keyring, a key typed into Settings works until the app quits, and Settings
says why it cannot be kept. A locked keyring is never asked for its password as the app
starts: the first action that needs a key asks, once, and the keys are used as soon as
you unlock it.

## Shortcuts

Open **Settings > Shortcuts**, click an action's button and press the keys you want, or
press **Use suggested keys** for `Ctrl+Shift+1` to `0`. Nothing is bound until you do.
How they are bound depends on your session, and the page says which:

- **X11** (Cinnamon, MATE, XFCE, or KDE and GNOME on Xorg): the app listens for the keys
  itself, and tells you if another program already has one.
- **KDE Plasma 6, GNOME 48 and later** on Wayland: your desktop binds them, through the
  GlobalShortcuts portal, and may ask you to confirm them. Change them later in its own
  shortcut settings.
- **GNOME before 48, Cinnamon, Hyprland and Sway** on Wayland: the app writes them into
  the desktop's own keybindings when you press Save, and leaves everything else there as
  it was.
- **Anything else**: the page lists the commands to bind by hand.

See [Global shortcuts](MANUAL.md#global-shortcuts) for more.

## The encyclopedia

If you have a purchased copy of the **Britannica Ultimate Reference Suite 2015** DVD,
copy its `data` folder to your computer and turn on **Settings > Reference > Search
Encyclopedia and Ask Encyclopedia**. Both are off by default: until then they are not in
the tray menu, and no shortcut is bound to them. Earlier editions of
the DVD may work too, but only the 2015 edition has been tested.

DA Assistant is not affiliated with Britannica in any way. The purpose of these two
windows is simply to make it easy to read your own DVD on Linux, without needing Bottles
or a virtual machine to run the program it came with. None of the DVD's content is part
of this app; it is read from your copy. Setting it up is described under
[Search Encyclopedia and Ask Encyclopedia](MANUAL.md#search-encyclopedia-and-ask-encyclopedia).

## Notesnook

With [DA Notesnook Unofficial](https://github.com/DigitalArchon/notesnook-versioningsync),
an unofficial fork of the Notesnook desktop app, on the same computer (3.4.15-2 or later):

- **Save to Notesnook**, a button in every chat, keeps the whole conversation as a note,
  pictures included, with one click. Saved again, the same note is updated.
- **Ask Your Notes** answers a question from your notes, with links that open the notes
  it used. What it finds in them goes only to Privacy Mode's attested models, unless you
  allow others.

Both are off until you turn them on in **Settings > Notesnook**. In Notesnook you choose
which notes DA Assistant may read, and where it may save. Setting it up is described under
[Notesnook](MANUAL.md#notesnook-saving-chats-and-asking-your-notes).

## Help

Run `--probe`, or open **Diagnostics** from the tray menu (it has a Copy button), to see
what the app found. The manual's [Troubleshooting](MANUAL.md#troubleshooting) covers the
common problems. For a security vulnerability, don't open a public issue:
[SECURITY.md](SECURITY.md) says how to report it.

## License

DA Assistant is free software: you can redistribute it and modify it under the terms of
the GNU General Public License, version 3 or (at your option) any later version. See
[LICENSE](LICENSE). It comes with no warranty.
