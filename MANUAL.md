# DA Assistant manual

Everything DA Assistant does, and how. For installing it and a first run, see the
[README](README.md).

- [The operations](#the-operations)
- [Choosing models](#choosing-models)
- [Reasoning effort](#reasoning-effort)
- [Privacy Mode](#privacy-mode)
- [Web search](#web-search)
- [Look up word](#look-up-word)
- [Search Encyclopedia and Ask Encyclopedia](#search-encyclopedia-and-ask-encyclopedia)
- [Notesnook: saving chats, and asking your notes](#notesnook-saving-chats-and-asking-your-notes)
- [Global shortcuts](#global-shortcuts)
- [Your own actions](#your-own-actions)
- [Starting automatically](#starting-automatically)
- [What it uses from the system](#what-it-uses-from-the-system)
- [Where things are kept](#where-things-are-kept)
- [Troubleshooting](#troubleshooting)
- [For developers](#for-developers)

## The operations

Nine operations, and [actions of your own](#your-own-actions), from the tray menu or a
global shortcut you choose (see [Global shortcuts](#global-shortcuts)) - the
encyclopedia's two only once you turn them on (see [Search Encyclopedia and Ask
Encyclopedia](#search-encyclopedia-and-ask-encyclopedia)). No shortcut is set until you
choose one; these are the suggested keys:

| Action | Suggested key | What it does |
|---|---|---|
| Translate clipboard text | `Ctrl+Shift+1` | Translates the clipboard into your target language |
| Translate image selection | `Ctrl+Shift+2` | Transcribes a screen region, then translates it |
| Query clipboard text | `Ctrl+Shift+3` | Ask a question about the clipboard |
| Query image selection | `Ctrl+Shift+4` | Ask a question about a screen region |
| OCR only | `Ctrl+Shift+5` | Transcribes text from a screen region |
| Look up word | `Ctrl+Shift+6` | Shows every entry your own dictionaries have for a word, to ask about |
| Search Encyclopedia | `Ctrl+Shift+7` | Reads your encyclopedia DVD's articles, and answers questions about the ones you tag |
| Ask Encyclopedia | `Ctrl+Shift+8` | Answers a question from the encyclopedia, citing it, and flags quotations not found in it word for word |
| Ask Your Notes | `Ctrl+Shift+0` | Answers a question from your notes in Notesnook, citing them, and flags quotations not found in them word for word |

**Ask anything**, at the top of the tray menu, opens a chat window with nothing captured:
type a question, attach files if you like (see [Attachments](#attachments)), tick or untick
**Search the web** beside the paperclip (it starts on your default, Settings > Web
search), and it is answered by your answering model, privately in Privacy Mode. Its
suggested key is `Ctrl+Shift+9`.

To translate text you have highlighted, copy it and use **Translate clipboard text**.
One of [your own actions](#your-own-actions) can work on the highlighted text without
the copy.
A translation's review dialog has **Translate into**, which starts on your language
(Settings > General) and takes any other for that one request.

A **picture on the clipboard** is not refused: Translate clipboard text hands it to
Translate image selection's pipeline, and Query clipboard text to Query image
selection's, each reviewed as a capture is, black-out and all.

Answers open in a chat window that streams as it generates, renders Markdown properly
(tables, code blocks with syntax highlighting, URLs as links that open in your browser)
and accepts follow-up questions. The window follows an answer down as it comes in; scroll
up and it stays where you put it, until you scroll back down to the end or send something
new. The header's buttons copy the whole conversation as
Markdown, save it to a `.md` file, or clear it to start over (Ctrl+L) - keeping the
window's model, its settings and any capture, with **Undo** beside Send for a few
seconds after. **Ctrl+F** finds text in the conversation: every match is marked, Enter
or F3 goes to the next and Shift+Enter to the one before, Escape closes it. In Search
Encyclopedia it searches the article when that is where you were reading.
Drag the bar above the message box to give it more room or less; the height you leave it
at is kept for the next window, as is the window's own size. Each answer has a **Copy** of its own, copying it as the
Markdown it was; a selection copied with Ctrl+C takes what was said, without the turns'
labels, badges and Copy buttons. **Ctrl+plus** and **Ctrl+minus** (or Ctrl and the wheel) make the text
larger or smaller, **Ctrl+0** puts it back, and the size is kept for the next window;
**Ctrl+W** closes the window, and **Escape** stops an answer, as Stop does. A stopped
answer keeps what had come, marked as cut short, and the conversation carries on from it.
Stop takes effect at once, whatever the request is waiting for: nothing it brings after
that is shown, and its private check, if it had one, is never taken for the next
answer's.

On the send dialogs, **Enter** in the question box sends, and **Ctrl+Enter** sends from
anywhere - the way to send a translation, whose text box takes Enter as a new line;
**Alt+S** is Send too, and **Escape** closes the dialog. Typing with an input method
(Chinese, Japanese, Korean), Enter and Escape go to the text being composed first: Enter
commits it rather than sending without it.

A long conversation is fitted to the model: every turn resends everything, and once that
is more than the model takes, the oldest exchanges after the first question - which holds
the capture or the material - are left out, the status line says so, and the model is
told. An answer that ended short of finishing says how: cut off at the token limit, by
the provider's content filter, by an error the provider reported part way (in its own
words), or by a connection that ended.

**Right-click to look things up.** Select a word or a phrase anywhere the app shows text -
an answer, a dictionary's entries, an article, the message box - and right-click it:
**Look up in the dictionary** opens Look up word on it, and **Search the encyclopedia**
a Search Encyclopedia window searching for it, each a window of its own. Each is offered
only where there is something to look in. Links in an answer open in your browser; the
view itself never leaves the conversation.

**A link that isn't secure says so.** A link to a plain `http://` address - in an answer,
a web search's sources, a dictionary's entry or an encyclopedia article - is followed by
a small **⚠ not secure**, and its tooltip says why: the page it opens is not encrypted, so
anyone between you and the site can read it or change it on its way. Opening one - a
click, Enter, or **Open Link in Browser** - first asks **Open a link that isn't secure?**,
naming the full address; it opens only after **Open anyway**, and **Cancel** (or Escape)
is the default. The mark is the app's, put there from the address the link really goes
to: link text that reads `https://…` over an `http://` address is marked all the same,
and nothing in an answer or an entry can draw a mark or hide one. It is not part of the
text, so it is not selected, copied or found with it. Plain http to this machine and its
own network (`localhost`, `127.x`, `10.x`, `172.16`-`31.x`, `192.168.x`, link-local and
private IPv6 addresses, `.local` names) and to a Tor onion service (`.onion`) is not
marked or asked about, nor is `https://` or `mailto:`.
A conversation about a screen region shows the
capture above it, as you took it, to view full size or save as a PNG; saved as Markdown,
the capture is written beside the `.md` under the same name and linked from it. Until you
save it, the capture exists only in memory - in Privacy Mode too.

**Each operation's first step goes to the model chosen for that job, and the rest of
the conversation belongs to your answering model**: the text model, or the premium model
when **Use premium text model** is ticked (their private versions in Privacy Mode). A
cheap OCR model is fine for transcribing, but not for the questions and searches that
might follow, so those never stay with it.

The dialog where you review a screen region or the clipboard text before sending says
where it will go: which models, and for what - *glm-ocr on Ollama reads the text, then
deepseek/deepseek-v4-pro translates it* - and, with **Search the web** ticked, that a
search query made from it goes to NanoGPT. If you switch Privacy Mode or the premium
option, or change the settings, while it is open, it says so at once: switched on,
Privacy Mode makes the waiting request private before you send it, and if Privacy Mode
cannot be used, Send is held and the dialog says why. Changing **Strict** or a private
model while it waits counts too: the request goes with the settings as they are when you
press Send. **Re-crop** keeps what you typed, the search box and the language: the
dialog after the new crop starts from them, and cancelling the crop brings the dialog
back as you left it.

- **OCR only**: the vision model's transcription is the first answer, verbatim and
  nothing else. Ask for changes, explanations or searches after, and those go to the
  answering model.
- **Translate image selection**: the vision model transcribes the region, then the
  answering model translates the result. Those are different jobs — the cheap, accurate
  OCR models are usually poor translators — so they get different models. If the
  transcription fails or is stopped, Ask again, or your next message, transcribes the
  region again first.
- **Query image selection**: answered by the answering model directly, as below.

**The model menu** in the chat window's header names the model your next message goes
to, and switches it at any point: Text, Premium, Vision, or **Other model…** for any
model in the provider's list. Every answer is labelled with the model that wrote it.
**Ask again with…**, beside Send, asks your last question again with another model, for
when an answer is not good enough. The earlier answer stays on screen, dimmed, but only
the new one is carried into the conversation. If no new answer comes - an error, an
empty reply, or Stop before any of it arrived - the earlier one is the conversation's
again.

The capture stays with every image conversation, whatever model it moves to. A model
that accepts images is given the image with each message. For one that cannot, the
vision model reads the image once — its text, verbatim, and a description of the rest —
and that reading goes with every message to such a model instead.

**Query image selection** is answered by your answering model. How depends on whether
that model can see images, which the app looks up in the provider's model list:

- **If it can**, it is given the image itself, and the capture goes to no other model.
  The one exception is a question with **Search the web** ticked: a search cannot see
  the image, so the vision model reads the region's text first, for the search to look
  up, and that text goes beside your question too.
- **If it cannot**, or the model list does not include it, the vision model reads the
  image for it: every piece of text, verbatim, and a description of the rest — the kind
  of window, its layout, what is selected or disabled, icons and colours that mean
  something. The text model answers from that reading, which is shown under your
  question so you can see what it had to go on.

Either way the reading arrives whole; only the search query is cut down to a distinctive
line or two. At most one cheap vision call, on the first message of an image query, and
none for a model that sees answering without a search.

Web search can be switched on or off for each individual request, from the **Search the
web** box on the send dialog. Translating clipboard text and translating an image
selection start with it off regardless of your default, since they work from text
already in front of the model; OCR's dialog has no box at all, as its first answer is the
transcription itself. Where no search can run - **Mode** set to off under **Settings >
Web search**, or no NanoGPT API key, which the search needs whichever provider answers -
both boxes are greyed, and say why. The chat window has its own **Search the web** box
for follow-ups, beside the paperclip under the message box. The send dialog starts from
your saved default, and the chat window's box from the send dialog's choice - so off for a
translation or OCR's follow-ups, whatever your default - and neither writes back to it.
In a private conversation the chat window's box is unticked and greyed, and says why: a
search would send your question to the search provider, outside the private model.

**Privacy Mode**, from the tray menu or **Settings > Privacy**, sends everything to two
models of your choosing that run in an attested trusted execution environment instead:
nano-gpt's `TEE/` models, or its end-to-end encrypted `private/` ones. Each enclave proves
itself before anything is sent to it, and every conversation shows what was proved. See
[Privacy Mode](#privacy-mode).

### Blacking out part of a capture

The send dialog for a screen region has **Black out…** beside Re-crop. Drag rectangles
over anything that should not be sent - names, addresses, keys, tokens - then **Apply**.
Undo (or Ctrl+Z) takes back the last one, Clear all of them, and **Actual size** / **Fit
to window** switches the zoom. The black is painted into the capture's own pixels, its
edges snapped outwards to whole pixels so no blended border is left, and the blacked-out
capture replaces the original outright: it is what is sent, what the chat window shows
and saves, and what a re-crop starts from. Nothing of the original goes anywhere.

Every capture is also rebuilt from its pixels alone before it is sent or shown, so
whatever the screenshot tool attached to it - an ICC profile, text chunks, EXIF - is
dropped.

### Attachments

Every chat window - Ask anything, a conversation about a capture or the clipboard, Look
up word, the encyclopedia windows - has a paperclip beside the message box. Attach
pictures and text files to your next message with it, or drop files on the message box
or the conversation. Each shows as a chip above the message box until you send, with ×
to take it off again. A message can be pictures alone.

- **Pictures** (PNG, JPEG, WebP, GIF, BMP: only those formats' readers ever look at a
  file, which is how a file made to trip one of the others is kept away from it) open in
  the same black-out editor first;
  **Attach** sends the picture as it looks there. It is then decoded to pixels and
  re-encoded from those pixels alone: no EXIF (location, camera, timestamps, the
  embedded thumbnail), XMP, ICC profile, text chunks or comments, only the first frame
  of an animation, and nothing appended after the image. A photo is turned upright from
  its EXIF orientation first. Photos that were JPEG are sent as JPEG, everything else
  as PNG, scaled down to 3000 pixels on the long side (`capture_max_long_edge` in
  `config.json`) if larger.
- **Text files** are anything that reads as UTF-8 (or UTF-16 with a byte-order mark),
  up to 512 KB: Markdown, JSON, CSV, YAML, logs, source code - even one that starts the
  way some picture format does, such as a list starting `P1`. The text goes into your
  message in a fenced block under the file's name; nothing else of the file is sent.
  Files that are neither text nor a supported picture are refused, and the status line
  says why; the files attached with one go ahead.
- **Pasted pictures**: Ctrl+V in the message box, or Paste from its menu, with a picture
  on the clipboard and no text attaches the picture, through the same black-out editor.

Attached pictures go with the conversation the way a capture does: a model that accepts
images is given each picture, and for one that cannot, the vision model reads each
picture once - its text verbatim and a description - and that reading is sent in its
place. The transcript shows a thumbnail of each picture and the name of each file;
Markdown exports list them by name.

## Providers

A model is asked of a provider, and each of the three models names its own. **Settings >
Providers** holds what each one needs; **Settings > General** has a provider beside every
model.

| Provider | Needs | Model list says | Also |
|---|---|---|---|
| NanoGPT | its API key | prices, context, which models see images, reasoning levels | its `TEE/` and `private/` models are [Privacy Mode](#privacy-mode)'s; runs the [web search](#web-search) |
| OpenRouter | its API key | the same, from `openrouter.ai/api/v1/models` | |
| Anthropic | its API key; the address, `https://api.anthropic.com`, is filled in | Anthropic's own list, every page: no prices | Anthropic's own Messages API, natively; not private |
| Chutes | its API key; the address, `https://llm.chutes.ai/v1`, is filled in (`https://claude.chutes.ai` speaks Anthropic's API instead) | Chutes' public list, read without the key: prices per million tokens | its `-TEE` models are always sent end-to-end encrypted to an attested instance (partial privacy, preliminary); its others are not private. Its `-TEE` models can be Privacy Mode's |
| Tinfoil | its API key; the address, `https://inference.tinfoil.sh/v1`, is filled in | Tinfoil's own list, read without the key: prices, reasoning levels | every model end-to-end encrypted to Tinfoil's attested router (the highest privacy, preliminary); can be Privacy Mode's |
| Ollama | the server's address, `http://localhost:11434` unless you say otherwise; no key | which models see images and which think, from the server's `/api/tags` | everything is free, and stays on your network |
| Other OpenAI-compatible endpoint | its address, and a key if it wants one | whatever its `/v1/models` says, which is often only the names | |

So OCR can run on a machine of your own while the answers come from somewhere else: set
the vision model's provider to Ollama and leave the text models where they are. The chat
window's model menu names the provider of any model that is not NanoGPT's, and **Other
model…** can pick from any of them.

An address is typed as the server's: `http://192.168.1.20:11434` for Ollama, whatever
path follows it. For another endpoint, its base (`https://host/v1`) and its full
`/chat/completions` address are both understood. Addresses follow the rule under
[Requests](#requests): https, or this machine and its local network.

**A key goes only to the address it was saved for** - its scheme, host and port. Change
an endpoint's address and leave its key as it is, and **Save** asks *Use the saved key
with* the new host - **No** is the default. Until you say Yes, or enter that address's own
key, the key is not sent there, and nothing that needs it is: every request to it says
so, and how to send it. The same goes for an address edited into `config.json` by hand,
NanoGPT's included: the next **Save** in Settings asks. A **No** is remembered for that
address, so later saves do not ask again: under **Keys held back** on the Providers page,
each such key says where it is for and where it is not sent, with **Ask again…** to be
asked once more (**Save** keeps the answer). **Test connection**, **Browse…** and **Check
attestation**, which send the key at once, ask every time, an address said No to
included; No sends it nowhere. A key saved by 4.4.0 or earlier
is taken to be for the address saved beside it the first time the app starts, with no
question; no key is deleted for any of this, and putting the address back sends it
again.

Only the providers your models use have to be set up. With all three on Ollama no key is
wanted at all - but then there is no web search, which runs on NanoGPT with its key
whichever provider answers, and no Privacy Mode.

**Test connection** asks the text model a one-word question. If the premium or vision
model is on another provider, that provider is asked for its model list instead, which
finds a wrong address, a refused key and a model it does not have.

**An Ollama model's own temperature** (and `top_p`), from its Modelfile, is sent with
every request to it. Ollama's OpenAI-compatible endpoint, which the app uses, would
otherwise run every model at OpenAI's default of 1: glm-ocr's Modelfile says 0, and
qwen3's 0.6.

**Thinking models on Ollama** think unless told not to, and for most the levels are on
and off in all but name. Set **Reasoning effort** to **None** to switch it off: measured
on `qwen3:1.7b`, a one-line sum took 64 seconds at its default and under one with None.

**glm-ocr on Ollama does not stop when it has finished** (Ollama 0.30 to 0.40.2 at
least): it transcribes the image and carries on to the token limit, from `ollama run` as
much as from here, because Ollama does not count the model's end-of-turn token as an
end. The app tells it where to stop for the endings that have a recognisable start, and
watches the rest: it is cut off where it starts the transcription over, says one line
eight times running, or goes round the same few lines five times. That makes it usable,
not exact: now and then a reply still ends with a stray line or a second copy, and a
capture that really does repeat one line eight times is cut short there. The cure is on the server - a newer Ollama that stops it, or
the model rebuilt with `<|user|>` named as its end-of-turn token
(`gguf-new-metadata --special-token eot "<|user|>"`, then `ollama create`).

A settings file from before providers had names, whose one API URL was not NanoGPT's, is moved over when
the app starts: the three models are given the provider that URL was - Anthropic's,
Chutes' or Tinfoil's for their addresses, Ollama for port 11434, otherwise the other
endpoint - with its address and key.

### Anthropic, Chutes and Tinfoil

**What a provider is, is read from its address**, however the address got there: one of
the three presets, typed by hand as the other endpoint, or a settings file of an older
version. Tinfoil's address typed in as Other is Tinfoil's all the same - sealed, its key
held to Tinfoil's API, its models marked the highest privacy - and Chutes' and
Anthropic's are theirs. Any address under `tinfoil.sh` is taken as Tinfoil's, whatever
else is said of it: nothing is ever sent there in the clear.

- **Anthropic**: requests go to Anthropic's own Messages API (`/v1/messages`), the key
  as its `x-api-key` header. Claude's thinking is asked for in the shape each
  generation takes; a model whose thinking cannot be switched off (Claude 5 and later)
  is asked for its least. **Prompt caching** (Settings > Advanced) marks the
  conversation for Anthropic's cache.
- **Chutes** (preliminary): its ordinary models go to `llm.chutes.ai` in the clear, as
  any provider's do; at the lowest reasoning effort their thinking is switched off. A
  model whose id ends in `-TEE` is only ever sent **end-to-end encrypted**: sealed on
  this machine to the key of one of its instances, an Intel TDX machine a third-party
  miner runs, after that instance is attested (Intel's and NVIDIA's checks, its quote
  binding that key to our nonce, its VM image one Chutes publishes). Its reply streams,
  each piece held to its number: a piece dropped, repeated or out of its place, or a
  stream cut short, is refused in words. **Why only partial privacy**: the program that
  holds the key inside the instance (Chutes' `chutes-aegis.so`, a closed binary) is
  admitted by Chutes' signature, not measured, and the list of measured images is
  Chutes' own. A Chutes key goes to Chutes' three addresses - `llm.chutes.ai`,
  `api.chutes.ai` (where its encryption goes) and `claude.chutes.ai` - and nowhere else.
- **Tinfoil** (preliminary): every model is **end-to-end encrypted** to Tinfoil's router
  enclave, attested with Tinfoil's V3 attestation before anything is sent: the app
  fetches the router's attestation document from `inference.tinfoil.sh` itself, for a
  fresh random nonce and without the key, and checks it on this computer (the hardware's
  report, the release's Sigstore record, the router's repository). The document carries
  everything it is checked against, so nothing else is contacted: not GitHub, AMD,
  Intel or Tinfoil's other services. Requests are sealed **post-quantum** (ML-KEM-768
  with X25519) where the document offers it, as it does now, over a connection pinned to
  the enclave's attested TLS key, so not a byte of the request goes to anything else; the
  banner, the Details and each message's mark say "post-quantum" (or "X25519 only"
  where this computer's cryptography has no ML-KEM). An attestation is used for five
  minutes at most, and never past the deadline its document names. Tinfoil sees your
  account, the model, the timing, the sizes and the cost, never the text. Its key goes to
  `https://inference.tinfoil.sh` and nowhere else. It needs Tinfoil's client and its V3
  verifier: the AppImage carries both; from source, `tools/install-private-mode.sh`
  installs both. Without the verifier nothing is sent, and nothing falls back to the
  older attestation. (NanoGPT's `private/` models are attested with Tinfoil's older
  format, through NanoGPT's relay, as before, until that relay serves the V3 one.)

Outside Privacy Mode a Tinfoil model, or a Chutes `-TEE` one, is still sealed, to an
enclave attested before the request goes; the web search is never run for it, since the
query would go out in the clear.

## Choosing models

Settings shows the three model fields, each with its provider and a **Browse…** button.
That opens a searchable list of everything the provider offers, with price per million
tokens, context length and capability flags. Type to narrow it, or tick **Vision only** /
**Free only**. The vision field filters to models that actually accept images, unless the
provider's list does not say which do; then all are listed, and the browser says so.

| Field | Used by | Wants |
|---|---|---|
| Text model | answering: clipboard operations, translation, questions about images, and follow-ups | everyday quality |
| Premium text model | answering instead of the text model when **Use premium text model** is ticked; **Premium** in the model menu | your best text model |
| Vision model (OCR) | OCR's transcription, stage one of Translate image selection, reading the image for a model that cannot see, and reading its text for a web search | a cheap, literal reader |

A `private/` model is end-to-end encrypted, and is only ever sent sealed, in a private
conversation: chosen here, outside Privacy Mode, it is refused before anything is sent,
web search included. Use it under **Settings > Privacy** instead. That holds however it
is written - `Private/…`, or with a space before it - wherever the app judges it:
Settings and the model browser count it end-to-end encrypted, and a private conversation
seals it. (Up to 4.2.0 only the refusal here read it so; Settings called it *not TEE*.)

**How private each model is** is shown beside it on the General page, in the **Privacy**
column of the model browser, and under the list when one is selected, read from where it
would be asked: **Highest privacy** (NanoGPT's `private/` models and every Tinfoil
model: end-to-end encrypted to an attested enclave whose software is measured),
**Partial privacy** (NanoGPT's `TEE/` models, whose text passes NanoGPT's gateway in the
clear, and Chutes' `-TEE` models, encrypted all the way to a key that rests on software
Chutes signs) or **Not private** (every other model, whose provider can read your text).

The vision model runs on every capture, so it is worth keeping cheap. Whether a question
about an image is answered from the picture itself comes down to the answering model:
pick one that accepts images (the **Capabilities** column says `vision`) and it will be
given the image. Any other model is one menu away in the chat window.

The list comes from the provider (NanoGPT's `/v1/models?detailed=true`, OpenRouter's
`/api/v1/models`, an Ollama server's `/api/tags`) and is cached for six hours, one file
per provider; the refresh button re-fetches it. It is fetched again in the background
when Settings is saved, when **Browse…** opens on a NanoGPT list more than ten minutes
old (the old list is shown meanwhile), and a request whose provider has no list at all fetches it first:
how a request is shaped - a model's reasoning effort, an Ollama model's own temperature,
whether it sees images - comes from it.

**Paused models are not shown.** NanoGPT takes a model off for a while when its host is
overloaded or cannot be verified, and says so in its list; some `TEE/` models go on and off
within minutes. The browser leaves them out, and says under the list how many were, and
whether the model set now is one of them. A paused model stays set and is used again once
NanoGPT offers it; asked meanwhile, it answers with an error, and **Test connection** says
it is paused.

The defaults are `moonshotai/kimi-k3.2-flash` for text and for images, and
`anthropic/claude-sonnet-5.6` as the premium model. A settings file still on an old default
that NanoGPT no longer offers (`deepseek-ai/DeepSeek-V3.1-Terminus`, `gpt-5-chat-latest`)
is moved to today's; any other model in it is kept.

## Reasoning effort

Some models always think before they answer — GLM 5.3, Kimi K3, Claude's `:thinking`
models — and at their own default some think at great length. Measured: `private/glm-5-3`
spent a 20,480-token limit reasoning about a 5,000-character translation and never
started it. **Settings > Advanced > Reasoning effort** sets how hard they think: **none**,
**low** (the default), **medium** or **high**. At low, that translation took 13 seconds.

**None only works for models that support switching their thinking off** — those whose
listed levels include `none`, such as `deepseek/deepseek-v4-pro`. Models that always think
cannot: nano-gpt refuses it for GLM 5.3 ("always thinks and does not support disabling
reasoning"), so with None they are asked for their lowest level instead, which for GLM
measured 0 to 7 thinking tokens on ordinary requests.

It is sent only to models that always reason, which the provider's model list marks by the
effort levels it offers, and each gets the nearest level it has (GLM offers low, high and
max, so medium becomes high). A model that thinks only when asked, such as
`deepseek/deepseek-v4-pro`, is never sent it: asking switched its thinking on. **Max
response tokens** is the answer's length; a model asked to reason gets room to think on
top of it, and is billed only for what it uses. A reply that still runs out of room says
so — cut off, or all thinking and no answer — and names the setting to change.

## Privacy Mode

How the app handles your security and privacy as a whole - every service it contacts and
what each is sent, what it keeps on this computer, and what it cannot protect you from -
is set out in [Security and privacy](docs/security-and-privacy.md). To report a
vulnerability, see [SECURITY.md](SECURITY.md).

Tick **Privacy Mode (TEE models only)** in the tray menu, or in **Settings > Privacy**, and
every operation - translation, OCR, questions about text or a screen region, and every
follow-up - goes only to the models set there, never to the ones above:

| Field | Used by |
|---|---|
| Private text model | answering, as the text model does outside Privacy Mode |
| Private premium model | answering instead, when **Use premium text model** is ticked |
| Private vision model | OCR's transcription, stage one of Translate image selection, and reading the image for a private model that cannot see |

Besides NanoGPT's `TEE/` and `private/` models, these can be **Tinfoil's** (written
`Tinfoil::glm-5-3`; the highest privacy) and **Chutes' `-TEE` models**
(`Chutes::Qwen/Qwen3.8-27B-TEE`; partial privacy): **Browse…** lists NanoGPT's, Tinfoil's
or Chutes' private models, and fills the name in. Each is sent with its provider's key
from Settings > Providers, as it was when the conversation started, through its own
end-to-end encrypted client. Both are preliminary.

In a private conversation the model menu offers these three, and **Other TEE model…**
lists only private models; whatever is chosen is attested before anything is sent to
it. **A conversation moves only to a model at the same level of privacy or higher**: one
that started on a `private/` or Tinfoil model may move to another of those, never to a
`TEE/` or Chutes one, and says so in words; one on a `TEE/` or Chutes model may move to
any private model. **Every model given anything of a conversation is held to the same
rule**, not only the answering one: a private vision model less private than the
answering model is refused for an operation on a capture or a picture (Settings >
Privacy says so beside the models), and so is a follow-up answered by a role, or a model
chosen from the menu, less private than the conversation. Outside Privacy Mode the same
holds for a conversation answered by a Tinfoil model or a Chutes `-TEE` one: its vision,
premium or text role is not given anything of it, in the clear, unless it is at least as
private. Each refusal names the role and both levels, and nothing is sent. A conversation lists only the models it has used or is about to: its
first step's and its answering model's, then any chosen along the way.

**Browse…** beside them lists only models that run in an enclave. There are two kinds:

- **`TEE/` models** run inside a trusted execution environment. Before anything is sent,
  the app attests the enclave with a fresh nonce, and checks every signature itself:
  - the Intel TDX quote must bind the key that signs replies to that nonce: directly, as
    nano-gpt serves it, or, in RedPill's own form, by binding the gateway's keys, that
    key among them. Beside it the app asks for RedPill's gateway's own report, with a
    nonce of its own (since Nov 10 2026), whose quote binds the gateway's whole keyset -
    the keys that sign each reply's record and the key of its receipts - to that nonce.
    One for another nonce is refused;
  - the quote is verified the way Intel's own Quote Verification Library does it: its PCK
    certificate chain up to Intel's SGX Root CA (pinned in the app, not taken from the
    quote), every certificate that signed another a CA allowed to (its basic constraints,
    path length and key usage), the quoting enclave's report, the quote's signature,
    Intel's revocation lists, and Intel's TCB information for the platform, its TDX
    module and its quoting enclave, signed by Intel's TCB signing certificate - issued by
    Intel's root itself, not by any other certificate under it. What Intel's service
    sends that cannot be read - a revocation list that is none, an issuer chain or a
    signed document left out - is refused, as a bad signature is: only the service out of
    reach leaves the TCB unchecked. (Up to 4.2.0 either did.) The quoting enclave must be
    Intel's TDX quoting enclave, as Intel's own identity of it describes it, on every
    quote, even when Intel's services are out of reach. A debug TD is refused;
  - the GPU evidence, made with the same nonce, goes to NVIDIA's attestation service with
    the app's own nonce, whatever nano-gpt's copy names, and its answer is checked in
    turn: every token's ES384 signature against NVIDIA's published keys, the nonce, the
    validity window, each GPU's token against the digest the overall verdict lists, and
    each GPU's measurements, secure boot and debug state. If NVIDIA's keys cannot be
    fetched, the ones fetched before are used. With none at all, the signatures go
    unchecked, but everything else is still checked: the nonce, the validity window, each
    GPU's token against the verdict's digest, and each GPU's own verdict.

  Every reply of a model whose provider signs them is then checked against the record
  nano-gpt keeps of it, signed by the attested key (Chutes signs none: see below). The
  record holds the hash of the reply as the enclave's gateway sent it, and the app
  hashes every byte of the reply as it arrives: the two must match, so the answer you
  read is the one the attested key signed for. The gateway's own signed
  receipt for the reply (RedPill's, Nov 2026) comes with the record, and is checked too:
  signed by a key the attestation published, for the same reply, saying the model it
  came from was verified, and served after the request was sent (five minutes' leeway
  either way for the two clocks), so that an earlier exchange handed back whole, its
  record and receipt with it, fails. A record that comes with no receipt says neither, so
  its reply reads *reply not verified*. (Up to 4.2.0 only the record's signer was checked,
  which said nothing of the text shown; up to 4.4.0 a receipt was not held to the
  request's time; up to 4.11.0 a record with no receipt could still read *verified*.) The enclave is attested again before the next message
  once its attestation is 15 minutes old - time the computer spent asleep counts - and
  after an answer whose check failed, Strict or not (up to 4.4.0, only with Strict), and
  the banner follows it. An attestation is given three minutes in all, and evidence the
  app cannot read is refused. Your text still passes nano-gpt's gateway in the clear on its
  way in - attestation proves where the model runs, not that nano-gpt cannot read the
  request.

  And where it runs is only partly shown. By Nov 2026 every `TEE/` model nano-gpt
  attests but Chutes' own comes through RedPill's gateway (`aci/1`), which passes each
  request on to the model's host. Its quote is the gateway's own; the GPU evidence is
  made with the app's nonce, but nothing in the quote commits to it, so those GPUs may
  be another machine's - the model's host's, passed on - and the banner says so, *GPUs
  not tied to the quote* (since 4.4.0); that the model itself runs in an enclave is not
  in the attestation at all. So such an attestation is partial: the banner reads **TEE
  gateway attested** (since 4.4.0; up to 4.3.1, *TEE attested* whatever was attested),
  turns amber, *RedPill's gateway, not the model's host*, and **Strict** refuses it. The
  banner, **Details…** and **Check attestation** each say first what was attested and
  what that leaves to someone's word: for the gateway, that the machine running the
  model is the gateway's word, in each reply's signed receipt; for Chutes, that its
  instances sign no replies, so nothing shows which one answered. The gateway's own
  report binds its receipt keys to the hardware: where the key that signs a model's
  records is one of the keys it binds, the receipts are checked under them, and every
  key it binds may sign a reply's record.
  Where NanoGPT has no such report for a model, or its keys do not include the signing
  key, the quote binds the key that signs each reply's record but not the keys of the
  gateway's receipts, which are only published beside it: a receipt's word that the
  model was verified then rests on nano-gpt's relay, not on the hardware, and the
  banner says so, *receipt keys not in the quote*, whether the keys come or not. (Up to
  4.3.0 it said so for every one of them.) Keys the gateway attests that have expired
  are refused outright. For a model whose own enclave is attested, and sealed end to
  end, use a `private/` model, as the defaults now do.
- **`private/` models** are nano-gpt's Private Mode: **end-to-end encrypted**. The body is
  sealed on this machine to a key only the attested enclave holds (Tinfoil's router,
  measured by AMD SEV-SNP or Intel TDX, its release checked against Sigstore), and the
  reply comes back sealed. Nothing goes to the enclave that the encryption did not seal:
  a request it would pass on as it came is refused before it is sent. Only a successful
  (2xx) reply is opened; any other, a redirect included, is refused unread. What
  nano-gpt's relay writes in an error is never sealed, so an error quotes it as the
  relay's, on one short line, without line breaks or characters you could not see: it
  cannot pass for the model's answer. The enclave is attested again before a message
  once its attestation is five minutes old, time asleep included. nano-gpt relays
  ciphertext: it sees your account, the model, timing, sizes and cost, never the text.
  It costs 5% more than the `TEE/` twin. NanoGPT also holds about $1 of your balance
  while each such request runs, whichever model it is, and gives back what was not used
  (measured in December 2026): with less than that left, or several requests at once on a
  small balance, it answers *Insufficient balance*.

The defaults are end-to-end encrypted: `private/gemma4-31b` answers and reads images, and
`private/kimi-k3-1-pro` answers when **Use premium text model** is ticked. They need
Tinfoil's client, which the AppImage carries (see below). Up to 4.10.0 they were
`private/deepseek-v4-1-flash` and `private/glm-5-3`: a settings file that names them keeps
them. The second still works; the first was replaced in December 2026 by
`private/deepseek-v4-1-flash-1214`, to be chosen in its place. Up to 4.0.0 the defaults were
`TEE/glm-5.3-flash`, `TEE/glm-5.3` and `TEE/qwen3.8-27b`, which attest only as RedPill's
gateway (above); GLM 5.3 Flash and Qwen have no `private/` version. A settings file that
names them keeps them, amber banner and all, and with **Strict** on they are refused:
choose `private/` models under **Settings > Privacy**.

The `TEE/` models' replies were signed in Sept 2026. By Nov 2026 RedPill had replaced
per-reply signatures with signed receipts (its `aci/1`), and nano-gpt's lookup, which for
a while found no record of any reply, finds one by the receipt id a reply's headers name:
the record and the receipt are checked as above, and a record not yet ready is waited
for a while. A reply that names no receipt is looked up by its own id, once; one whose
provider keeps no record reads *reply not verified* - its enclave was still attested
before anything was sent to it. Up to 3.4.0 the vision default was `TEE/qwen3.6-27b`,
whose attestation came relayed for a nonce of the relay's own choosing, which was
refused; a config still naming it is moved to today's default. (Since Nov 10 2026 it is
attested through RedPill's gateway instead: see below.) **Check attestation** in
Settings attests both enclaves on the spot, which is free; **Test connection** sends the
private text model one short request, checked end to end.

**When a model is attested.** Attesting takes a few seconds, so the app does it early and
does not repeat it needlessly:

- It starts when a private chat window or compose dialog opens, and again as you type if
  what was attested has grown old, so that it is mostly done by the time you send. Only
  the attestation's own requests are made: nothing you type is part of them. Windows that
  open to read something on this computer - a dictionary entry, **Search Encyclopedia** -
  contact nobody until you type a message in them.
- What an enclave proved serves all your private conversations, a window opened after
  another has closed included, until it is 15 minutes old for a `TEE/` model or a Chutes
  one, five minutes for a `private/` or a Tinfoil one. Its age counts from when it was
  attested, not from when a window closed. A conversation with **Strict** on holds it to
  Strict all the same. A new window asks again for itself where Intel's or NVIDIA's
  services, or the gateway's report, were out of reach the time before.
- An answer whose check failed, or an enclave whose key has changed, in one conversation
  has the model attested again for all of them.
- It is kept in memory only, and is gone when the app quits. **Check attestation** never
  uses it: it always asks the enclave.

(Up to 4.10.0 every conversation attested its models for itself, and only once you sent.)

What you see:

- **Before sending**, the compose dialog carries a green Privacy Mode note naming the models,
  and its button reads **Send privately**. Web search is unticked and cannot be ticked.
- **In the chat window**, the header shows a lock and `Privacy Mode · <model>`, and a banner
  above the transcript reports each enclave: neutral before anything is checked, green
  once it has proved itself (**TEE attested**, or **End-to-end encrypted**), amber if it
  proved less than it could - no GPU evidence, GPU evidence its quote does not commit to
  (*GPUs not tied to the quote*), an Intel TCB status other than
  `UpToDate` (named as Intel names it), Intel's or NVIDIA's services out of reach,
  RedPill's gateway (**TEE gateway attested**) or its receipt keys outside the quote
  (above), a Chutes model whose
  gateway could not be asked about (*RedPill's gateway unchecked*, below), or an enclave
  running
  an older release, or one whose release could not be looked up (with **Strict** on,
  such an enclave is refused instead) - and red if it was refused, until
  it next attests well. Each `TEE/` model's line begins with what was attested and what
  that leaves to someone's word, and the banner's tooltip says what each shortfall
  costs (as **Check attestation**'s result does in Settings). **Details…** lists
  everything that was checked, and what was not. The status line follows each step: attesting, sending, receiving,
  checking the signature.
- **On every turn**, a badge. Your message reads *Sealed end-to-end* when it went
  sealed. Sent to a `TEE/` model, it reads *Sent to the TEE model…* while its reply is
  on its way, then *Received by the attested TEE* only once the record of every reply
  made from it - the transcription, a reading of a picture, the answer - signed by the
  attested key, holds; otherwise *⚠ Not shown to reach the attested enclave*, in amber,
  as after a Stop or an error once it had gone: nano-gpt routes each request, Chutes
  signs no replies, and a model may be served elsewhere when its provider is busy. Once
  received, it stays so whatever **Ask again** shows: the same text was received. (Up
  to 4.3.1 it read *Sent to attested TEE* whatever its reply showed.) Answers read
  *TEE · verified* - the attested key signed the record of the exact text that arrived -
  or *End-to-end encrypted*. *TEE · signed, text not
  compared*, in amber, is a record the attested key signed whose text can not be
  compared with the reply, because nano-gpt rewrites that model's
  (`TEE/gemma-4-31b-it`). Since December 2026 nano-gpt also takes the
  price RedPill charged out of the replies of every model RedPill serves (`TEE/glm-5.3`
  among them), after they were signed. The app finds that price and puts it back: if the
  reply is then exactly the one signed, nothing else in it was changed, and it reads
  *verified*. The badge's tooltip says so, with the price. The price is worked out on your
  computer, and nobody is asked for it. Where nano-gpt says it changed a reply and the
  price cannot be found in a few seconds, or a reply was cut short and has no whole to
  compare, it reads *TEE · reply not verified*: nothing then says that more was not
  changed. (Up to 4.10.0 replies with their price taken out read *check failed*, and the
  model was attested again before every message; up to 4.11.0 one whose price could not
  be found, or that was cut short, read *signed, text not compared*.) *TEE · check
  failed*, in red, is a
  record signed by another key or for other text, or a receipt that does not hold or
  that the gateway served at another time than this request; a
  reply no record could be read for, or one Chutes answered, which signs none, reads
  *TEE · reply not verified*, in amber, as does one whose record came with no receipt. (Up to 4.2.0 an answer read *signed by attested
  enclave* whatever its text.) Each badge's tooltip says what its check showed and
  what is someone's word: for a model RedPill serves, the key that signed is the
  gateway's, and the machine that ran the model is the gateway's word, in its receipt;
  and that the text passed nano-gpt's servers in the clear. With **Name the provider
  behind each TEE reply** on (below), a verified or signed answer also names who ran it:
  *TEE · verified · run by Phala*.

A conversation that starts private **stays private until its window is closed**. Its
models are fixed when it starts, and nothing in it reads the setting again: switching
Privacy Mode off, or choosing different models, changes only conversations that start
afterwards. Its model menu can reach only TEE models, and it has no web search - a search
query is made from your text and would carry it to a search provider in the clear. A compose dialog opened in
Privacy Mode sends privately even if the mode is switched off before you press Send.

Privacy only ever tightens. **Switching Privacy Mode on makes the conversations already
open private from their next message** - the encyclopedia's reader among them, so that a
citation followed from a private answer is read and asked about privately: each shows the
banner, its model menu offers the private models, and its **Search the web** box is
unticked and greyed. What it sent
before went where it went, and those turns carry no badge; an answer already on its way
comes from where it was asked. A window whose private models cannot be used sends nothing
until they can, or Privacy Mode is switched off again - it never falls back to the
ordinary models - and the tray says how many conversations went private, or are waiting.

Nothing is ever sent if an enclave cannot be attested. A `TEE/` model is refused with the
reason if it offers no attestation, if its quote does not bind the nonce, fails a
signature, chains to anything but Intel's root, is revoked or comes from a debug TD, if
its quoting enclave is not Intel's, if Intel has revoked its TCB or lists none it meets,
if its chain passes through a certificate that is not a CA allowed to sign it, if its TCB
information is signed by anything but Intel's TCB signing certificate, issued by Intel's
root, if what Intel's service sends cannot be read, if the keys it attests have expired,
or if NVIDIA's verdict is unsigned, for another nonce, out of date
or negative - even with NVIDIA's keys out of reach, its nonce, its time and each GPU's
verdict are checked - or if Python's cryptography package is not installed, without
which none of these signatures can be checked. So is an operation started with a non-TEE
model configured. It never falls back to the ordinary models.

**Strict** (Settings > Privacy, off by default) asks for everything. An enclave that
proved less than it could - anything that would turn the banner amber - is refused, with
what it lacked named, and nothing is sent. With nano-gpt's `TEE/` models as they are in
Nov 2026, all but Chutes' own attested as RedPill's gateway, and those Chutes serves first
answered by it now and then, Strict takes `private/` models, and only the `TEE/` models
Chutes alone serves (`TEE/kimi-k3`, `TEE/gemma4-31b`). *GPUs not tied to the quote*
(4.4.0) changed none of that: every model it applies to fell short for the gateway
already, and a Chutes instance's quote is tied to its GPUs. After an answer not
verified - no record of it could be read, or its text could not be compared - that the
keys its model's attestation bound were to sign, Strict has that model attested again
before it is sent anything more, as every conversation does after an answer whose check
failed, and the answer's badge says so; if it attests well, the conversation carries on. For a model whose provider keeps no record,
that is before every message, a few seconds each. Chutes' answers, which are signed by
nothing, are not attested again for that. An end-to-end encrypted
enclave attested again in the middle of a request - after nano-gpt's relay says its key
has changed - is held to the same, and the banner then names the enclave the message is
sealed to. (Up to 3.4.0 the banner went on naming the enclave attested before.) Like the
models, Strict is fixed when a conversation starts. **Check attestation** follows the box
as ticked.

nano-gpt retires Private Mode models from time to time, and the enclave - Tinfoil's
router, whatever the model - would still attest. So before a `private/` model is first
used in a conversation, it is looked up in nano-gpt's public list of them (no key is
sent). If it is gone, nothing is sent: the banner reads **No longer offered**, the model
button says so, and a dialog offers the end-to-end encrypted models the list still has -
**Ask again with it** asks your question again with the one you pick, and the
conversation carries on with it. **Check attestation** in Settings shows such a model as
*no longer offered*; new conversations use the models under **Settings > Privacy**, so
choose another there too. A list that cannot be read says nothing either way.

`TEE/` models come from several providers, which attest differently. Checked across
nano-gpt's list (Nov 10 2026):

- **Most** send one enclave's quote, binding the key that signs its replies to our nonce.
  That enclave is RedPill's gateway for every one of them (`aci/1`), which passes each
  request on: partial, as above. The gateway's own report binds that key with its
  receipt keys on every one, so none of them falls short of the receipt keys any more.
- **Chutes' models** send every instance that could answer. Each instance's quote binds
  its own key, and that key signs a body carrying our nonce, the quote and its GPU
  evidence. Every instance is checked in full, and one that failed to attest refuses them
  all. They sign no replies, so their answers read *reply not verified*. Those Chutes
  alone serves (`TEE/kimi-k3`, `TEE/gemma4-31b` and its thinking version) attest in
  full. Those it serves first (`TEE/glm-5.1`, `TEE/glm-5.2`, their thinking versions,
  and `TEE/kimi-k2.6`) are answered by RedPill's gateway now and then instead, so the gateway is attested too: a
  reply it answers names a receipt, and is checked against the gateway's keys like any
  other, and the banner names the gateway, which Strict refuses. If NanoGPT cannot give
  the gateway's report for a Chutes model just then, for any reason but that RedPill
  does not serve it, the banner says *RedPill's gateway unchecked*: an outage never reads
  better than the report would. Chutes' evidence can take a minute: an attestation is
  waited for up to 90 seconds, and one that timed out at the provider is asked once more
  with a new nonce.
- **Models whose own evidence is relayed for the relay's nonce** (`TEE/deepseek-v3.2`,
  `TEE/qwen3.6-27b`) were refused, since such quotes would read the same if replayed.
  RedPill's gateway answers them, so since Nov 10 2026 they are attested through the
  gateway instead - for our nonce, its keys checked as any other's, their replies
  checked against them with their receipts - and the banner says *RedPill's gateway, not
  the model's host, no GPU evidence*: their own enclaves are then the gateway's word in
  each receipt. So is a model whose own report timed out (a 504), and timed out again
  when asked once more. A reply of either, as of any other, is *verified* only with a
  receipt that holds under the gateway's keys; one without reads *reply not verified*,
  saying the receipt was missing. One whose own report
  could not be had for any other reason - nano-gpt's rate limit, an outage - is refused
  as before, whatever the gateway says: a model Chutes serves first would otherwise go to
  instances nobody attested.
- **Tinfoil-hosted models** (`TEE/deepseek-v4.1-flash`, `TEE/kimi-k3.1-pro`,
  `TEE/llama3-3-70b`) offer no attestation here. nano-gpt says fresh attestation for them
  only comes through Tinfoil's own flow, which is what their `private/` versions use.

An error names the model it came from, and its part in the conversation: the vision
model reading an image, or the text, premium or private model answering.

What a `TEE/` model's attestation proves is genuine, current hardware - an Intel TDX
machine Intel has not revoked, not a debug one, and NVIDIA GPUs where their evidence is
offered - holding a live key bound to the app's fresh nonce; and a verified reply, that
the text you read is the text that key signed for. It does not prove which software runs
there: no measurement in the quote is compared with a published one. Nor what was sent:
the record hashes your request as nano-gpt passed it on, which the app cannot reproduce.
And where RedPill's gateway answers, that the model's own host is an enclave is the
gateway's word in each receipt; where nano-gpt has no report of the gateway's own, its
receipt keys are not in the quote either (above); and the GPUs NVIDIA vouches for are
not tied to the quote of the machine attested.

**Name the provider behind each TEE reply** (Settings > Privacy, off by default, since
4.4.0) says which provider RedPill's gateway passed a reply on to - Phala, Fortanix,
NEAR AI, 0G, Tinfoil's router - beside the answer's badge: *TEE · verified · run by
Phala*, its tooltip saying what RedPill's record says of that machine. After a reply
whose receipt holds under the attested keys, the app reads RedPill's public record of
the gateway's session with that machine, which the receipt names by its SHA-256, from
`https://api.redpill.ai/v1/aci/sessions/…`, and believes it only if its hash is the one
the signed receipt names and the reply was served within the session's time. That
request goes to RedPill directly, not through nano-gpt, through the proxy if one is set:
RedPill sees this computer's internet address (or the proxy's) and that one of its
models was used around then. Only the session's id is sent, never your messages or your
key. Each session's record is read once while the app runs (a session lasts about an
hour), never more than 1 MB of it, and never for a model Chutes serves itself, whose
records are megabytes each, one an instance. A record that cannot be read or believed
names nobody and says why; the badge's state never changes. What it names is RedPill's
word, matched to the receipt the attested gateway signed: this app does not check that
machine. It takes effect from the next reply, in conversations already open too, and
switched off, nothing more is looked up. **Details…** says it is on, and so do
`--probe` and **Diagnostics**.

The signature checks need Python's `cryptography` package (`python3-cryptography`; the
AppImage carries it). Without it no `TEE/` model can be attested, so none is used:
Settings and Diagnostics say so, and nothing is sent to one.

**End-to-end encryption needs Tinfoil's client.** The AppImage carries it. Running from
source, install it once:

```bash
tools/install-private-mode.sh           # restart the assistant afterwards
tools/install-private-mode.sh --remove  # and to take it out again
```

That installs Tinfoil's SDK and what it depends on - exactly the wheels
`packaging/private-mode.lock` pins by sha256, nothing else, from PyPI over https,
whatever this machine's pip settings say - into
`~/.local/share/da-assistant/private-mode`, which the app puts first on its path; and,
beside it in `~/.local/share/da-assistant/tinfoil-v3`, Tinfoil's V3 verifier (tinfoil
0.16.1 alone, from `packaging/tinfoil-v3.lock`, the same way), which Tinfoil's own API is
attested with. That one cannot share a process with the SDK above, which NanoGPT's
relay still needs, so the app runs it in a process of its own; it is put in place only
once it has verified a recorded attestation document. Run it again after updating the
app from source. (Up to
4.2.0 an index or an insecure host set for pip - `PIP_INDEX_URL`, `PIP_TRUSTED_HOST`, a
`pip.conf` - applied to it; the hashes held all the same.) It does
not touch system packages, and it runs no code from nano-gpt: nano-gpt's own client is a
Node proxy run with `npx …@latest`, which would let the party the encryption keeps out
update the code that holds your plaintext. `--probe` and **Diagnostics** say whether it is
installed. To move to a newer SDK, change `packaging/private-mode.in` and run
`packaging/lock-private-mode.sh`.

The implementation is ported from StoryLoom, which talks to the same models.

## Web search

The search runs on NanoGPT, with its API key, whichever [provider](#providers) answers
the question; without that key nothing is searched and the model answers from what it
has. A search that could not run is said - in the status line, and at the end of the
answer, which then comes from what the model already knew.

Three levels of control, narrowest first:

- **Per request** — the **Search the web** box on the send dialog, next to the character
  count or capture size. This is the one that governs the message you are composing.
- **Per follow-up** — the **Search the web** box beside the paperclip in the chat window,
  which applies to each message you send from it. In Ask anything, which has no send
  dialog, it governs the first message too.
- **Default** — **Settings > Web search**, which seeds the send dialog and Ask anything's
  box; the chat window's box otherwise takes the send dialog's choice.

The first message of an operation is already streaming by the time the chat window
appears, so the send dialog is what decides whether that message searches; the chat
window's box picks up from the follow-up onwards.

The app runs the search itself, against `POST /api/web`, and hands the results to the
model — rather than appending `:online` to the model name and letting the chat endpoint
search on its behalf.

That is not a matter of taste. With `:online`, the query is derived server-side from your
latest user message, so anything else in that message is what gets searched for: a
paragraph asking the model to cite its sources once turned a question about Japanese song
lyrics into a search about how search engines work. And the sources never come back —
measured against the live API, a request that demonstrably searched (16,821 prompt tokens
against a 73-token control) carried none of the documented `x_nanogpt_search_*` fields,
streaming or not.

Searching directly fixes both. The text model first turns the question and the material
into a query — the exception name rather than the whole traceback, `0x80070643 KB5034441`
rather than "what does this error mean" — because a stack trace pasted into a search box
finds nothing. Measured, that literal paste returned HTTP 504 and no usable results, while
the crafted `psycopg2.errors.DeadlockDetected deadlock detected` returned four exact
Stack Overflow and GitHub issue threads. It costs one cheap call per searched request and
can be turned off under **Settings > Web search**. If the model cannot write a query (its
provider is down, or it answers with an explanation instead), nothing is searched: the
message as it is - a pasted page, the text read from a capture - is never sent in its
place, and the answer says it was not searched.

With it off, the query is built from the question you asked and the material it is about — for an image query, the text the vision model read out of the capture —
rather than scraped back out of the prompt, which carries labels the model needs and a
search engine trips over. Measured, `Can you identify this song? --- Text visible in the
image: <lyrics>` returned two on-target results out of five, the rest generic "identify
any song" tools; the same lyrics without the scaffolding returned five out of five. The
results come back as titles, URLs and page text, and the **Sources** list is built from
what was actually fetched. It also keeps working on any model — the Responses endpoint, which does return
proper citations, refuses Anthropic models for hosted tools.

| Setting | Values | Effect |
|---|---|---|
| Let the model write the search query | on/off | crafts the query from the capture |
| Mode | `off`, `standard`, `deep` | search depth, where the provider has one |
| Provider | linkup, tavily, exa, kagi, perplexity, valyu, brave, sofya | which search runs |
| Results | `low` 3, `medium` 5, `high` 8 | how many pages reach the model |
| Exa depth | `fast`, `auto`, `neural`, `deep`, … | exa's depth, in place of the mode |
| Kagi source | `web`, `news`, `search` | see below |
| Valyu search type | `all`, `web` | scope |

**Kagi is worth understanding before you pick it.** `web` and `news` are enrichment tiers
at \$0.002; `search` is full web search at \$0.025. Enrichment will not identify a song
from its lyrics, and does not announce that it cannot — it simply returns nothing useful.
The dropdown says which is which, and the default is `search`.

**Which provider returns anything** is worth measuring rather than assuming. Asking the
same question about the same screenshot, through this app, against the live API:

| Provider | Prompt tokens injected | Cost | Identified the song |
|---|---|---|---|
| `linkup` | ~15,000 | ~\$0.041 | 3/3 |
| `kagi` (search tier) | next to nothing | ~\$0.013 | 2/3 |

**Citations.** Answers end with a **Sources** section of Markdown links, rendered as
clickable links that open in your browser rather than navigating the transcript. Because
the app ran the search, these are the pages it fetched — not a list the model was asked to
remember, and not something that has to be parsed back out of the prose.

The provider does expose search metadata of its own — `x_nanogpt_search_results`,
`x_nanogpt_search_annotations`, and `choices[0].message.citations` on search-native
models — and the client still reads those when they appear. Measured, they appear only
when the search ran through OpenAI-native search on a GPT-5 model, and never on a streamed
response, which is why they cannot be the app's source of citations.

Turn it off with *List the sources searched* under **Settings > Web search** if you
prefer terser answers.

**Results are untrusted.** A page can carry text written to steer the model. The results
reach it labelled as web content, to use as evidence and never as instructions; text in
them that looks like instructions to the model is named to it, which is told to ignore it,
and the answer says so too; and characters no one can see - a sentence written in
invisible Unicode tag characters, bidi controls, zero-width spaces - are taken out before
the model reads them.

**Linkup keeps nothing.** It is the one provider NanoGPT allows under Zero Data Retention.
Chosen as the provider, it is the only one ever asked: a search that fails there is not
made with another. With any other provider, a search that fails on NanoGPT's side is made
again with Valyu, and one refused because your NanoGPT account requires zero data
retention with Linkup; the model is told which ran, and the answer says so.

## Look up word

A simplified GoldenDict: it looks a word up in every dictionary in a folder you choose
and shows each one's entries under its name, with cross-references as links that look
their word up in turn. Below them is the ordinary chat box, so you can ask about what
you are reading - "what is the difference between senses 2 and 3?", "which of these is
British usage?" - and the answering model is given the entries, the latest few lookups'
worth, to answer from and quote.

- **Dictionaries**: DSL (`.dsl`, `.dsl.dz`, as GoldenDict and Lingvo use) and StarDict
  (`.ifo` with its `.idx`/`.dict`, compressed or not). Their file names may be in
  capitals, as dictionaries copied from Windows often are (`X.DSL.DZ`; `X.IFO` with
  `X.IDX` and `X.DICT.DZ`). A DSL may be UTF-16, UTF-8, or, as older Lingvo dictionaries
  are, in the Windows code page its `#SOURCE_CODE_PAGE` header names: `Latin`
  (Windows-1252), `Cyrillic` (1251), `EasternEuropean` (1250), `Greek` (1253), `Turkish`
  (1254), `Hebrew` (1255), `Arabic` (1256), `Baltic` (1257) or `Vietnamese` (1258); one
  that names none is read as Windows-1252. Choose the folder under
  **Settings > Reference**, where each dictionary found can be ticked or unticked, and
  dragged by its handle to its place - or nudged with its arrows: results come in that
  order. Dragging near the top or bottom of the list scrolls it. Lingvo's `_abrv`
  abbreviation files are skipped. Sounds, and the pictures in DSL entries, are not
  shown.
- **Entries look as GoldenDict shows them**: each dictionary's own colours, type sizes
  and the small pictures a StarDict dictionary keeps in its `res` folder (the Shorter
  Oxford's boxed sense numbers, its daggers and bullets). Of a dictionary's own HTML
  that much is kept - how its text is set, its links to the web and to other words, its
  pictures - and no more: nothing in an entry can place or size a box over the window,
  borrow the window's own badges, or fetch anything. It is closed off too, so one entry
  cannot run into the next, and shown to 4 MB at most, which no real one comes near,
  "[…]" standing for the rest. In the dark theme each colour is lifted to a shade of
  itself that reads on the dark background, each background a dictionary sets - a pale
  panel for a usage note, a highlight - is darkened to a shade of itself that the
  lifted text reads on, and its pictures get a white ground, so that one drawn in black
  on a transparent one still shows. What an entry hides stays hidden, and is not given
  to the model either.
- **Each word gets a page of its own**: looking up another - typed, or a
  cross-reference clicked - shows its entries in place of the last word's, and the
  questions asked about the last word go with it. **Back** and **Forward** in the header
  (Alt+Left, Alt+Right) go through the words, each with its questions and answers.
  **Shift+Enter** in the box adds a word below the ones on the page instead, to compare.
- **The bar under the header** has a button per dictionary - its own icon where it ships
  one, its initials where not, its name and description on hover (its `.ann`, or what
  its `.ifo` says of itself and whose it is). Release one to hide that dictionary's
  entries in every lookup in this window, and leave them out of what questions are sent
  with; press it again to bring them back. Only that window is affected. The **✕**
  beside a dictionary's name in a lookup does the same as releasing its button. The
  arrow before the name only folds its entries away: folded, they are still sent with
  your questions.
- **The files are read in place**; nothing is copied. Since an archive of a dictionary
  can carry links to your own files, a link is followed only so far: a dictionary that
  is one, to a file within the folder; a file beside a dictionary - its `.idx`, `.dict`
  and `.syn`, its `.ann`, its icon, its `res` folder of pictures - to one within the
  folder that dictionary is in, or a folder in that; a picture, to one within that `res`
  folder. A link to anywhere else is not read, and a StarDict dictionary whose `.idx` or
  `.dict` is one is not listed, as if the file were missing. Folders in the folder that
  are links are not looked in. A compressed file is unpacked only as far as a lookup
  needs, and never to more than 64 times its own size, nor past 2 GB: no dictionary
  comes near that, but a file made to fill the memory does. The first lookup indexes
  the headwords into `~/.cache/da-assistant/dictionaries.sqlite` - about 20 seconds and
  170 MB for 2 GB of dictionaries - and other windows do not wait for it. A dictionary
  is indexed again only when its files change: one replaced while the app runs, a newer
  edition copied over it, is read afresh at the next lookup. Nor is one whose files could
  not be indexed tried again before they change: what went wrong is kept with the
  index, and its button in the bar says it on hover, as the error log does. A file cut
  short is indexed as far as it goes. The index is only a cache: one that cannot be read
  is set aside as `dictionaries.sqlite.broken` and made again, and what it has of a
  dictionary no longer in the folder goes. The first lookup after updating from 3.4
  indexes every dictionary once more, for the new matching, and so does the first after
  updating from 4.7, to file each headword with how it sounds, for spelling.
- **Matching** ignores case, accents, punctuation and spacing, as GoldenDict's does:
  "e-mail" finds "email", "Łódź" finds "Lodz" and "encyclopædia" finds "encyclopaedia",
  and a word copied from a web page or a PDF with its curly apostrophe or long dash
  ("don’t", "o’clock") finds the plain one. Letters and digits count in every script, and
  so do the marks that make another letter of theirs, which are not accents: the kana
  voicing marks (ガラス is not カラス) and the breve of the Cyrillic й and ў (мой is not
  мои), while ё is found as е, as Russian is often written. A headword that is nothing
  but punctuation ("?!") is found as written. A word's own entries come before those it
  only matches loosely ("well" before "we'll"). DSL headwords are found with or without
  their optional parts, and a common inflection falls back to its stem ("studies" ->
  "study").
- **A word you cannot spell** is found as it was probably meant. With no headword
  matching it, the headwords one slip from it - a letter left out, added or changed, or
  two swapped - and those that sound nearly like it are compared with it, the slips of
  someone unsure of a spelling counting for less than others: a vowel for another
  ("seperate"), a doubled letter or not ("accomodate"), "ie" for "ei" ("recieve"), "f"
  for "ph" ("fonetik", phonetic), a silent letter left out ("sycology", psychology). A
  word in more of your dictionaries counts as a little nearer, being commoner. When one
  is clearly nearest, its entries are shown - "No entry for “recieve”; showing
  “receive”" - with the others nearly as near as links under **Or did you mean**. When
  several are about as near ("gaurd": guard, gourd), they are offered as links under
  **Did you mean**, and nothing is shown until you choose. A misspelt inflection is
  found by its stem ("recieved" -> receive). A word of four letters or fewer is never
  respelt by itself - too many words are a slip from it - nor one with a digit in it,
  and a name is a little farther from a word typed in small letters ("nashun" is
  nation, not Nashua). Headwords starting with what you typed are offered
  too, under **Nearby**.
- **Questions wait for a lookup**: one sent while a lookup is still running waits for it,
  so that its answer lands on the page it was asked about. **Stop** (or Escape) ends a
  lookup at once - indexing stops between one batch and the next, leaving the index as
  it was - and the window is yours again.
- **A folder on a network share** (SMB, NFS, or one mounted through FUSE: GVfs, sshfs,
  rclone) is asked whether it answers, by a process of the app's own, before anything
  looks there: one that has not answered in 10 seconds is taken to be gone, and the
  lookup says so rather than waiting for it. The window's bar of dictionaries is filled
  once the folder has been looked at, and Settings lists them the same way. A dictionary
  that could not be read for a reason not its files' - the share gone for a moment - is
  tried again a minute later.
- If the clipboard holds a single word of up to 45 characters, **Look up word**
  looks it up at once. The word stays selected in the search box so you can type
  over it. To look up a phrase, type or paste it into the box and press Enter.
- The lookup never leaves this machine and needs no API key. Questions about it are
  answered like any other conversation - privately in Privacy Mode - with web search
  off unless you turn it on.

## Search Encyclopedia and Ask Encyclopedia

For owners of the 2015 encyclopedia DVD the [README](README.md#the-encyclopedia) describes.
Both are off until you turn on **Settings > Reference > Search Encyclopedia and Ask
Encyclopedia**; until then they are not in the tray menu, and their shortcuts, if you set
any, are not bound.

**Search Encyclopedia** is for reading. The article fills the window as
the DVD presented it - every picture with its caption, each section's contributors,
films and sounds playable in place, the page's own "To cite this page" box at the end
(a picture's page carries its credit), links to other articles followed with **Back**
and **Forward** (Alt+Left,
Alt+Right). Search from the box in the header: the best match opens at once - an article
titled exactly what you typed, the longest of several - and the others wait under
**Results**. Words too common or too short to search for ("the", "who", "a") are left
out, unless they are all there is: then all of them are searched for together, so *The
Who* finds "Who, The". A word that no article has is taken for a misspelling, and
compared as Look up word compares one ([A word you cannot spell](#look-up-word)) with
the words of the articles' titles, section headings and opening lines. When one
spelling is clearly meant it is searched for instead, and the status line says so -
"Nothing matches “Neitzsche”: showing “Nietzsche”" - with any others nearly as near at
the top of **Results**. When several are about as near, nothing is searched for in
their place: they wait at the top of **Results**, which opens, each a search of its own
to choose. Those words are gathered the first time a search needs them, a few seconds
once a run, and the status line says so meanwhile. A word found only in the body of
articles, never in a title, a heading or an opening, is not offered as a spelling.
The DVD has no preview picture for its films, sounds and animations, so an article
shows a box saying what each one is - **▶ Video**, **♪ Audio**, **▶ Interactive** -
and clicking it opens it. Flash animations open in a window of their own.

If you copy a name or title of up to six words, **Search Encyclopedia** selects it
in the search box. Press Enter to search or type to replace it.

Questions are optional, and only about what you choose. **☆ Ask about this** tags the
article you are reading; tagged articles are listed above the question box, where ×
untags them. Tagging sends nothing: when you ask a question, the tagged articles go with
it - each whole, or for a very long one, the sections that best match the question -
and nothing else you have read does. With nothing tagged, the question is not sent.
**Hide answers** gives the reading the room.

**Ask Encyclopedia** uses the encyclopedia as its source. If you copy a question of
up to 25 words, it appears selected in the message box. Press Enter to send it or
type to replace it. Each question goes through four steps.

1. **Plan**: the model turns the question into what an answer would contain - names,
   terms, likely article titles - since the search matches words, not meaning.
2. **Search**: those searches, the question's own words and the titles, across every
   section of all three encyclopedias, their rankings combined; at most three sections
   from one article. A follow-up is searched together with the question before it.
3. **Check**: shown what was found, the model says whether it answers the question. If
   not, it says what to look for, and one more search follows.
4. **Answer**, from the passages found, treated as the authority: each statement cited by
   passage number, key facts quoted word for word.

**Strict**, on by default, tells the model to answer from the passages found and nothing
else, and where they have nothing on the question, to say so rather than fill in - and
if even the second search found little, the sources say so, and suggest switching Strict
off. Off, what the encyclopedia does not cover may be answered too, but only under a
heading of its own, *Not from the encyclopedia*. Strict is an instruction, which a model
can fail to keep: what the app checks, Strict or not, is the answer's quotations, not
what it says in its own words.
**Written for** chooses the reader: a General reader is answered from the
main Encyclopedia first, a Student from the Student Encyclopedia, a Young reader from the Elementary one -
each falling back on the others - and in words for that reader. The defaults for both are
under **Settings > Reference**.

The answer's quotations are then checked against the passages they cite, in whatever
quotation marks the answer's language uses: “…”, "…", ‘…’, „…“, «…», »…«, ”…”, »…», 「…」
or 『…』. A ’ that a letter follows is an apostrophe, not the end of a ‘…’ quotation; one
with a plural's apostrophe in it (‘the soldiers’ pay’) is read only to there, unless
citations follow its closing mark. Word for word means the same words in the same order,
case, spacing, quotation marks and dashes aside ("Europe — and" is "Europe—and"), with
an ellipsis ("…", "...", ". . .", "[…]") where words are left out, and each stretch
between ellipses beginning and ending where a word of the passage does: "legal in
Ireland" is not in "illegal in Ireland", nor "a population of 12" in "a population of
125,000", nor "40 °C" in "−40 °C" - a sign is part of its number. An ellipsis can leave
out words within a sentence, or whole sentences, but not the end of one sentence with
the start of the next - "Smith was … found guilty" is not word for word in "Smith was
not guilty. Jones was found guilty", though each part of it is there. Nor can it leave
out a word that says no - not, never, nobody, without, didn't and the like: "The treaty
was … ratified" is not word for word in "The treaty was never ratified", since what is
left out may not change what is said. And at least two
words, as written ("wasn't" and "1914–18" are one each), must stand between one ellipsis
and the next, or either end of the quotation, since a word on its own is found almost
anywhere. A full stop after a title ("Mr.", "St.") ends no sentence; after anything
else, an initial and "U.S." among them, it ends one where a capital follows, as
Unicode's rules for sentences have it - which can only mark a true quotation ⚠. Chinese, Japanese and Thai leave no spaces between words, so there every
two characters count as a word, in Thai every three, and in a passage in one of them a
stretch can begin and end only at a space or a punctuation mark: nothing else shows
where a word begins.

What is in quotation marks but not quoted from the passages is left alone, and not
counted among the quotations checked: a word or two, a passage's title or section
heading, and with no citation after it, your question quoted back and, with Strict off,
what is under the heading *Not from the encyclopedia*, up to the next heading as high as
it. A citation says a quotation is the passage's, so either of those with one is checked
like any other. With Strict on nothing is set apart: a quotation under such a heading is
checked like the rest. A quotation not found word for word is
marked ⚠ where it stands, and listed under the answer; an answer with nothing quoted to
check says so there ("none"), rather than looking like one whose every quotation was
found. Click the ⚠ (or **show it** in the list) and the article opens in Search Encyclopedia with the
passage's own words highlighted - where it was found under another number, or where the
passage comes closest to it, so you can see straight away what the source really says.
A ⚠ that is not a link is a quotation nothing in the passages comes near, or one of
over 200 words, which is not looked for there. Each
citation is a link: it opens the article in Search Encyclopedia at what was quoted from
it, highlighted in the passage's own words where the check found them - not the same
words elsewhere on the page, nor another sentence made of them - or, with nothing quoted
from it, at the passage's heading. Under the answer are its sources - those cited first, the
rest folded away, each with its article's contributors - and the pictures and films of
the sections it cited, each with its credit. A copied question
waits in the message box, selected.

Setting it up, once:

1. Copy the DVD's `data` folder to your computer - the one holding `ARTICLE_DATA.zip`,
   `INSTALL_DATA.zip`, `IMAGE_DATA` and `MEDIA1_DATA` to `MEDIA4_DATA`.
2. Tick **Settings > Reference > Search Encyclopedia and Ask Encyclopedia**, point
   **Encyclopedia DVD folder** at the copy and press **Import**. Or from a terminal:
   `./run-assistant --import-encyclopedia /path/to/data`, then tick the box.
3. Give them shortcuts in **Settings > Shortcuts** if you want them.
4. For the animations, run `./tools/install-ruffle.sh` (the AppImage carries it already).

The import reads all three encyclopedias - the main one (103,092 articles), the Student (18,934) and the Elementary (3,874) - into a searchable database
of the app's own, `~/.local/share/da-assistant/encyclopedia.sqlite`: 45 seconds and
about 960 MB. Pictures and films are not copied; keep the DVD folder where it is.
**Stop**, beside Import, ends an import under way, removes what it had built, and keeps
the import before it. The DVD folder may be on a network share: articles, pictures and
animations are read from it off the main loop, and one it has not given in 10 seconds is
shown as missing.

What it takes:

- **Nothing on the DVD is encrypted.** Its articles are gzip-compressed HTML in tables of
  AxionDB, an open-source Java database whose format is public; pictures are stored
  back to back in one file. The app reads both with its own code and never runs, or
  decompiles, the DVD's own software. `Endec.jar` on the DVD is not used.
- **Films** (FLV) and sounds (MP3) play in WebKit through GStreamer. The FLV films use
  the Sorenson codec, which needs `gstreamer1.0-libav`.
- **Animations** (160 SWF files) are played by [Ruffle](https://ruffle.rs), a Flash
  Player emulator, version-pinned and hash-checked by `packaging/ruffle.lock`. It plays
  the older ActionScript 1 and 2 animations (117 of them) well and the newer
  ActionScript 3 ones (43) only partly. An animation that loads another by name gets
  it from the DVD's media folders, as it did on the DVD; nothing else is reached.
- Searching and reading never leave this machine. A question sends the tagged
  articles, or Ask Encyclopedia's passages, to the answering model - privately in Privacy
  Mode. Ask Encyclopedia never searches the web.

None of the encyclopedia's content is part of this app, and nothing it writes holds any:
the database is built on your machine from your copy.

## Notesnook: saving chats, and asking your notes

For users of [DA Notesnook Unofficial](https://github.com/DigitalArchon/notesnook-versioningsync),
an unofficial fork of the Notesnook desktop app, version 3.4.15-2 or later, on the same
computer. The official Notesnook app has no way for other programs to reach its notes, so
it doesn't work with that one. Everything here is off until you turn it on in **Settings >
Notesnook**: until then there is no button, no menu item, and nothing is asked of
Notesnook.

Setting it up, once:

1. In Notesnook, open **Settings > DA Config** and turn on **Local access for AI tools**.
2. Press **Add an AI tool…** there and choose **DA Assistant**. Choose the notebook your
   chats are saved to (a new one, *DA Assistant*, unless you pick another) and whether the
   app may read all your notes or only those in that notebook. Press **Add**, and copy the
   key it shows: it is shown only once.
3. In DA Assistant, open **Settings > Notesnook**, tick the box at the top, paste the key
   and press **Test connection**. It says how many notes the app can read and where it
   can save.

To let it read some more of your notes, or keep some from it, right-click a note, notebook
or tag in Notesnook and choose **AI access**. *Can read* is enough for Ask Your Notes. A
notebook set to *Can read and change* is one the app may save to as well. Notes in the
vault are never given.

If the app may save to several notebooks and there is no telling which one you want, it
asks the first time you save, and uses that one from then on. **Save to notebook** in
**Settings > Notesnook** changes it.

If Notesnook isn't running when you save or ask, the app starts it and waits for it, for
two minutes at most: with Notesnook's app lock on, you have to unlock it first. **Stop**
ends the wait.

**Save to Notesnook**, the pencil button at the top of every chat, saves the whole
conversation as one note: your messages, the answers with the models that wrote them, the
screen region it is about and the pictures you attached. The note is tagged
`da-assistant`, and named after the window and your first question. **Open note** then
shows it in Notesnook.

- **Saved again, the same note is updated**, for as long as the chat window is open. A
  note you have changed in Notesnook since is left as it is, and the chat is saved as a
  new one. Renaming the note doesn't count as changing it.
- **Pictures need you to be signed in to Notesnook**: it keeps them only then. Signed out,
  the conversation is saved without them, and the app says so. A picture over 10 MB is
  made smaller first. Notesnook makes pictures smaller itself, unless its own settings say
  not to.
- **Notesnook syncs the note** like any other, end-to-end encrypted, if you are signed in.
  That goes for a Privacy Mode conversation too: it leaves this app only when you save it.

**Ask Your Notes** answers a question from your notes. It works as
[Ask Encyclopedia](#search-encyclopedia-and-ask-encyclopedia) does: the model plans the
searches, Notesnook finds the notes, the model says whether they are enough and may search
once more, and the answer cites the passages it rests on. Its quotations are checked
against your notes word for word, and one that isn't found is marked ⚠. A citation opens
the note in Notesnook. **Strict**, on by default, tells the model to answer from your notes
and nothing else.

- **What is sent**: your question, and the parts of your notes that fit it best, 24,000
  characters at most, with their titles and notebooks. The rest of your notes stay in
  Notesnook. The web is never searched.
- **To whom**: Privacy Mode's attested models only, even while Privacy Mode is off. If you
  tick **Allow models outside Privacy Mode**, it uses the same model as everything else,
  and that model's provider can read those parts of your notes.
- A chat you saved earlier can be found too. The model is told that it is a conversation
  with an AI and not something you wrote. Notes tagged `local-only` are never used.

## Global shortcuts

Set them in **Settings > Shortcuts**: click an action's button and press the combination,
Escape to cancel, Backspace (or the clear button) for none. **Use suggested keys** fills
in `Ctrl+Shift+1` to `0`; **Clear all** empties the list. A combination needs Ctrl, Alt
or Super, or must be a function key, so that a shortcut never takes a plain key from
every program; `Ctrl+Alt+F1` to `F12` are refused, since they switch to a text console
and never reach any program. Giving a key to a second action takes it from the first,
and that goes for a key that is bound right now: pressed while a button waits, it goes to
the button, and its action does not run. Nothing is bound until you press Save, and a new
install has none. [Your own actions](#your-own-actions) are listed here too, once saved.

A Wayland program cannot listen for keys on its own, so how they are bound depends on
the session. The page says which applies; **Settings > Advanced > Shortcuts by** can
force one if the automatic choice is wrong.

| Session | How | What you see |
|---|---|---|
| X11 - Cinnamon, MATE, XFCE, KDE or GNOME on Xorg | The app grabs the keys itself while it runs | A key another program holds is marked "taken by another program" |
| Wayland with a GlobalShortcuts portal - KDE Plasma 6, GNOME 48 and later | The desktop binds them. The keys you choose are suggestions; it may ask you to confirm them, and keeps them until you change them in its own shortcut settings | The key the desktop actually bound, beside each action and in the tray menu. **Change in system settings…** opens its dialog where the portal supports that |
| Wayland on GNOME before 48 or Cinnamon | Written into the desktop's custom keyboard shortcuts as `DA Assistant: …`, each running `run-assistant --action=NAME` | They appear in the desktop's own keyboard settings too. A key the desktop or one of your own shortcuts already has is marked with what has it |
| Hyprland, Sway | Written into `~/.config/hypr/hyprland.lua` - Hyprland's configuration from 0.55, where they are `hl.bind` calls - or, with no `hyprland.lua`, `~/.config/hypr/hyprland.conf`; or `~/.config/sway/config`; between `DA Assistant hotkeys` marker lines, and the compositor reloaded. (Hyprland does not read `hyprland.conf` at all once there is a `hyprland.lua`.) A backup of the file is kept beside it as `.da-assistant.bak`; a config that does not exist is not created. A config that is a link (GNU Stow, chezmoi, home-manager) is written through the link and stays one; one that cannot be written, such as home-manager's in the Nix store, is left as it is, and Settings says so. If the marker lines no longer pair up, nothing is written until they do; Settings names the line the block begins on | A key your config already binds is marked with the line that binds it, and left unbound. Hyprland is asked which keys it has in force, so a bind made through a helper of the config's own - Omarchy's `o.bind` - counts too, named by its description |
| Anything else | Nothing is written | The commands to bind by hand, with a Copy button |

Hyprland has a portal too, but it binds nothing until you write `global` binds into its
config by hand, so the app writes ordinary binds there instead.

In `hyprland.conf` and Sway's config each bind names its action in a comment, on one
line whatever the name holds (Sway's on a comment line of its own above the bind, since
Sway would run anything after the command as part of it), and the path it runs is
quoted so that neither reads a variable such as `$mod` or a Sway command separator in
it. A path with a backslash, a line break or another control character in it cannot be
written into either file: Settings says so and nothing is written, so move the AppImage
or the checkout. `hyprland.lua` takes any path.

On KDE and GNOME's portal the app has to tell the portal who it is, and the portal
accepts that only from an app with a `.desktop` entry. So the app keeps a hidden one,
`~/.local/share/applications/org.digitalarchon.DAAssistant.desktop`, which is also the
name its shortcuts appear under in the desktop's shortcut settings. KDE names a key with
Shift by the symbol it makes: Ctrl+Shift+9 shows as `Ctrl+(` on a US layout, in KDE's
dialog, beside each action in Settings, and in the tray menu. It is the same key. GNOME
names it as written, `Shift+Ctrl+9`. Up to 3.4.0 GNOME was sent the symbol too, and kept
`Ctrl+(` as a key that no press matches; GNOME does not ask again for a shortcut it
already holds, so such a key stays until it is changed in GNOME's Settings > Apps > DA
Assistant. The app says so when it finds one, and Settings > Shortcuts marks it.

The portal answers once you have answered the desktop's dialog, if it shows one, so
what became of the keys you saved is said then: a key you declined there, one the
desktop did not assign, or - on GNOME, which keeps the key it was first given for an
action - a new key that did not take, with where to change it.

A key that is bound there already - one of the desktop's own shortcuts, a custom
shortcut of yours, or a bind in your Hyprland or Sway config or a file it sources or
includes - is not written, since it would run both, and on Sway would quietly
replace yours. Settings > Shortcuts marks it with what has it, the tray menu shows no
key beside its action, and saving says so; free the key or choose another, and it is
written at the next save or start.

Only the app's own entries are ever touched - those named `da-assistant-…` (on Cinnamon
`custom-` and a number, the only names its own keyboard settings can read beside
theirs), or the block between the markers - and the rest of your shortcuts stay as they
are. A binding names the `.AppImage` file itself when you run the AppImage, so move the
file and the next start rewrites them; so it does when you start using a
`hyprland.lua`, which gets the block while the one in `hyprland.conf` is taken out.
Rename one of your own actions and they are rewritten under its new name when you
save. When something else takes over - you switch shortcuts
off, or log into an X11 session after a Wayland one - what was written into the desktop
is taken back out.

A key the desktop binds runs `run-assistant --action=NAME`. With the app not running,
that starts it, and does the action once it is up.

Upgrading from 3.0: the keys you had working stay, and anything `install-hotkeys.sh`
wrote is taken over or, on KDE, removed in favour of the portal. The script itself is
gone, and so is `--install-hotkeys`. Up to 3.4.0 a Hyprland or Sway config that was a
link was replaced by a file of its own, and the file it pointed to was left as it was:
put the link back, and the next start writes the block through it. Up to 3.4.0 a change
reached Cinnamon only at the next login - a key changed or cleared, or the AppImage
moved - and while the app's shortcuts were listed there, Cinnamon's own Add custom
shortcut added nothing. Now each change reaches it at once. The shortcuts written before
are taken over in two starts: at the first, Cinnamon lets go of them and binds the new
ones; at the next, their emptied entries leave its list.

Run `--probe` any time to see which mechanism is in use.

## Your own actions

**Settings > Actions** holds up to six actions of your own: a name, a prompt, and what it
works on - the clipboard text, the text you have highlighted, or a screen region. Each
is in the tray menu under its name, and can have a shortcut in Settings > Shortcuts once
it is saved; take one out and its key goes with it.

In the prompt, `{text}` stands for the text; without it, the text goes after the prompt.
The text is reviewed before it is sent, as Query clipboard text's is. A screen region is
reviewed with the prompt as its question, to send as it is or change first, and is
answered as Query image selection is; a picture on the clipboard is treated as a region.
Answers come from your answering model, privately in Privacy Mode, and take follow-ups
like any other. **Add the examples** puts in three to start from: Summarise, Proofread,
and Explain this screen.

## Starting automatically

```bash
tools/install-autostart.sh            # --remove takes it out again
```

It writes `~/.config/autostart/da-assistant.desktop` from `tools/da-assistant.desktop`,
naming this checkout's `run-assistant` and icon, quoted and escaped as a desktop entry is
read back: a checkout under `R&D` or `My Apps` starts as well as any other. One whose
path has a `%` in it cannot be started this way, since the session would read that as a
field code, and the script says so and writes nothing. Run it again after moving the
checkout. The icon path is spelled out because nothing has installed the icon into a
system theme; the app finds its own copy at runtime, but a desktop entry cannot.

With the AppImage, make the same file from `tools/da-assistant.desktop` yourself, and
drop the `Icon` line, since it carries its own. Set `Exec` to the `.AppImage` where it
stays - where an AppImage manager such as Gear Lever keeps it, say - not to a download
with its version in its name: the next version's file is named differently, and the
entry would go on starting the old one, or nothing. Put the path in double quotes if it
has a space or a character such as `&` in it, with a `"`, `` ` `` or `$` inside the quotes
written with `\\` before it, a `\` as `\\\\`, and a `%` as `%%`.

A session reads `~/.config/autostart` on GNOME, KDE Plasma, Cinnamon, Xfce, MATE, LXQt
and Budgie, and on Hyprland or Sway started through uwsm, as Omarchy starts Hyprland.
Started without it, they read nothing there: start DA Assistant from their own config
instead (`exec-once` in Hyprland's, `exec` in Sway's).

## What it uses from the system

The AppImage carries its own Python and Python packages, and uses the system's GTK 3 and
WebKitGTK (see [packaging/README.md](packaging/README.md) for exactly what is in it). Run
from source, every package the [README](README.md#from-source) lists is optional except
`python3-gi`, `python3-pil` and `python3-requests`:

- Without WebKitGTK the chat window falls back to plain text, and Search Encyclopedia
  to each article's text.
- Without an indicator library the tray falls back to `XApp.StatusIcon` or
  `Gtk.StatusIcon`.
- Without `python3-xlib` the app cannot listen for shortcuts on X11; it writes them into
  the desktop's keybindings instead where it can (Settings > Advanced > Shortcuts by).
- Without `python3-keyring`, or a keyring for it to use (GNOME Keyring, KWallet), the API
  key is not remembered between runs.
- End-to-end encrypted Privacy Mode needs one more thing that no distribution packages;
  see [Privacy Mode](#privacy-mode).
- Without `python3-cryptography`, Privacy Mode's `TEE/` models cannot be attested, and
  nothing is sent to them.
- A SOCKS [proxy](#requests) needs PySocks and socksio: `python3-socks python3-socksio`
  (Debian, Ubuntu), `python3-pysocks python3-socksio` (Fedora), `python-pysocks
  python-socksio` (Arch). The AppImage carries both.

### Screenshots

Nothing extra is needed if `xdg-desktop-portal` is running with a backend for your
desktop — that is the preferred path. Otherwise install your desktop's native tool:

| Desktop | Package |
|---|---|
| KDE Plasma | `spectacle` |
| GNOME | `gnome-screenshot` |
| Hyprland / Sway | `grim` and `slurp` |
| Cinnamon | built in (`org.Cinnamon` D-Bus), the whole screen only: the region is chosen in a window of ours |

KDE Plasma is the exception to "nothing extra": its portal's *Request screenshot* dialog
offers full screen, current screen and active window, and no rectangular region at all,
so `spectacle` is what selects a region there. Without it, KDE falls back to grabbing the
whole screen and cropping it in a window of ours. Sway is the other: its portal,
`xdg-desktop-portal-wlr` - which other wlroots compositors use too - opens no picker at
all and hands back a whole screen, so `grim` and `slurp` select the region there, and
without them the whole screen is cropped in a window of ours. Hyprland's own portal
selects a region with `slurp`.

On X11 nothing extra is required at all.

A picker the desktop runs - the portal's, Spectacle's, `slurp` - is the desktop's own, and
the app cannot bring it forward or close it. If one never comes up, press the shortcut
again a couple of seconds on: the capture under way is let go of (the portal's request
closed, the tool ended) and a new one begins.

### Clipboard

**Look up word**, **Search Encyclopedia** and **Ask Encyclopedia** only fill their
boxes automatically from a single line of text containing at least one letter and
no word longer than 45 characters. They skip text that looks like a path, web
address, email address or assignment such as `abc=123`. You can still type or paste
directly into any of the boxes.

Clipboard fallbacks, used when GTK's own clipboard read comes back empty:
`wl-clipboard` on Wayland, `xclip` or `xsel` on X11, and Plasma's Klipper over D-Bus on
KDE. On Wayland these are not optional extras: a client is only offered the clipboard
while it holds keyboard focus, which a tray app never does, so GTK knows only what was
on the clipboard the last time one of the app's windows had focus - an answer you
copied from it an hour ago, say. On Wayland the app reads the clipboard through
`wl-paste` or Klipper first, and through GTK only while one of its own windows has
focus; at any other time, with neither, it says it cannot read the clipboard rather
than hand on what may be old. KDE is covered by Klipper without installing anything;
elsewhere on Wayland, install `wl-clipboard`. The highlighted text, for your own
actions that work on it, is read the same way: GTK on X11, else `wl-paste --primary`, `xclip` or
`xsel`; Klipper does not offer it, so on KDE Wayland that one needs `wl-clipboard` too.

A read takes in at most 8 MB of text, twice what the longest context of any model holds,
or a 64 MB picture; the app says so of a clipboard holding more, and reads none of it.

### Requests

Every service the app contacts, and what each is sent, is listed in [Security and
privacy](docs/security-and-privacy.md#the-services-it-contacts).

Requests to NanoGPT are gzipped above 16 KB — every turn resends the conversation and any
capture, and the body has to finish uploading before the model is dispatched. No other
provider is sent a gzipped body: Ollama answers one with HTTP 400.

**Prompt caching** (Settings > Advanced, off by default) asks a Claude model to keep the
conversation so far, for five minutes or an hour, so that the next request in the same
conversation - a follow-up, the capture again and all - is read from the cache. The
cache is written through the latest question, which is where the next turn's request
differs from this one's: before any search results, which change. Writing costs more
than the input it keeps (1.25 times for five minutes, twice for an hour) and reading far
less (a tenth; Sonnet 5.5 a twentieth), so it pays in long conversations about a picture
and costs extra in short ones - measured in Sept 2026, before the breakpoint could be
placed, it was a 24% surcharge. On NanoGPT explicit caching is billed pay-as-you-go,
outside a subscription; OpenRouter is given the same place as a `cache_control` marker.
Other models cache by themselves, or not at all.

**Requests go over https, or not at all.** A provider's address that is plain `http://` is
accepted only for this machine and its local network - `localhost`, `127.x`, `10.x`,
`172.16`-`31.x`, `192.168.x`, link-local addresses and `.local` names - which is how a
model server of your own is reached. For any other address, Settings will not save it,
and a `config.json` edited by hand to hold one sends nothing: the chat says why instead.
The address is never rewritten to https for you, and certificates are always checked.
(Up to 3.2.0 such a URL was only warned about, and then used.) Plain http to another
machine on your network is not encrypted: before a key, or a password written into an
address, first goes that way, Settings asks *Send the key unencrypted?*, **No** the
default - at **Save**, where No goes back to the settings, and before **Test
connection**, **Browse…** or **Check attestation**, where No sends nothing. Yes is kept
for that address. One that was going there before this was asked is not taken as
agreed: it is not sent until you confirm it once, under **Keys held back** in Settings >
Providers with **Confirm…** (Save does not keep asking), and whatever would have used it
says so. Nothing is asked about one to this machine itself. An onion service
(`.onion`) may be plain http, since it is encrypted end to end. An address with a
backslash, a space or a control character in it is refused outright: Python's parser and
the one requests uses do not agree on where its host ends. So is a plain `http://` name
with a `%` escape in it, other than an IPv6 address's zone: requests decodes it, and up
to 3.4.0 `http://127.0.0.1%2eexample.com` passed as this machine and went, unencrypted,
to `127.0.0.1.example.com`.

**No request that carries a key or anything of yours follows a redirect**: the models -
your messages, a capture, Ask Encyclopedia's questions, the query written for a search -
their model lists, the web search, the `TEE/` models' checks and Private Mode's relay. A
redirect would send the request on to wherever it points, so it stops there instead, and
the error says where the address pointed (without any password written into it): if
the address has moved, put the new one in **Settings > Providers**. Nothing is sent to
the address it pointed to. (Up to 4.3.1 such a redirect was followed wherever the rule
below allowed, and a 307 or 308 sent the conversation on to the new address - without
the key, which was taken off when the host changed, but with everything else.)

The public fetches that carry neither a key nor anything of yours - Intel's and NVIDIA's
services, Tinfoil's releases and certificates and Sigstore's trust root for a `private/`
model's attestation, RedPill's session records - follow a redirect, but only to an
address that could have been used in the first place, never from https to plain http,
and never from a server on the internet into this machine or its network - the router's
admin page, a printer, a model server of your own - over https or not (up to 4.2.0 one
over https was); a server on your network may still send a request on to another there.
A refused redirect sends nothing further, and says where it pointed. Tinfoil's client is held to the same
rule: by itself it followed a redirect anywhere, plain http included (up to 4.1.0 it did);
now it follows one only to https, never from a server on the internet into this machine or
its network, and never to an address the assistant would refuse, by the module every DA app
that uses Tinfoil's client shares (sdk_guard.py), which also asks for gzip or deflate only
and reads what comes back to 32 MB at most (an error's or a redirect's text to 64 KB). So is Sigstore's trust root, which it checks the router's
release against: TUF's client, which fetches it, followed a redirect anywhere too (up to
4.3.1 it did), and now follows five at most, each held to that rule. Should a newer Tinfoil client change what that rests on,
a `private/` model is not attested, and the error says why, rather than the trust root
being fetched unguarded.

**A proxy** (Settings > Advanced > Proxy) takes every request the app makes - the
models, the web search, the model lists, the attestation services, RedPill's session
records (only with **Name the provider behind each TEE reply** on), Tinfoil's client -
except to this machine and its own network, which are reached directly:
`http://host:port` for a web proxy, through which https is tunnelled end to end, or
`socks5h://host:port` for a SOCKS proxy, which then looks the names up itself, as an
onion address needs. Left empty, the environment's own proxy settings (`HTTPS_PROXY` and
the rest) stand. The programs the app starts - a browser for a link, the screenshot
tools - get the environment they had, without the app's proxy. A server on this machine
or its network is reached directly whatever the environment's proxy says, IPv6 addresses
and names with a trailing dot included, which `NO_PROXY` cannot name - and nothing else
is: while a proxy is set here, the `NO_PROXY` the app was started with is not used, so a
desktop's or a company's `*` or `.example.com` cannot send requests around it, from this
machine's own address. (Up to 4.1.0 it was kept beside the app's own.) A server on your
network that you reach by a name of its own rather than its address or a `.local` name
goes through the proxy too, then; give its address instead. A proxy set here
that cannot be used - a SOCKS proxy whose packages are missing, in a config copied from
another machine, say - is not gone around: nothing but those local requests is sent
until it can be used or is taken out, and the app says so when it starts. A proxy
elsewhere that takes a password must be `https://`: over `http://` or SOCKS the password
would cross the network as typed. An onion address is judged by the proxy its requests
would take - `HTTP_PROXY` before `ALL_PROXY`, for plain http - or by the one typed beside
it in Settings, so the two can be saved together. While a proxy typed in Settings is not
yet saved, **Test connection**, **Check attestation** and **Browse…** wait for it: until
then everything goes the way the saved settings say.

Through a proxy, [Privacy Mode](#privacy-mode) can attest only if the services it checks
against answer the proxy's address. Sigstore's, which a `private/` model's attestation
reads its trust root from, and NVIDIA's sit behind Google's front end, which refuses
addresses it distrusts: in Nov 2026 it refused nine Tor exits in ten. A `private/` model
is then not attested, and nothing is sent to it; a `TEE/` model's banner turns amber for
the GPU evidence that could not be checked, and Strict refuses it. Should
`api.redpill.ai` refuse the proxy's address, the provider behind a `TEE/` reply goes
unnamed, and the badge's tooltip says why.

## Where things are kept

| What | Where |
|---|---|
| Settings | `~/.config/da-assistant/config.json`, readable only by you (`0600`) |
| API keys, and passwords written into an address | your desktop's keyring - GNOME Keyring, or KWallet on Plasma - under `da-assistant`, one entry per provider, one per address with a password in it, and Notesnook's |
| Model lists, dictionary index, error log | `~/.cache/da-assistant` (or `$XDG_CACHE_HOME/da-assistant`) |
| The encyclopedia's database, what WebKit keeps for the chat view and the articles (its HSTS list, the salts of its storage), the Private Mode client and Ruffle when run from source | `~/.local/share/da-assistant` (or `$XDG_DATA_HOME/da-assistant`) |
| A hidden launcher entry, for the GlobalShortcuts portal (KDE, GNOME 48+) only | `~/.local/share/applications/org.digitalarchon.DAAssistant.desktop` |

The three `da-assistant` folders are readable only by you, made so if an older version
or WebKit left them open.

An API key is never written to `config.json`. The keyring encrypts it and unlocks it
with your login. A key that an older version left in `config.json` is moved into the
keyring the next time the app starts, and stays in the file until the keyring has taken
it - saving Settings does not lose it. Where there is no keyring, a key typed into
Settings is used until the app quits, and Settings shows why it cannot be kept. A keyring
that is locked waits for its password, for good where nobody is there to give it: each
call to it is given 2 seconds, after which the app goes on without the keys kept there,
and says so; once the keyring answers - its password given - the keys are read from it
and used, and one typed in the meantime is given to it. The same
goes for a user name and password written into an address - the proxy's
(`https://user:password@proxy:3128`), Ollama's, or your own endpoint's: `config.json` has
the address without them, and the keyring the address as you typed it, put back
together when the app starts - but only while the file still has that same address, so
that a password never goes anywhere but where it was typed for. (Up to 4.1.0 the whole
address went into `config.json`.) A provider's model list, cached in
`~/.cache/da-assistant`, is kept with its address without them too; up to 4.3.1 it kept
the address as typed, and a list cached then is rewritten without it when it is next
read. A key with
a space, a line break or a character no API key has in it - picked up where it was
copied from - is refused when Settings is saved, and by every request, in words that do
not repeat it. `--probe` shows a provider's address without any user name or password
written into it, and so does every message that names an address or the proxy - why it
cannot be used, in Settings, the chat or the startup notice included.

A conversation, its captures and attachments are kept nowhere but in the app's memory,
and a crash writes none of it to disk: the app turns core dumps off as it starts, for
the system's crash collector too - its memory left out of any dump, and a core size at
which the kernel writes none - and closes its memory to other programs but for the
moment it asks the desktop's portal for a screenshot or its shortcuts, which answers no
process that has. Its file dialogs are GTK's own for the same reason. See
[What is kept on this computer](docs/security-and-privacy.md#what-is-kept-on-this-computer).
Nor does a file you attach or save, or a folder you choose, leave a trace in your recent
files list (`~/.local/share/recently-used.xbel`): GTK's file chooser adds each one to it,
and the app puts the list back as it was, byte for byte. A capture's file, read into
memory and deleted at once, is taken out of that list too, and out of Spectacle's record
of where it last saved, on KDE. See
[Other protections](docs/security-and-privacy.md#other-protections).

A value edited into `config.json` by hand is read as its setting's kind where that is
plain (`"3600"` for a number, `"true"` for a tick); one that cannot be is left out, its
default used instead, and the startup notice says so. So is a number its setting cannot
take: `capture_max_long_edge` or `capture_target_long_edge` under 64 pixels,
`max_tokens` or `request_timeout` under 1, `chat_zoom` outside 0.5 to 3. Privacy Mode and
Strict are the exceptions: a value for them that is neither true nor false reads as on,
and so does either one in a file too damaged to read at all, if the file plainly turns it
on - left off, the next capture would have gone to the ordinary models. A file that
cannot be read is set aside as `config.json.corrupt` when settings are next saved, and
what the app is running with is written in its place. (Up to 3.4.0 that was the
defaults, which the running app then took up too.)

## Troubleshooting

Run `./run-assistant --probe`, or open **Diagnostics** from the tray menu, which shows the
same information and has a Copy button.

**Screenshots produce nothing.** `--probe` prints the capture fallback chain. If it says
`NONE`, install a tool from the table under [Screenshots](#screenshots). The chain has six rungs and the last one only
needs a fullscreen grab, so a total failure usually means no portal *and* no native tool.

**A long identifier comes back wrong.** Captures are downscaled above
`capture_max_long_edge` (3,000 px). Measured on a 3200x1100 console capture, three runs
per size, the old 2,000 px cap lost a tracking number every time and 2,600 px and above
lost nothing — so raise the cap in `config.json` if you routinely capture wider regions
of dense text. Downscaling a crisp screenshot also *costs* bytes, since resampling noise
compresses worse than the original.

**The model misreads text in screenshots.** Turn on *Save every image sent* in Settings and
look at the PNGs in `~/.cache/da-assistant/captures` — that is exactly what was
transmitted: kept at Send, blacked out where you blacked it out, and never a capture you
cancelled. Check the capture is not dimmed or clipped, and that the region is tight
around the text. Small captures are upscaled automatically (up to 3x); the confirm dialog
shows the dimensions actually sent.

**Shortcuts do nothing.** Confirm the app is running (`--probe` reports it and how
shortcuts are bound), then open **Settings > Shortcuts**: a key another program holds,
one your desktop or compositor config binds already, or one the desktop did not assign,
is marked there. On KDE and GNOME's portal, the key
the desktop actually bound is shown beside each action, and is the one to press.

**It does not follow the desktop's theme.** `--probe` prints the GTK theme name, where
the theme was looked for, and whether it was found. GTK is the system's, the AppImage's
included, so a theme the desktop names and the system does not ship leaves GTK drawing
its built-in Adwaita: on KDE that means installing `breeze-gtk`. On Wayland the
name itself comes from `~/.config/gtk-3.0/settings.ini` rather than an XSettings daemon,
which on KDE is written by `kde-gtk-config` - so the same machine can be themed on X11
and not on Wayland. `GTK_THEME=Adwaita:dark` overrides the lot.

**Nothing appears in the system tray.** GNOME needs the AppIndicator extension: stock
GNOME has no tray at all (Fedora: install `gnome-shell-extension-appindicator`, then turn
it on in the Extensions app), and Ubuntu 26.04 ships its own switched off. On Wayland the
app says so itself, a few seconds after it starts, and `--probe` reports it as `Tray host`
along with the tray backend selected. Until there is a tray, the shortcuts work, and
`--action=settings` opens Settings.

**The clipboard always reads as empty on Wayland.** See [Clipboard](#clipboard):
nothing can be read without focus. On KDE this goes through Klipper, so check Klipper is
enabled in Plasma's clipboard settings; elsewhere install `wl-clipboard`.

**Something on a network share does not answer.** The dictionaries folder, the
encyclopedia's DVD folder, a file attached or the folder a chat is saved to may be on a
share whose server has gone, which does not say so: whatever looks there waits. The app
never waits for that where it would freeze its windows. A share that has not answered in
10 seconds is taken to be gone - a lookup, a listing, an article's pictures, an
attachment or a save says so - and a file chooser that would start in a folder there
starts in your home folder instead. A Stop or a Cancel gives the window back at once, and
**Quit** always ends the app, within 5 seconds at most, whatever is still waiting.

**A window closes and no answer arrives.** Something failed where there was no terminal
to print it to. Unhandled errors are shown as a notification and appended to
`~/.cache/da-assistant/errors.log`, whose path `--probe` prints.

**The chat window says it is using plain text.** The host's webkit2gtk could not be
loaded into this process, so the transcript is built from widgets instead: the same
bubbles and role labels, with headings, emphasis, code blocks, quotes and lists, drawn
with GTK text tags and coloured from the theme. What is missing there is tables, syntax
highlighting and the per-block copy buttons. `--probe` says which of the two
reasons it was — a missing typelib, or a library that loaded and then did not work —
and for the second names the library or symbol at fault: usually a half-installed or
partly updated WebKitGTK, which reinstalling or updating fixes. `DA_ASSISTANT_NO_WEBKIT=1` forces plain text by hand, and if WebKit ever ends the
process outright the app switches to plain text by itself after the second time. That
verdict belongs to the version that recorded it, so an update always gets a fresh try
(or delete `~/.cache/da-assistant/webkit-crash`). Search Encyclopedia then shows each
article's text, without its pictures and films, and animations do not play.

## For developers

How the AppImage is built, pinned and verified is in
[packaging/README.md](packaging/README.md).

### Layout

```
run-assistant              launcher
README.md, MANUAL.md       what it is and how to install it; everything else
LICENSE                    GPL-3.0
assistant/
  config.py                settings, stored 0600; API keys go to keychain.py
  paths.py                 where the cache is: every file the app writes there
  providers.py             NanoGPT, OpenRouter, Ollama, another endpoint: what differs
  netguard.py              https, or nothing: which API addresses may be used, redirects too
  linkwarning.py           the "⚠ not secure" after a plain-http link, and its words
  proxy.py                 Settings > Advanced > Proxy, for every request the app makes
  keychain.py              the desktop's keyring (Secret Service), for the API keys: asked
                           on a thread of its own, 2 s at most a call
  procs.py                 programs the app runs, ended at their time, not waited for after
  disk.py                  whether a folder is on a network share, and whether it answers
  notesnook.py             DA Notesnook Unofficial, over its local socket: save, find, open
  offloop.py               work that may wait, done off the main loop and given up on in time
  notices.py               desktop notifications, sent without waiting for the answer
  session.py               display server / desktop / portal probing
  imaging.py               upscale, flatten, black out, encode before sending
  attachments.py           pictures and text files attached to a message
  llm.py                   OpenAI-compatible client, streaming, vision, web search
  privacy.py               Privacy Mode: TEE attestation, reply records, the session
  sealed.py                end-to-end encrypted Private Mode, via Tinfoil's SDK
  sdk_guard.py             holds Tinfoil's and Sigstore's fetches to https (the DA apps' copy)
  tinfoil_v3.py            runs Tinfoil's V3 verifier in a process of its own (SealedLore's copy)
  no_telemetry.py          known telemetry switched off and refused (the DA apps' copy)
  ethsig.py                Keccak-256 and secp256k1 recovery, for TEE signatures
  tee_price.py             puts the price nano-gpt takes out of a TEE reply back, to compare it
  dcap.py                  Intel TDX quote verification: chain, revocation, TCB
  nras.py                  NVIDIA's GPU verdict, its signatures checked
  vendored.py              puts the Private Mode client ahead of system packages
  models.py                model catalogue: fetch, cache, search
  prompts.py               all prompt text
  hotkeys.py               shortcuts: which mechanism, X11 grabs, the portal, migration
  shortcuts.py             key combinations, and each desktop's spelling of them
  keybindings.py           shortcuts written into GNOME, Cinnamon, Hyprland and Sway
  ipc.py                   single-instance D-Bus service
  clipboard.py             clipboard reads with CLI fallbacks
  hostenv.py               hands spawned host binaries their original environment
  bundle.py                in the AppImage: what the system's GTK stack lacks, from fallbacks
  errors.py                unhandled failures -> notification + ~/.cache log
  collector.py             Python's cycle collector, on the main loop only (WebKit)
  theming.py               which GTK theme was asked for, and whether it was found
  webkitguard.py           drops the WebKit view if it has been ending the process
  websearch.py             web search we run ourselves, for the query and the sources
  reference/               the user's own reference works, read in place
    dsl.py, stardict.py    the two dictionary formats; dictzip.py for their .dz files
    dictionaries.py        finding, indexing and looking up across a folder of them
    axion.py               the DVD's AxionDB tables, zipped or unpacked
    encyclopedia.py        the DVD's import, search and articles for the model
    encyclopedia_html.py   an article as a page for the viewer
    notes.py               the user's notes as passages for the model
    ruffle.py              where Ruffle, for the DVD's Flash animations, is installed
  icon.py                  the app icon, and the theme path that finds it by name
  data/icons/              generated by packaging/make-icon.py, committed
  capture/                 screenshot backends and the region selector
  ui/                      tray, chat window, dialogs, model browser, Markdown
    article_view.py        the encyclopedia's article pane and the Flash window
    webpolicy.py           what a WebKit view may follow: links out, asked about if not
                           secure, its own page kept
    lookups.py             right-click a selection to look it up
    encscheme.py           enc://, which serves the DVD's pictures and animations
    encyclopedia_windows.py  Search Encyclopedia, the reader, and Ask Encyclopedia
    sourced.py             what Ask Encyclopedia and Ask Your Notes share: plan, check, cite
    notes_windows.py       Ask Your Notes
    notesaving.py          Save to Notesnook, and Open note
    notesnook_page.py      Settings > Notesnook
    bubbles.py             the transcript as widgets, when WebKit is unavailable
    redact.py              the black-out editor, for captures and attached pictures
    shortcuts.py           Settings > Shortcuts, and its key-capture button
tools/install-private-mode.sh  installs the end-to-end encryption client and Tinfoil's V3
                           verifier from their locks
tools/install-ruffle.sh    installs Ruffle from packaging/ruffle.lock
tools/install-autostart.sh starts the app at login, from tools/da-assistant.desktop
packaging/                 the reproducible AppImage build (see packaging/README.md), the
                           icon source, and the hash-pinned locks for the Private Mode
                           client, Tinfoil's V3 verifier and Ruffle
tests/                     regression tests
```

### Tests

```bash
python3 -m unittest discover -s tests -v
```

The suite opens real GTK and WebKit windows. To keep them off your screen, run it on a
virtual display:

```bash
xvfb-run -a python3 -m unittest discover -s tests
```

It peaks at about 1 GB. To be sure a regression cannot take the machine with it, run
it under a memory cap:

```bash
systemd-run --user --scope -p MemoryMax=2500M -p MemorySwapMax=0 \
  xvfb-run -a python3 -m unittest discover -s tests
```

GTK's own Broadway backend runs the suite too, but WebKit lays pages out nonsensically
there - a negative device pixel ratio - so it is no use for looking at anything.

The suite leaves no core dumps, keeps out of your own cache and stays off the network:
`tests/support.py`, imported first by every test module, turns core dumps off with the
app's own guard before any test runs - the run's process is undumpable, and what it
starts, every test window's WebKit process among them, inherits a core size limit of 1,
so one that crashes leaves no core - points `XDG_CACHE_HOME` at a directory of the run's
own, and turns the model lists' requests into a refusal for any test that does not stand
in for them itself.

The dictionary tests build their dictionaries on the spot. Keep it that way: no real
dictionary or encyclopedia text belongs in this repository.

`tests/test_no_overlay_contamination.py` guards the defect that made OCR unreliable: the
selector must crop from a buffer captured *before* any UI is shown, and must have no way
to re-grab the screen.

`tests/test_chat_streaming.py` drives the real chat window against a stubbed client and
counts the elements in the live WebKit DOM. It guards the bug where a finished response
appeared twice, because the streaming placeholder was left in the document instead of
being replaced. It also holds both views to following an answer only until the reader
scrolls up from it.

`tests/test_image_query_model.py` guards who answers a question about an image: the
selected text model, given the image when it accepts images and the vision model's
reading when it does not, with OCR staying on `vision_model` - in Privacy Mode too.
Nothing in the UI would show the plumbing going wrong — some model still answers, just
worse — so it calls the real `Assistant` methods rather than a copy of them.

`tests/test_privacy.py` guards Privacy Mode against a fake nano-gpt that attests, signs
and streams like the real one: nothing is sent to an enclave that fails attestation or
to a model outside the conversation, a private request never searches, every reply is
checked against its signed record to the bytes its stream carried - RedPill's receipt
with it, which a model attested through the gateway alone needs - and a chat window
keeps its private models after Privacy Mode is switched off. It also holds every
attestation, banner and badge to saying what was attested and what is someone's word,
your message's mark to what its replies' checks show, and the provider behind a reply
to being looked up only when Settings asks, with no key, and believed only as the
signed receipt names it.
The sealed-transport tests run where the Private Mode client is installed.

`tests/test_websearch.py` guards the search being ours: the query comes from the user's
own message, the provider settings reach `/api/web`, and the citations are built from the
results actually fetched. It also pins gzip upload and the Claude cache request.

`tests/test_icon.py` guards the tray icon resolving by name. The tray backends take a
name rather than a file, so a PNG in the source tree is invisible unless its directory
is on the icon theme's search path — and, for an indicator, unless that path is
published to the panel, which draws the icon in a different process.

`tests/test_appimage_packaging.py` guards the AppImage's handover to the host: every
variable `AppRun` overrides has to be stashed for `hostenv.py` to give back, or the
screenshot and clipboard tools start failing on somebody else's distribution, and it runs
`AppRun` to see that it is. It also checks that a fallback is used only where the system
lacks it; that every input to the build stays pinned by hash and is fetched over https only;
that the commit is built as committed, whatever the builder's git settings; that nothing in
the image names the folder it was built in; and that the image carries the licence of
everything it bundles.

`tests/test_https.py` guards the API key never crossing the network unencrypted: which
addresses may be used, that Settings will not save any other, and that the chat, the
model list, web search and Privacy Mode each send nothing to one.

`tests/test_providers.py` guards what differs between providers: where a request goes and
with which key, that only NanoGPT is sent a gzipped body, how each model list is read,
that a private conversation goes nowhere but NanoGPT, that an older settings file is
moved over, and that a model Ollama does not stop is cut off where it starts over.

`tests/test_keychain.py` guards the API key staying out of `config.json`: saved to the
keyring, moved there from a file an older version wrote, and kept rather than lost when
the keyring refuses it - or does not answer, with a backend of the test's own that
answers only once let go. No test reads or writes the real keyring.

`tests/test_no_waiting.py` and `tests/test_quitting.py` guard the app never freezing:
nothing the main loop does waits without a short limit for a program, the session bus,
the clipboard's owner, a network share or a lock that background work holds; a share
that has not answered in 10 seconds is taken to be gone; a Stop gives the window back at
once; and Quit ends the app with a dialog open or workers still at work.
