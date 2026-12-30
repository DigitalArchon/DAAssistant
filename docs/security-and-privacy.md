# Security and privacy

How DA Assistant handles your security and privacy: what leaves your computer, where it
goes and when, what is kept on it, and what the app cannot protect you from. It describes
the app as of 4.11.1. The [manual](../MANUAL.md) says how to use each part; this document
explains what each part does with your data, and points to the manual for the details.

## In short

What leaves this computer:

- **What you send, to the model you chose.** The text you type, the clipboard text or
  screen region an operation works on, and the pictures and files you attach go to the
  provider of the model that answers - and only when you send them. With
  [Privacy Mode](../MANUAL.md#privacy-mode) on, they go only to nano-gpt's attested
  models.
- **To Tinfoil, and to Chutes for its `-TEE` models, only ciphertext**: sealed on this
  computer to an attested enclave's key (see
  [Three levels of privacy](#three-levels-of-privacy)).
- **A search query, when a request searches the web.** It goes to NanoGPT, which runs
  the search with a search provider.
- **The providers' model lists are fetched**, with the provider's key where it takes one.
- **In Privacy Mode, attestation requests**, to nano-gpt and to the services that vouch
  for the hardware: Intel and NVIDIA, and for nano-gpt's end-to-end encrypted models
  Tinfoil's and Sigstore's servers; for Tinfoil's own API, to Tinfoil's API alone. None
  of them is sent anything you wrote.
- **Only with Name the provider behind each TEE reply on**: the id of a reply's session,
  to RedPill (`api.redpill.ai`).

What does not:

- **An API key goes only to its own provider**, at the address it was saved for, and a
  password written into an address only to that address.
- **Nothing of yours is sent on the app's own initiative.** The app has no telemetry,
  crash reporting or update check of its own, has never sent any, and keeps the reporting
  built into the libraries it uses off (see [No telemetry](#no-telemetry)). In the
  background the app only refreshes the providers' model lists and, once a private window
  or send dialog is open, attests the model it would send to, before you send.
- **Looking a word up in your dictionaries, and searching or reading the encyclopedia
  DVD**, happen on this computer. A question you ask about them goes to the model like
  any other, with what it is about: the entries shown, the articles you tagged, or the
  passages Ask Encyclopedia found.
- **Your notes, unless you ask about them.** With **Settings > Notesnook** on (off by
  default), Ask Your Notes sends your question and the parts of your notes that fit it, to
  Privacy Mode's attested models only unless you allow others. See
  [Notesnook](#notesnook).
- **Conversations are not saved.** Each lives in memory until its window closes, unless
  you Copy it, Save it, or save it to Notesnook.
- **An answer cannot make the app fetch anything.** The chat view loads nothing from the
  internet and runs no script that came in an answer, and a link opens in your browser
  only when you click it.

## The services it contacts

Every one of these is reached over https. Only Ollama and an endpoint of your own may be
plain http, and only on this machine, on your local network or as a Tor onion service
(see [The network rules](#the-network-rules)).

| Service | When | What it is sent | What it is not sent |
|---|---|---|---|
| The provider of each model you choose: NanoGPT, OpenRouter, an Ollama server, or an OpenAI-compatible endpoint of your own | When you send, and for follow-ups | The conversation: your messages, the capture or attached pictures (or the vision model's reading of them, for a model that cannot see), the instructions for the task, the model's name, and that provider's key | Any other provider's key; anything you did not send |
| Anthropic (`api.anthropic.com`) | When you send to one of its models, and for its model list | The conversation, the model's name, and Anthropic's key (its `x-api-key` header) | Any other key |
| Chutes, ordinary models (`llm.chutes.ai`, or `claude.chutes.ai` speaking Anthropic's API) | When you send to one of its models that is not `-TEE` | The conversation, in the clear, and Chutes' key | Any other key |
| Chutes' model list (`llm.chutes.ai/v1/models`) | As other model lists | Nothing: it is public, fetched with no key | Anything of yours |
| Chutes' end-to-end encryption (`api.chutes.ai`) for its `-TEE` models (preliminary) | Before each message: its instances (`/e2e/instances`, with the key), their evidence for a random nonce of ours (`/chutes/…/evidence` without the key, or one instance's with it), its published measurements (no key), all but the message itself also ahead of it, in Privacy Mode ([when](#when-a-model-is-attested)); then the message (`/e2e/invoke`) | The message sealed to one attested instance's key; in the clear beside it, Chutes' key, the model's chute and instance, a single-use nonce. Chutes sees your account, the model, the timing, the sizes and the cost; the instance's operator, ciphertext | The text |
| Tinfoil's own API (`inference.tinfoil.sh` alone) (preliminary) | Its V3 attestation document, for a random nonce of ours (no key), before a message, or [ahead of one](#when-a-model-is-attested) in Privacy Mode, once the attestation is five minutes old or past the deadline the document names; the model list (no key); and each message | The message sealed end to end to the attested router - post-quantum, with ML-KEM-768 and X25519 - over a connection pinned to its attested TLS key, with Tinfoil's key. Tinfoil sees your account, the model, the timing, the sizes and the cost | The text: only the attested enclave can open it. Nothing is fetched from GitHub, AMD, Intel or Tinfoil's other services for it: the document carries what it is checked against |
| NanoGPT's web search (`/api/web`) | When a request has **Search the web** ticked | The search query, the search provider chosen, and NanoGPT's key. The query is written by your text model, which is sent the turn to write it from, or, with **Let the model write the search query** off, taken from your message | The rest of the conversation. NanoGPT passes the query to the search provider (Perplexity by default; Linkup, which keeps nothing, for an account that requires zero data retention) |
| The providers' model lists | At start-up when a list is over six hours old, after Settings are saved, from **Browse…**, and before a request to a provider with no list yet | The provider's key where it takes one (NanoGPT, OpenRouter, your endpoint's) | Anything of yours. nano-gpt's list of end-to-end encrypted models is public, and fetched with no key |
| nano-gpt's TEE checks (Privacy Mode, `TEE/` models) | Before a message to a model, or [ahead of one](#when-a-model-is-attested), when it has not been attested in the last 15 minutes; on **Check attestation**; after each reply | For an attestation, the model's name and a random nonce; for a reply's check, its id or receipt id, and the route its headers named. NanoGPT's key | Your messages: those go with the request itself |
| nano-gpt's Private Mode relay (Privacy Mode, `private/` models) | Before each message (a preflight that names the model), and with it | The message sealed end to end; nano-gpt sees your account, the model, the timing, the sizes and the cost | The text: only the attested enclave can open it |
| Intel (`api.trustedservices.intel.com`, `certificates.trustedservices.intel.com`) | When a TEE/ enclave is attested, and by Tinfoil's client for an Intel TDX one behind nano-gpt's relay | Which platform the quote comes from, to fetch Intel's signed TCB information, revocation lists and quoting enclave identity | No key, nothing you wrote |
| NVIDIA (`nras.attestation.nvidia.com`) | When a TEE/ enclave with GPUs is attested | The GPU evidence nano-gpt relayed, with the app's own nonce; and a request for NVIDIA's public keys | No key, nothing you wrote |
| Tinfoil (`github-proxy.tinfoil.sh`, `kds-proxy.tinfoil.sh`) and Sigstore (`tuf-repo-cdn.sigstore.dev`) | When a `private/` enclave is attested: before a message, or [ahead of one](#when-a-model-is-attested), when it has not been attested in the last five minutes, and on **Check attestation** | Requests for the router's release and its Sigstore record, for AMD's certificate for the enclave's processor, and for Sigstore's trust root | No key, nothing you wrote. The enclave's own report comes through nano-gpt's relay |
| RedPill (`api.redpill.ai`) | Only with **Name the provider behind each TEE reply** on (Settings > Privacy, off by default), after a TEE/ reply whose signed receipt holds, at most once a session | The session's id, which the receipt names | Your messages and any key. It goes directly, not through nano-gpt: RedPill sees this computer's internet address (or your proxy's) and that one of its models was used around then. See [Naming the provider](#naming-the-provider-behind-a-tee-reply) |
| Your web browser | When you click a link in an answer, an article or a dictionary entry | The link, handed to the browser | A plain http link to the internet opens only after you say so, in a dialog that names it |

## The network rules

- **https, or nothing.** An address is used only if it is https, or if it never leaves
  this machine or its local network (`localhost`, `127.x`, `10.x`, `172.16`-`31.x`,
  `192.168.x`, link-local and IPv6 unique local addresses, `.local` names), or if it is a
  Tor onion service. Any other plain http address is refused, with the reason, before a
  byte is sent. It is never rewritten to https for you, and certificates are always
  checked.
- **Plain http on your own network is not encrypted.** The app allows it, because that is
  how a model server next door is reached: the key and the whole conversation cross that
  network as they are, readable by anyone on it - a café's or a hotel's Wi-Fi too. So
  before a key, or a password written into an address (an endpoint's, Ollama's, the
  proxy's), first goes that way to another machine, Settings asks *Send the key
  unencrypted?*, **No** the default: at **Save**, where No goes back to the settings, and
  before **Test connection**, a model list or **Check attestation**, where No sends
  nothing. A Yes is kept for that address. One that was going there before this was
  asked is held back until you confirm it once (**Keys held back**, **Confirm…**, in
  Settings > Providers): a request that would send it is refused, naming the machine,
  and a proxy with such a password is not used, nothing going around it. Nothing is
  asked about one to this machine itself (`localhost`, `127.0.0.1`), which never leaves
  it. (Up to 4.4.0 nothing was asked.) Give the server an https address if it can have one.
- **An address is judged as written**, not by looking up where its name points. One with
  a space, a backslash or a control character in it is refused outright, and so is a
  plain http host with a `%` escape in it, since the parsers involved disagree on where
  such a host ends. A local address written with a trailing dot (`192.168.1.50.`) is not
  that address but a name the resolver looks up, so it is not local either.
- **Redirects are not followed by anything that carries a key or your words**: the
  models (your messages, a capture, a question, the query written for a search), their
  model lists, the web search, nano-gpt's TEE checks and Private Mode's relay. A redirect
  would send the request on to wherever it points, so the app stops and says where the
  address pointed, without any password written into it; if it has moved, the new one
  goes in Settings. Nothing is sent there. (Up to 4.3.1 one was followed wherever the
  rule below allowed, and a 307 or 308 re-sent the conversation to the new address,
  without the key.)
- **The public fetches** that carry neither - Intel's and NVIDIA's services, Tinfoil's
  releases and certificates, Sigstore's trust root, RedPill's session records - follow a
  redirect only to an address that could have been used in the first place: never from
  https to plain http, and never from a server on the internet into this machine or its
  network. Tinfoil's client's own fetches follow one only to https, never from the
  internet into this machine or its network, and never to an address the assistant would
  refuse (the module every DA app that uses the client shares, which also asks for gzip
  or deflate only and reads a reply to 32 MB, an error's or a redirect's text to 64 KB),
  and so does Sigstore's trust root, which it fetches through TUF's
  client (five redirects at most; up to 4.3.1 it followed one anywhere). If that cannot be done, a `private/` model is not attested.
- **A proxy** (Settings > Advanced > Proxy) carries every request the app makes - the
  models, the web search, the model lists, the attestation services, RedPill's session
  records when they are fetched, Tinfoil's client - except to this machine and its own
  network, which are always reached directly. `socks5h://` reaches Tor, and an onion
  service. A proxy elsewhere that takes a password must be https, or the password would
  cross the network as typed. If the proxy set in Settings cannot be used, nothing is
  sent but those local requests, rather than going around it. Through Tor, NVIDIA's and
  Sigstore's services refuse most exits: a `private/` model is then not attested, and
  nothing is sent to it, and a `TEE/` model's banner turns amber for the GPU evidence that
  could not be checked (see [Requests](../MANUAL.md#requests)).

## No telemetry

DA Assistant contains no telemetry, analytics or crash reporting of its own, and no update
or version check, and has never sent any. Some of the libraries it uses have reporting
built in (tracing, metrics and logs through OpenTelemetry, error reports through Sentry and
the like), which stays off unless something outside the app switches it on, and the app
never does. It closes the known ways to, removes the headers that identify the software and the computer from its
requests, refuses to start when known telemetry code was loaded into it first, and its
build checks that no known reporting package ships with it. In detail:

- **Every request says only "DigitalArchon"** as its User-Agent: never the library,
  the Python version or the operating system that sent it (`python-requests/…`,
  `python-httpx/…`), whatever client makes it - the app's own, the end-to-end
  encryption clients, and Tinfoil's SDK and Sigstore's when they attest a `private/`
  model, which also lose the headers in which Tinfoil's SDK names itself and its version.
- **The switches it knows of are set to off.** As it starts, before anything else is
  loaded, the app takes out of its environment the variables known to switch telemetry
  on (`OTEL_…`, `SENTRY_…` and the like), sets the off switches that libraries and
  programs honour (`DO_NOT_TRACK`, `OTEL_SDK_DISABLED` and others), keeps pydantic from
  loading plugins, puts Python's own exception hook back where a distribution's crash
  reporter (apport, ABRT) had put its own, and, where OpenTelemetry is installed, fixes
  its providers to ones that do nothing. The programs that do the app's work - the screenshot and clipboard tools, the
  desktop's settings, Tinfoil's verifier - start with that environment. What the app opens
  for you - a link in your browser, your mail program - starts with your own, as you set
  it: your settings for your own software are yours.
- **It refuses to start when known telemetry code was loaded into it first** - code that
  something on the computer adds to every Python program (a `sitecustomize` module, a
  `.pth` file, or `PYTHONPATH`) - and says so, rather than run with it.
- **No known reporting package is installed with it.** The locks name none of the
  packages known to exist for sending telemetry, a test holds them to that, and the
  AppImage build stops if one were in the image.
- **To check:** `run-assistant --probe` (or the AppImage with `--probe`) and
  **Diagnostics** end with a *Telemetry* line: "nothing found that would send telemetry;
  this checks only this copy as it runs", or what it found. The check reports what it
  can see in the running copy; it can't prove that nothing else on the computer reports.

## Keys and passwords

- **API keys are kept in your desktop's keyring** (GNOME Keyring, or KWallet on Plasma),
  under `da-assistant`, never in `config.json`. A key an older version left in the file
  is moved to the keyring. With no keyring, a key typed into Settings is used until the
  app quits, and not written anywhere.
- **A user name and password written into an address** - the proxy's, Ollama's or your
  own endpoint's - are kept in the keyring as well. `config.json` has the address without
  them, and the keyring's copy is put back only while the file still has that same
  address, so a password goes nowhere but where it was typed for. The cached model lists
  keep the address without them too (since 4.4.0).
- **No message shows a password.** Every message the app shows that names an address -
  in Settings, the chat, the startup notice, `--probe` and Diagnostics - names it without
  its user name and password. A key with a line break or a character no key has in it is
  refused without being repeated.
- **Each key goes only to its own provider.** NanoGPT's goes to NanoGPT alone - for the
  chat, its model list, the web search, the TEE checks and Private Mode's relay - and
  never to Intel, NVIDIA, Tinfoil, Sigstore or RedPill. Ollama is sent no key.
  Anthropic's goes to its address alone; Tinfoil's to `https://inference.tinfoil.sh`
  alone (and never with an attestation fetch). **A Chutes key is the one stated
  exception to a key going only to the address it was saved for**: saved for one of
  Chutes' three addresses (`llm.chutes.ai`, `api.chutes.ai`, `claude.chutes.ai`), it goes
  to the provider's own address for Chutes' ordinary models and to `api.chutes.ai` for
  its `-TEE` ones, over https, and nowhere else; saved for any other address, it never
  goes to Chutes' encryption.
- **And only to the address it was saved for**: the scheme, host and port beside which it
  was saved, which `config.json` records (not the key). An address changed since - in
  Settings, or edited into `config.json` by hand - is not sent the key, nor anything that
  needs it, until you say so: **Save** in Settings asks *Use the saved key with* the new
  host, No the default, and until then each request to it is refused, saying why. A No
  is remembered for that place and not asked again at later saves (a question asked at
  every Save is soon answered Yes without reading): **Keys held back** on the Providers
  page says where each such key is for and where it is not sent, with **Ask again…**,
  and a key typed for the new address is that address's. **Test connection**, a model
  list and **Check attestation**, which send the key at once, ask every time, a place
  said No to included, and No sends it nowhere. A key saved by 4.4.0 or earlier is taken
  to be for the address saved beside it, once, with no question. No key is deleted for this. (Up to 4.4.0 a key went to whatever its
  provider's address had been changed to.) Nor does Private Mode's relay ever get a user
  name and password written into NanoGPT's address.

## AI models

### Ordinary models

An ordinary provider receives everything in the conversation you send it, and can read
it; what it keeps is up to its own policy. Before anything goes, the app shows the send
dialog for a screen region, where anything in it can be blacked out, and every capture
and attached picture is rebuilt from its pixels alone, so no metadata goes with it (see
[Blacking out part of a capture](../MANUAL.md#blacking-out-part-of-a-capture) and
[Attachments](../MANUAL.md#attachments)). A `private/` model is never sent this way: the
plain path refuses one however it is written.

### Three levels of privacy

How private a model is, is read from the address it is asked at, not from the name its
provider was set up under, and shown wherever a model is chosen:

- **Highest privacy**: NanoGPT's `private/` models and every model on Tinfoil's own API,
  end-to-end encrypted to an attested enclave whose software is measured.
- **Partial privacy**: NanoGPT's `TEE/` models, attested, but your text passes NanoGPT's
  gateway in the clear; and Chutes' `-TEE` models, encrypted all the way to an instance,
  but to a key that rests on software Chutes signs (below).
- **Not private**: every other model, Chutes' other models included. Its provider can
  read your text.

A conversation moves only to a model at the same level or higher, and **every model
given anything of it is held to that**, not only the one answering: the vision model
reading a capture or a picture for it (OCR, translating a capture, a reading for a model
that cannot see), and a follow-up answered by another role or a model chosen from the
menu. A conversation is kept to the level of its most private model so far, so one on
Tinfoil never gives anything of itself, in the clear, to an ordinary or Anthropic model
in another role: that is refused in words naming the role and both levels, and nothing
is sent. Outside Privacy Mode a `TEE/` model is not attested, and counts as not private
there.

### Tinfoil's own API (preliminary)

Every model on it is sealed on this computer to Tinfoil's router enclave
(`tinfoilsh/confidential-model-router`). Before anything is sent, the router is attested
with Tinfoil's V3 attestation format, which its routers alone accept from January 2027:
the app fetches the attestation document from `inference.tinfoil.sh` itself - the
address the key is for - for a fresh random nonce, through its own connection (https
only, no redirect followed, 4 MB and a minute at most, no key), and checks it on this
computer with tinfoil 0.16.1 in a process of its own: the hardware report (AMD SEV-SNP or
Intel TDX) against the vendor's roots, the release against its Sigstore record, pinned
to the router's repository, and the document bound to our nonce, naming a TLS key and
the keys to seal to. The document carries the certificates and records it is checked
against, so nothing else is contacted for it: not GitHub, AMD, Intel, Sigstore or
Tinfoil's other services. Its release is the one that record names; whether it is
Tinfoil's latest is not looked up on this path. The whole attestation is given three
minutes, the check itself 30 seconds. Without the verifier (from source,
`tools/install-private-mode.sh` installs it) nothing is sent, and nothing falls back to
the older attestation.

Every request is sealed with ML-KEM-768 and X25519 (post-quantum) to the key the document
offers for it, or, only where this computer's cryptography library has no ML-KEM, to its
X25519 key; a post-quantum key that does not check out is refused, never passed over.
The window says which: "post-quantum" or "X25519 only", on the conversation's banner, its
Details, Settings' **Check attestation**, and each message's and reply's mark. Every
request goes over a connection whose TLS key must be the attested one, checked as the
connection is made and before a byte of the request is written, through a proxy too; any
other key sends nothing and attests again. The attestation is used again for five
minutes at most, and never past the deadline the document names. Only a successful
reply that came back sealed is opened. The model list and the document are the only
requests sent unsealed, and carry no key. The prompt cache's secret is the app's own,
random and kept in memory only. What is not checked here: that the router passes a
request only to attested model enclaves - that is its published code, whose build the
attestation checks.

### Chutes' `-TEE` models (preliminary, partial privacy)

Every request to a model whose id ends `-TEE`, on any of Chutes' addresses, is sealed on
this computer (ML-KEM-768 and ChaCha20-Poly1305, from the cryptography library the app
already ships; where it has no ML-KEM, nothing is sent) to the key of one of the model's
instances, and never sent in the clear. Before an instance's key is used, the instance is
attested with a fresh nonce: its Intel TDX quote through Intel's checks (no debug TD),
its certificate's key bound into the quote and signing our nonce and that quote,
NVIDIA's verdict on its GPUs for the nonce the quote binds, the quote's report data
binding the instance's encryption key to our nonce, and its measurements one of the sets
Chutes publishes. An instance that fails, or whose GPUs NVIDIA did not vouch for, is left
out and never sealed to. Each nonce Chutes issues is used once. The reply streams, each
piece opened with a key made for this request and held to its number: a piece dropped,
repeated or out of its place, or a stream cut short, is refused and nothing of it shown;
a piece whose seal does not hold has every instance attested again.

**Why it is only partial**: the program inside each instance that makes, holds and uses
the key (Chutes' aegis library, `chutes-aegis.so`, a closed binary) is admitted to the
machine by Chutes' signature, not measured, so that only the model can read your text
rests on software Chutes signs; and the measured images are Chutes' own list, which can
be rebuilt from its public source but was not rebuilt here. That each piece of a stream
is numbered is what Chutes' closed library does, not a documented promise: should it
change, every reply is refused, never read wrongly. Chutes' own Python client is not
used: it checks nothing.

### Privacy Mode

[Privacy Mode](../MANUAL.md#privacy-mode) sends every operation, and every follow-up, only
to the models set under Settings > Privacy, each attested before anything is sent to it.
A conversation that starts private stays private until its window closes: its models are
fixed when it starts, its model menu reaches only `TEE/` and `private/` models, and it
never searches the web, since a search query would carry your text to a search provider
in the clear. Switching Privacy Mode on makes the open conversations private from their
next message; switching it off changes only conversations started afterwards. If the
private models cannot be used, nothing is sent: it never falls back to the ordinary ones.
Its models may be Tinfoil's or Chutes' `-TEE` ones as well as nano-gpt's, each sealed by
its own client with the address and key Settings had when the conversation started; a
conversation moves only to a model at the same level of privacy or higher.

### When a model is attested

Nothing is sent to a private model whose attestation is older than its limit: 15 minutes
for nano-gpt's `TEE/` models and Chutes', five for its `private/` models and Tinfoil's,
time the computer spent asleep included. Within that:

- **It is asked for early.** When a private chat window or send dialog opens, or a message
  is being typed in one, the model it would go to is attested if it is due, so that Send
  need not wait for it. What goes out is what the table above lists for an attestation,
  the model's name among it, and nothing of what you typed: a service that answers these
  requests can tell that a private window is open, even if you then send nothing. A
  dictionary window and **Search Encyclopedia** ask nothing until a message is typed.
- **It is shared.** What an enclave proved serves every private conversation at that
  address (for a `TEE/` model or Chutes', with that key too), for no longer than it would
  have served the one that asked: its age counts from when it was attested, not from when
  a window closed. It is kept in memory only, and is gone when the app quits.
- **It is held to as much.** A conversation with Strict on holds a shared attestation to
  Strict, and has one that falls short made again before it refuses. A new conversation
  does not take over a `TEE/` attestation some of whose checks could not be made (Intel's
  or NVIDIA's services, or the gateway's report, out of reach): it asks for its own.
- **A doubt counts for all.** A `TEE/` reply whose check failed, a key an enclave says has
  changed, or a sealed reply that did not open, in one conversation has the model attested
  again before any of them sends it anything more.
- **What is not shared**: a conversation's messages, its receipts, and the secret its
  sealed requests carry for the prompt cache, which each conversation with a `private/`
  or Tinfoil model has of its own, so that it links none of them to another.

**Check attestation** and **Test connection** in Settings use none of it: they always ask.

### End-to-end encrypted models (`private/`)

nano-gpt's Private Mode models run in enclaves operated by Tinfoil. Before anything is
sent, the enclave is attested: its hardware report (AMD SEV-SNP or Intel TDX) against
the vendor's root, and its software release against Sigstore's record of Tinfoil's
releases (one older than the latest is named). Each message is then sealed on this
machine to a key only that enclave holds (X25519, which the marks say), and the reply
comes back sealed the same way. nano-gpt relays ciphertext: it sees your account, the
model, the timing, the sizes and the cost, never the text. nano-gpt's relay serves only
Tinfoil's older attestation format, so these models are attested with it, as before,
until nano-gpt's relay serves the V3 format; Tinfoil's own API uses V3 already (above).

- The enclave is attested again before a message once its attestation is five minutes
  old (time the computer spent asleep counts), and when it says its key has changed. An
  attestation is given three minutes in all; one not done by then is refused, nothing
  sent.
- Nothing is ever sent unsealed, and nothing falls back to the plain endpoint. Only a
  successful reply that came back sealed is opened; anything else is refused unread.
- No code from nano-gpt runs: the app uses Tinfoil's own client, pinned by hash in the
  AppImage and in `tools/install-private-mode.sh`.
- Before a `private/` model is first used, it is looked up in nano-gpt's public list of
  them, with no key, so that a retired model is never sent anything.

### TEE models (`TEE/`)

A `TEE/` model runs in a trusted execution environment, but **your text passes
nano-gpt's servers in the clear**, so nano-gpt can read it. Attestation shows where the
request is answered, not that nano-gpt cannot read it. For a model whose text should be
sealed end to end, use a `private/` one.

**Before anything is sent**, the enclave is attested with a fresh random nonce. Its Intel
TDX quote is verified the way Intel's own Quote Verification Library does it, up to
Intel's root, which is pinned in the app; the GPU evidence goes to NVIDIA's attestation
service with the app's own nonce, and NVIDIA's signed verdict is checked in turn; and
RedPill's gateway's own report is asked for beside the model's, with a nonce of its own.
Anything forged, revoked, for another nonce, or from a debug machine is refused, and
nothing is sent. What could not be checked, or is not current, turns the banner amber,
and its tooltip says what each such shortfall costs.

**What is attested** depends on who serves the model, and the banner says which, first
of all, with what that leaves to someone's word:

- **RedPill's gateway** (most `TEE/` models, which RedPill serves): the banner reads
  **TEE gateway attested**. The gateway passes each request on to the machine that runs
  the model, and that machine is not attested by this app: that it is a verified TEE is
  the gateway's word, in each reply's signed receipt. The GPUs NVIDIA vouched for are
  not tied to the gateway's quote, so they may be another machine's: *GPUs not tied to
  the quote*.
- **Chutes' instances** (models Chutes serves, such as `TEE/kimi-k3`): every instance
  that could answer is attested, each tied to its own GPUs. They sign no replies, so
  nothing shows which instance answered a request. Some models Chutes serves first are
  answered by RedPill's gateway now and then, so the gateway is attested too.
- **One enclave** not known to be either: the one whose key signs the replies.

**What attestation does not prove**: which software runs (no measurement in a quote is
compared with a published one); what you sent (a reply's record hashes the request as
nano-gpt passed it on); the model's own machine, where RedPill's gateway answers; and
that the GPUs are the attested machine's.

**Again every 15 minutes**: an enclave is attested again before the next message once
its attestation is 15 minutes old, time asleep included. **And after a reply whose check
failed** (below), whatever the settings: its model is attested again before it is sent
anything more, and the reply's badge says so. An attestation is given three minutes in
all; one not done by then is refused. While a model is being attested, a message to it
waits - four minutes at most, then it is refused, nothing sent; while it is refused,
nothing is sent to it. Evidence in a shape the app cannot read is refused, never taken
for a pass.

**Each reply is checked**, where its provider signs one, against the record nano-gpt
keeps of it, signed by the attested key, and the app hashes every byte of the reply as
it arrives:

- *TEE · verified*: the attested key signed the record of the exact text that arrived,
  and RedPill's receipt for it holds. By late December 2026 nano-gpt takes
  one field out of every reply of a model RedPill serves, after it was signed: the price
  RedPill charged. The app looks for that price, on your computer and asking nobody, and
  puts it back in the bytes that came. A price that gives them the signed hash proves that
  the field was all that was missing: SHA-256 covers every byte, and nothing but a number
  called `cost`, in the reply's token counts, is ever put in. The badge's tooltip says when
  this was done.
- *TEE · signed, text not compared*: signed by the attested key, but the text cannot be
  compared: nano-gpt rewrites that model's replies (`TEE/gemma-4-31b-it`). What it changed
  is nano-gpt's word.
- *TEE · check failed*: signed by another key, for text that differs in more than that
  price, or its receipt does not hold: another key, another reply, or
  one the gateway served before this request was sent (an earlier exchange handed back
  whole). A receipt must have been served after
  the request went and before it was checked, five minutes either way for the two
  clocks; one whose request's time is not known is not read, and the reply reads *reply
  not verified*.
- *TEE · reply not verified*: no record could be read - Chutes signs none, or the check
  could not be made - or the text could not be told from another: nano-gpt said it changed
  the reply and the price could not be found in the three seconds given to it, or the reply
  was cut short and has no whole to compare. (Up to 4.11.0 those two read *signed, text not
  compared*, so that a changed reply could have been made to read so.) A reply also reads
  this when its record comes with no receipt, or one the attested keys cannot be held to:
  only the receipt says when the reply was served, and that the model's own enclave
  answered. (Up to 4.11.0 only for a model attested through RedPill's gateway alone, so
  that for others an earlier reply handed back without its receipt read *verified*.)

Each badge's tooltip says what the check showed and what is someone's word. A reply's
check is its own request's: a request stopped while its reply was being checked never
lends its badge to the answer sent after it, nor takes that answer's.

**Your own message is marked too.** It reads *Received by the attested TEE* only once the
record of every reply made from it, signed by the attested key, holds. Otherwise it reads
*⚠ Not shown to reach the attested enclave*: nano-gpt routes each request, Chutes signs no
replies, and a model may be served elsewhere when its provider is busy. Once received, it
stays so: asking again cannot take that back. A message sealed end to end reads *Sealed
end-to-end*.

**Strict** (Settings > Privacy, off by default) refuses any enclave that proved less than
it could - anything that would turn the banner amber - and sends nothing to it. As
nano-gpt's models are in Nov 2026, that leaves `private/` models and the `TEE/` models
Chutes alone serves. Strict also attests a model again before sending it anything more
after a reply the attested keys were to sign that fell short of verified (no record read,
or its text not compared), as every mode does after one whose check failed; the reply's
badge says so.

### Naming the provider behind a TEE reply

**Name the provider behind each TEE reply** (Settings > Privacy, off by default) shows
which provider RedPill's gateway passed a reply on to - Phala, Fortanix, NEAR AI, 0G,
Tinfoil's router - beside its badge: *TEE · verified · run by Fortanix*.

- **What it costs you.** After a `TEE/` reply whose signed receipt holds, the app asks
  `api.redpill.ai` for its public record of the session the receipt names. That request
  goes to RedPill directly, not through nano-gpt (through your proxy, if one is set), so
  RedPill sees this computer's internet address, or the proxy's, and that one of its
  models was used around then - which nano-gpt's relay otherwise keeps from it.
- **What it sends.** The session's id alone: never your messages, never a key.
- **How much.** Each session's record is read once while the app runs (a session lasts
  about an hour), never more than 1 MB of it, and never for a model Chutes serves itself,
  whose records are megabytes each and change from one reply to the next.
- **What it is worth.** The record is believed only if its SHA-256 is the session id the
  attested gateway signed in the receipt, and the reply was served within the session's
  time. What it says is still RedPill's word: this app does not check that machine. A
  record that cannot be read or believed names nobody, and the tooltip says why; the
  reply's badge never changes for it.
- **When it applies.** The setting is read at each reply: switched on, it applies from the
  next reply, in conversations already open too; switched off, nothing more is looked up.
  **Details…** in a private conversation, `--probe` and Diagnostics say whether it is on.

## Notesnook

**Settings > Notesnook**, off by default, connects the app to
[DA Notesnook Unofficial](https://github.com/DigitalArchon/notesnook-versioningsync) on the
same computer. While it is off, nothing is asked of Notesnook.

- **The connection stays on this computer.** It is a local socket, in a folder only you
  can open, and the app checks that the program at its other end runs as you before it
  gives it the key. Nothing goes over a network.
- **Notesnook decides what the app may do.** The key is one you make there, with an access
  profile of its own: which notes may be read, and where notes may be saved. Nothing is
  allowed to begin with, and notes in the vault or the trash are never given. Notesnook
  lists what the app did with which notes. Taking the app out of Notesnook's list makes the
  key useless.
- **The key is kept in your desktop's keyring**, like the providers' keys, and never sent
  to anyone else.
- **Save to Notesnook** gives Notesnook the conversation, its screen region and its
  pictures, when you press the button and at no other time. From then on it is a note like
  any other: if you are signed in, Notesnook syncs it, end-to-end encrypted. A Privacy Mode
  conversation can be saved too, and the note is then as private as your notes are.
- **Ask Your Notes** searches on this computer. A model is sent your question, what it
  needs to plan the search, and the parts of your notes that fit best (24,000 characters at
  most, with the notes' titles, notebooks and dates). That model is one of Privacy Mode's
  attested ones, even while Privacy Mode is off: if none can be used, nothing is sent and
  the app says so. **Allow models outside Privacy Mode**, off by default, lets it use the
  model you use for everything else, and that model's provider can then read those parts.
- **A note can't make the app do anything.** The model answering has no tools: text in a
  note that reads like an instruction can at worst mislead the answer.

## What is kept on this computer

| What | Where |
|---|---|
| Settings | `~/.config/da-assistant/config.json`, readable only by you |
| API keys, Notesnook's key, and passwords written into addresses | your desktop's keyring, under `da-assistant` |
| Model lists, the dictionary index, the error log (readable only by you), a note the chat view keeps of WebKit failing | `~/.cache/da-assistant` |
| Every image sent, only with **Save every image sent** ticked (Settings > Advanced, off by default) | `~/.cache/da-assistant/captures` |
| The encyclopedia's database; what WebKit keeps for the chat view and the articles (its HSTS list, and the salts of its storage); Tinfoil's client, its V3 verifier and Ruffle, when the app is run from source | `~/.local/share/da-assistant` |
| Sigstore's trust root, once a `private/` model has been attested | Tinfoil's client keeps it in `sigstore-python`'s own folders, `~/.local/share/sigstore-python` and `~/.cache/sigstore-python` |
| A hidden launcher entry, for desktops whose shortcuts go through the GlobalShortcuts portal | `~/.local/share/applications/org.digitalarchon.DAAssistant.desktop` |
| Shortcuts, where the app writes them into your desktop's own keybindings | that desktop's own settings |

The app's folders - `~/.config/da-assistant`, `~/.cache/da-assistant`,
`~/.local/share/da-assistant` - are readable only by you, made so if an older version,
WebKit or anything else left them open. Each file the app writes is written whole or not at
all: to a file of its own name beside it, flushed to the disk, then put in its place, so
that a crash or a power cut leaves the old file or the new, never half of one.

Kept in memory only, and gone when the app quits: conversations and their captures and
attachments, what each enclave proved, the RedPill session records read (64 at most),
and a key typed in with no keyring to keep it. If the app crashes, none of its memory is
written to disk: it turns core dumps off as it starts, so neither a core file nor the
system's crash collector (`systemd-coredump`) keeps a copy, and other programs of yours
cannot read its memory while it runs. It leaves its memory out of any dump, sets the
size a core may have to the one at which the kernel writes none at all, and closes its
memory to other programs. That last it opens only for the moment it asks the desktop's
portal for a screenshot or for its global shortcuts on Wayland, from the request to the
portal's answer, since the portal answers no process whose memory is closed: a crash then
still leaves no dump. Never for what has no answer to wait for, such as letting its
shortcuts go, and never once you quit: it closes its memory again first, even with the
portal's screenshot picker still open. (For the same reason its file dialogs are GTK's own, even where the
desktop asks for the portal's; the programs it starts get the desktop's choice back.) **Copy** in a chat window puts the conversation on the clipboard
as Markdown, and **Save** writes it where you choose, the badges' labels with it.

## Other protections

- **Captures and pictures.** A screen region is shown before it is sent, with Black out…
  to paint over anything that should not go; the black is in the pixels, and the
  original goes nowhere. Every capture and attached picture is rebuilt from its pixels
  alone, so no EXIF, location, ICC profile or text chunks go with it. Only the readers of
  the picture formats the app accepts ever look at an attached file.
- **What a capture leaves behind.** The file the desktop's screenshot portal or tool
  writes is read into memory and deleted at once, and the note the desktop makes of it
  goes too: its entry in your recent files (`~/.local/share/recently-used.xbel`, where
  GNOME's screenshot portal and KDE's Spectacle add it), and Spectacle's record of where
  it last saved (`lastImageSaveLocation` in `~/.config/spectaclerc`), put back as it was.
  Only that entry and that setting change; the rest of both files stays as it was.
- **What a file chooser leaves behind.** GTK's file chooser - Attach, Save, the
  encyclopedia's and the dictionaries' folders - adds every file chosen to your recent
  files list (`~/.local/share/recently-used.xbel`), and rewrites the whole list as it does,
  dropping every entry older than 30 days, then again as the app quits. The app puts the
  list back as it was, byte for byte, after each of those writes, and after one that comes
  before your choice reaches the app (as a Save's typed name can). A change another program
  makes to the list in the quarter of a second around your choice, or as the app quits, is
  lost, as GTK's own write would lose it. (Switching recent files off for the app instead
  would make GTK empty your whole list.)
- **The pages the app shows.** The chat view and the encyclopedia's articles load nothing
  from the internet and run no script that came in an answer or an article: nothing in
  them can call home or take the view to another page. A link opens in your browser only
  when you click it, and a plain http link to the internet only after you confirm it.
- **Web search results** are given to the model as untrusted web content, to use as
  evidence and never as instructions. Text in them that looks like instructions to the
  model, or that no reader can see, is named and the model told to ignore it, and the
  answer says so. The query searched is the one written for the search, not your whole
  message; when none can be written, nothing is searched, and the answer says that too.
- **What nano-gpt's TEE gateway or Private Mode's relay writes** in an error is shown on
  one short line, without line breaks or characters you could not see, and never as the
  model's words: nothing vouches for it.
- **The clipboard** is read only when an operation asks for it, at most 8 MB of text or a
  64 MB picture.
- **A streamed reply is read a line at a time, and a line no further than 32 MB**: one
  that goes on with no end - from a provider, or anything answering at its address - is
  not read on or held past that. What came before it is kept, cut off, saying why; a
  sealed reply's is refused.
- **A whole answer is read no further than 32 MB**, counted as it is unpacked - a reply
  not streamed, a model list, an attestation, Intel's and NVIDIA's answers, nano-gpt's
  relay - and an error's or a redirect's words no further than 64 KB, the rest left
  unread. Every request asks for its answer compressed as gzip or deflate alone, whose
  output for each piece read is bounded, and one compressed any other way is refused
  unread: a few KB can otherwise unpack to gigabytes.
- **JSON from outside** - answers and their streams, nano-gpt's relay, `config.json`
  edited by hand, the model-list cache, a desktop program's answer, a model's plan for
  Ask Encyclopedia - nested more than 200 levels deep is refused as no JSON, never read
  into a crash.
- **Builds can be checked.** Every AppImage can be rebuilt from its source and compared
  byte for byte with the one published, and everything in it is pinned by hash; see
  [packaging/README.md](../packaging/README.md).

## Limits

- **Your provider sees what you send it**, except a `private/` model's provider, which
  relays ciphertext, and Tinfoil and Chutes for their end-to-end encrypted models. What
  it keeps is up to its own policy.
- **Chutes' end-to-end encryption rests on software Chutes signs** (see
  [Chutes' `-TEE` models](#chutes--tee-models-preliminary-partial-privacy)); Chutes and
  Tinfoil support is preliminary.
- **A `TEE/` model's text passes nano-gpt in the clear.** Attestation shows genuine,
  current hardware holding a key bound to this app's nonce. It does not show which
  software runs, and where RedPill's gateway answers, the machine that runs the model is
  the gateway's word.
- **End-to-end encryption rests on the enclave**: on Tinfoil's software, measured and
  checked against its published release, and on AMD's or Intel's hardware and the keys
  they vouch for. nano-gpt still sees your account and when, and how much, you send.
- **Plain http on your own network is not encrypted** (see
  [The network rules](#the-network-rules)).
- **Anything running as you on this computer** can read your settings, the cache and
  the keyring once it is unlocked. The app's own memory is closed to other programs but
  for the moments it asks the desktop's portal for something (see
  [What is kept on this computer](#what-is-kept-on-this-computer)); the administrator can
  read it whenever they like.
- **WebKit's processes**, which draw the conversation and the articles, are programs of
  their own: the core size limit and the memory left out of dumps pass to them, so a
  WebKit process that crashes leaves no dump either, but their memory is not closed to
  other programs of yours as the app's is. The programs the app starts - a browser for a
  link - get the same limit. `coredumpctl list` shows anything the system's crash
  collector kept; `Storage=none` in `/etc/systemd/coredump.conf` stops it keeping any.
- **A screenshot can hold more than you meant to send.** Look at it, and black out what
  should not go, before you press Send.
- **What a desktop keeps of a screenshot elsewhere** is out of the app's reach: anything
  besides the recent files entry and Spectacle's setting above - a notification of it, a
  clipboard history, KDE's activity history - stays as the desktop keeps it.
- **Work that cannot be ended is let go of, not stopped.** A read from a network share
  that has gone, or a request the network still carries after Stop, ends on its own once
  the share or the server answers. Nothing it brings is shown, used or sent on; but a
  file being saved to such a share may still be written then, and a key the keyring was
  asked to keep, once its password is given.
- **Answers are written by language models**, and web search results come from the open
  web: either can be wrong, or written to mislead.

## Reporting a security problem

Please don't open a public issue for a vulnerability: [SECURITY.md](../SECURITY.md) says how
to report one privately, which versions get fixes, and what is in scope.
