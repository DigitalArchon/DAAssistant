"""Model catalogue: fetch, cache and search a provider's model list.

Each provider (assistant/providers.py) lists its models its own way:

  NanoGPT      the plain OpenAI-shaped list at /v1/models carries only
               id/object/created/owned_by. Pricing, context length and capability flags
               come from `?detailed=true`, so that is what is asked for.
  OpenRouter   /api/v1/models says all of it unasked, with prices per token.
  Ollama       /v1/models is the plain list again, so its own /api/tags is read instead:
               that one says which models see images and which think.
  Anthropic    its own /v1/models, every page (anthropic.list_models), the levels of
               thinking each generation takes; no prices.
  Chutes       Chutes' public list at llm.chutes.ai/v1/models, read without the key
               (chutes.fetch_models), priced per million tokens.
  Tinfoil      its own /v1/models, read without the key (tinfoil_direct.Listing): chat
               models, prices per million tokens, the efforts each takes.
  Other        the detailed list if the endpoint has one, else the plain one - which
               says nothing about images, and the model browser allows for that.

Which list an endpoint has is read from its address (providers.Provider.listing): Chutes'
or Tinfoil's address set up as Other is listed as theirs.

Results are cached on disk, a file per provider, because NanoGPT's detailed list is
~650 KB and rarely changes.
"""

import copy
import os
import threading
import time
from urllib.parse import urlparse

import requests

from . import atomic, netguard, paths, privacy, providers, safejson

CACHE_DIR = paths.CACHE_DIR
CACHE_FILE = os.path.join(CACHE_DIR, "models.json")
CACHE_TTL = 6 * 3600
# Bumped when what is cached changes shape or scope: 2 added the private/ models, which
# an older cache would otherwise hide for up to CACHE_TTL; 3 the reasoning efforts; 4
# whether a model thinks unless told not to; 5 an Ollama model's own sampling; 6 whether
# its provider has paused it.
CACHE_VERSION = 6
# Each of an Ollama server's models is asked after (/api/show), for its own sampling and,
# before Ollama 0.12 or so put them in /api/tags, its capabilities. Not for a library of
# hundreds.
OLLAMA_SHOW_LIMIT = 40
# What a model's Modelfile sets that Ollama's OpenAI-compatible endpoint replaces with
# OpenAI's defaults when a request does not say: see sampling_for.
OLLAMA_SAMPLING = ("temperature", "top_p")

# nano-gpt's end-to-end encrypted models are listed apart from the rest, by the Private
# Mode relay, and by id alone: no prices, context lengths or capabilities.
RELAY_MODELS_PATH = "/api/v1/private/tinfoil/models"
# Each is the same model nano-gpt sells as TEE/..., which is also what it bills as, plus
# the published Private Mode markup (the proxy's README, Sept 2026).
PRIVATE_MODE_MARKUP = 1.05
_PRICE_FIELDS = ("prompt", "completion", "cacheReadInputPer1kTokens", "input_cache_read",
                 "input_cache_write")


def models_url(api_url):
    """Derive the models endpoint from a chat endpoint."""
    return providers.models_url(api_url)


def _price(entry, key):
    pricing = entry.get("pricing") or {}
    value = pricing.get(key)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalise(entry):
    """Flatten one API entry into the shape the UI uses."""
    caps = entry.get("capabilities") or {}
    arch = entry.get("architecture") or {}
    inputs = arch.get("input_modalities") or []
    pricing = entry.get("pricing") or {}
    return {
        "id": entry.get("id") or "",
        "name": entry.get("name") or entry.get("id") or "",
        "description": entry.get("description") or "",
        "owned_by": entry.get("owned_by") or "",
        "category": entry.get("category") or "",
        "context_length": entry.get("context_length"),
        "max_output_tokens": entry.get("max_output_tokens"),
        "vision": bool(caps.get("vision") or "image" in inputs),
        "reasoning": bool(caps.get("reasoning")),
        "tool_calling": bool(caps.get("tool_calling")),
        # The reasoning levels the model accepts, as the provider lists them: e.g.
        # ["low", "high", "max"] for GLM 5.3. "none" among them marks a model that
        # thinks only when asked - see effort_for.
        "efforts": [str(e).lower() for e in entry.get("reasoning_efforts") or []],
        # Thinks unless told not to, where the provider says so: see effort_for.
        "thinks": False,
        "prompt_price": _price(entry, "prompt"),
        "completion_price": _price(entry, "completion"),
        "price_unit": pricing.get("unit") or "",
        "currency": pricing.get("currency") or "USD",
        "aliases": list(entry.get("aliases") or []),
        "subscription": bool((entry.get("subscription") or {}).get("included")),
        # Listed, and answered by nobody for now: nano-gpt pauses TEE/ models while their
        # enclaves' measurements wait to be verified ("available": false; most entries
        # leave it out). Not offered (offering), but kept in the list: what it says of a
        # model still holds for one set in Settings, and for its private/ twin.
        "paused": entry.get("available") is False,
    }


def _per_million(value):
    try:
        return float(value) * 1_000_000
    except (TypeError, ValueError):
        return None


def normalise_openrouter(entry):
    """One of OpenRouter's entries. The shape is close to NanoGPT's detailed one, apart
    from prices, which are per token, and reasoning, which is an object:
    {mandatory, default_enabled, supported_efforts, default_effort}."""
    model = normalise(entry)
    pricing = entry.get("pricing") or {}
    supported = entry.get("supported_parameters") or []
    reasoning = entry.get("reasoning") if isinstance(entry.get("reasoning"), dict) else {}
    model.update({
        "owned_by": model["id"].split("/", 1)[0].lstrip("~") if "/" in model["id"] else "",
        "max_output_tokens": (entry.get("top_provider") or {}).get("max_completion_tokens"),
        "reasoning": bool(reasoning) or "reasoning" in supported,
        "tool_calling": "tools" in supported,
        "efforts": [str(e).lower() for e in reasoning.get("supported_efforts") or []],
        "thinks": bool(reasoning.get("mandatory") or reasoning.get("default_enabled")),
        "prompt_price": _per_million(pricing.get("prompt")),
        "completion_price": _per_million(pricing.get("completion")),
        "price_unit": "per_million_tokens",
    })
    return model


def normalise_anthropic(entry):
    """One of Anthropic's /v1/models entries (anthropic.listing_entry). A model that
    thinks only when asked lists "none" among its levels, so that nothing switches its
    thinking on unasked (effort_for); one whose thinking cannot be turned off (Claude 5,
    Fable, Mythos) does not, and is asked for the least."""
    from . import anthropic
    model = normalise(entry)
    if not anthropic.surface_of(model["id"])[3]:
        model["efforts"] = ["none"] + [e for e in model["efforts"] if e != "none"]
    model["vision"] = True
    model["reasoning"] = True
    return model


def normalise_chutes(entry):
    """One of Chutes' listed models (chutes_e2ee.listed_models). Its models run on vLLM,
    whose chat template switches thinking on or off: one that reasons thinks unless told
    not to, and the least effort tells it not to (llm.LLMClient._encode, chutes.py)."""
    model = normalise(entry)
    if model["reasoning"]:
        model["efforts"] = ["none", "low", "medium", "high"]
        model["thinks"] = True
    return model


class _Getter:
    """What the listing clients are given to GET with: this module's _get (no redirect
    followed, an answer read only so far), so that every list is fetched one way."""

    @staticmethod
    def get(url, **kwargs):
        return _get(url, **kwargs)

    def close(self):
        pass


def _fetch_listing(source, timeout):
    """Anthropic's, Chutes' or Tinfoil's list, by the client that reads each."""
    session = _Getter()
    try:
        if source.listing == "anthropic":
            from . import anthropic
            try:
                listed = anthropic.list_models(session, source.chat_url, source.api_key)
            except anthropic.AnthropicError as e:
                raise ValueError(str(e))
            normaliser = normalise_chutes if source.service == "chutes" \
                else normalise_anthropic
            return [normaliser(entry) for entry in listed.values()]
        if source.listing == "chutes":
            from . import chutes
            try:
                listed = chutes.fetch_models(session)
            except privacy.PrivacyError as e:
                raise ValueError(str(e))
            return [normalise_chutes(entry) for entry in listed.values()]
        from . import tinfoil_direct
        try:
            listed = tinfoil_direct.Listing(tinfoil_direct.base_of(source.chat_url),
                                            session=session).fetch()
        except privacy.PrivacyError as e:
            raise ValueError(str(e))
        return [normalise(entry) for entry in listed.values()]
    finally:
        session.close()


def normalise_ollama(entry):
    """One of the models an Ollama server has, from /api/tags (and /api/show's
    capabilities, where the tags carried none)."""
    name = entry.get("name") or entry.get("model") or ""
    details = entry.get("details") or {}
    caps = entry.get("capabilities") or []
    thinking = "thinking" in caps
    size = entry.get("size")
    described = ", ".join(str(bit) for bit in (
        details.get("family"), details.get("parameter_size"),
        details.get("quantization_level"),
        f"{size / 1e9:.1f} GB" if isinstance(size, (int, float)) and size else None)
        if bit)
    return {
        "id": name,
        "name": name,
        "description": f"On your Ollama server. {described}".strip(),
        "owned_by": "ollama",
        "category": "",
        "context_length": details.get("context_length"),
        "max_output_tokens": None,
        "vision": "vision" in caps,
        "reasoning": thinking,
        "tool_calling": "tools" in caps,
        # Thinking is on unless switched off, and the levels are on and off in all but
        # name for most models: see effort_for.
        "efforts": ["none", "low", "medium", "high"] if thinking else [],
        "thinks": thinking,
        "prompt_price": 0.0,
        "completion_price": 0.0,
        "price_unit": "per_million_tokens",
        "currency": "USD",
        # glm-ocr is glm-ocr:latest, and is asked for either way.
        "aliases": [name[: -len(":latest")]] if name.endswith(":latest") else [],
        "subscription": False,
        "sampling": dict(entry.get("sampling") or {}),
    }


def ollama_sampling(parameters):
    """The sampling a Modelfile sets, from /api/show's "parameters": one setting a line,
    name and value apart by spaces ("temperature                    0")."""
    found = {}
    for line in (parameters or "").splitlines():
        name, _space, value = line.strip().partition(" ")
        if name in OLLAMA_SAMPLING:
            try:
                found[name] = float(value.strip())
            except ValueError:
                pass
    return found


def format_price(model):
    """'$0.08 / $0.50' per million tokens, or '' when the provider gave no pricing."""
    prompt, completion = model.get("prompt_price"), model.get("completion_price")
    if prompt is None and completion is None:
        return ""
    symbol = "$" if (model.get("currency") or "USD").upper() == "USD" else ""

    def fmt(value):
        if value is None:
            return "?"
        if value == 0:
            return "free"
        if value < 0.01:
            return f"{symbol}{value:.4f}".rstrip("0").rstrip(".")
        if value < 1:
            return f"{symbol}{value:.3f}".rstrip("0").rstrip(".")
        return f"{symbol}{value:,.2f}"

    return f"{fmt(prompt)} in / {fmt(completion)} out"


def format_context(model):
    n = model.get("context_length")
    if not n:
        return ""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M ctx".replace(".0M", "M")
    if n >= 1000:
        return f"{n // 1000}K ctx"
    return f"{n} ctx"


def _twin_key(model_id):
    """What a TEE/ id and its private/ twin share: TEE/glm-5.3 <-> private/glm-5-3."""
    return model_id.split("/", 1)[-1].lower().replace(".", "-")


def private_entries(private_ids, entries):
    """A raw entry for each private/ model, made from its TEE/ twin's when the listing
    has one - its capabilities and context, its prices times the markup - or else bare:
    listed, unpriced, capabilities unknown. From StoryLoom's private_catalog.py."""
    twins = {_twin_key(e["id"]): e for e in entries
             if isinstance(e.get("id"), str) and e["id"].startswith("TEE/")}
    made = []
    for model_id in private_ids:
        source = twins.get(_twin_key(model_id))
        entry = copy.deepcopy(source) if source is not None else {}
        entry["id"] = model_id
        entry["aliases"] = []
        # Paused is the TEE/ route, not the twin, which Tinfoil serves by another.
        entry.pop("available", None)
        name = entry.get("name") or model_id.split("/", 1)[-1]
        entry["name"] = f"{name} (end-to-end encrypted)"
        entry["description"] = privacy.E2EE_NOTE + (
            f" The same model as {source['id']}." if source is not None else "")
        pricing = entry.get("pricing")
        if isinstance(pricing, dict):
            for key in _PRICE_FIELDS:
                try:
                    number = float(pricing.get(key))
                except (TypeError, ValueError):
                    continue
                pricing[key] = number * PRIVATE_MODE_MARKUP
        made.append(entry)
    return made


def private_list_url(api_url):
    """Where the Private Mode relay lists its models: public, no key is sent - nor a
    user name and password written into the address (relay_url), which requests and
    httpx would send as a Basic login."""
    parsed = urlparse(netguard.without_password(api_url))
    return f"{parsed.scheme}://{parsed.netloc}{RELAY_MODELS_PATH}"


def private_ids_in(body):
    """The private/ model ids in the relay's list, as JSON."""
    items = body.get("data") if isinstance(body, dict) else None
    return [item["id"] for item in items or []
            if isinstance(item, dict) and isinstance(item.get("id"), str)
            and item["id"].startswith("private/")]


def _get(url, **kwargs):
    """A GET that follows no redirect (netguard.session): a model list is asked for with
    the provider's key, which a redirect would carry on. One is an error that says
    where it pointed."""
    with netguard.session() as session:
        return session.get(url, **kwargs)


def _post(url, **kwargs):
    with netguard.session() as session:
        return session.post(url, **kwargs)


def fetch_private_ids(api_url, timeout=30):
    """The Private Mode relay's model ids (a public list; no key is sent). [] on failure:
    the rest of the catalogue is still worth showing."""
    if netguard.problem(api_url):
        return []
    try:
        response = _get(private_list_url(api_url), timeout=timeout)
        body = response.json() if response.status_code < 400 else {}
    except (requests.exceptions.RequestException, ValueError):
        return []
    return private_ids_in(body)


def offered(model_id, private_ids):
    """Whether the relay's list still has `model_id`: nano-gpt retires Private Mode
    models (private/glm-5-3-flash, Oct 2026). Its dotted alias is the same model, a
    :thinking one is not. None when the list is empty - one that could not be read -
    which says nothing either way. From StoryLoom's private_catalog.py."""
    private_ids = list(private_ids)
    if not private_ids:
        return None
    key = _twin_key(model_id)
    return any(_twin_key(i) == key for i in private_ids)


def cache_file(provider=providers.NANOGPT):
    """A provider's cached list: NanoGPT's where it has always been, the others' beside
    it."""
    if provider == providers.NANOGPT:
        return CACHE_FILE
    return os.path.join(CACHE_DIR, f"models-{provider}.json")


def load_cache(max_age=CACHE_TTL, url=None, provider=providers.NANOGPT):
    """The cached list, or None. `url` is the endpoint it has to have come from, which
    is compared without the user name and password an address may have written into it:
    the cache keeps none (save_cache)."""
    path = cache_file(provider)
    try:
        stat = os.stat(path)
    except OSError:
        return None
    if max_age is not None and time.time() - stat.st_mtime > max_age:
        return None
    try:
        with open(path) as f:
            payload = safejson.load(f)      # a cache anyone of this user's could edit
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    came_from = payload.get("url")
    if isinstance(came_from, str) and netguard.without_password(came_from) != came_from:
        # Written up to 4.3.1, with the address as typed, password and all.
        came_from = _without_password_kept(path, payload, stat)
    # One provider's catalogue is no use for choosing a model from another's.
    if url is not None and came_from != netguard.without_password(url):
        return None
    if payload.get("version") != CACHE_VERSION:
        return None
    return payload.get("models") or None


def cache_age(provider=providers.NANOGPT):
    """How many seconds ago `provider`'s cached list was fetched; None without one."""
    try:
        return max(0, time.time() - os.stat(cache_file(provider)).st_mtime)
    except OSError:
        return None


def _without_password_kept(path, payload, stat):
    """An older cache's address, written over without its password, and the file's age
    as it was: the list is as old as it ever was. The address without it, either way."""
    payload = dict(payload, url=netguard.without_password(payload["url"]))
    try:
        atomic.write_json(path, payload)
        os.utime(path, (stat.st_atime, stat.st_mtime))
    except OSError:
        pass
    return payload["url"]


def save_cache(models, url, provider=providers.NANOGPT):
    """Keep `models` as `provider`'s list, from `url` - without the user name and
    password an address may have written into it. Which endpoint a list came from is
    only compared (load_cache), never sent to, and a password belongs in the keychain
    alone: up to 4.3.1 one typed into an endpoint's address (https://bob:pw@host/v1) was
    written here as typed, beside the keychain's copy. From SealedLore 0db15a2, for its
    picture and video listings."""
    path = cache_file(provider)
    try:
        paths.own_folder(CACHE_DIR)
        # A file of its own to write, then renamed into place, whole (atomic.py). The
        # start-up refresh and a first request's ensure_listed can save the same list
        # at once, on two threads, and with one name for that file they wrote into the
        # same one: one renamed the other's half-written copy into place, and the
        # other's rename failed.
        atomic.write_json(path, {"version": CACHE_VERSION,
                                 "url": netguard.without_password(url),
                                 "fetched": time.time(), "models": models})
    except OSError:
        pass        # a cache failure must never break the browser


def _listed(body):
    """The entries of an OpenAI-shaped model list, or raise ValueError saying what is
    wrong with it."""
    entries = body.get("data") if isinstance(body, dict) else body
    if not isinstance(entries, list):
        raise ValueError("unexpected model list shape")
    entries = [e for e in entries if isinstance(e, dict) and e.get("id")]
    if not entries:
        raise ValueError("provider returned an empty model list")
    return entries


def _get_json(url, headers, params, timeout):
    """The JSON at `url`, or raise ValueError with what went wrong in a few words."""
    try:
        response = _get(url, headers=headers, params=params, timeout=timeout)
    except requests.exceptions.RequestException as e:
        raise ValueError(str(e))
    if response.status_code >= 400:
        raise ValueError(f"HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError:
        raise ValueError("provider returned a non-JSON model list")


def _fetch_ollama(source, headers, timeout):
    """What an Ollama server has, from its own /api/tags."""
    body = _get_json(source.models_url, headers, None, timeout)
    tags = body.get("models") if isinstance(body, dict) else None
    if not isinstance(tags, list):
        raise ValueError("unexpected model list shape")
    tags = [t for t in tags if isinstance(t, dict) and (t.get("name") or t.get("model"))]
    if not tags:
        raise ValueError("the Ollama server has no models; pull one with `ollama pull`")
    show = source.models_url.rsplit("/", 1)[0] + "/show"
    for tag in tags[:OLLAMA_SHOW_LIMIT]:
        try:
            response = _post(show, headers=headers, timeout=timeout,
                             json={"model": tag.get("name") or tag.get("model")})
            shown = response.json() if response.status_code < 400 else {}
        except (requests.exceptions.RequestException, ValueError):
            continue
        if not isinstance(shown, dict):
            continue
        if "capabilities" not in tag and isinstance(shown.get("capabilities"), list):
            tag["capabilities"] = shown["capabilities"]
        tag["sampling"] = ollama_sampling(shown.get("parameters"))
    return [normalise_ollama(tag) for tag in tags]


_asked = {}                 # (provider, list address) -> when it was last fetched for want
_asked_lock = threading.Lock()
ASK_AGAIN_SECONDS = 60


def ensure_listed(config, model_id, timeout=15):
    """Fetch the list of `model_id`'s provider now, if there is none at all.

    The catalogue says how a request to a model is shaped - the reasoning effort a model
    that always thinks is asked for, the room it gets to think in, an Ollama model's own
    temperature - and it was only fetched at startup, once setup was complete. So the
    first requests after a key or an address was entered in Settings went without:
    TEE/glm-5.3 thought at its own length until it ran out of room, and glm-ocr read at
    temperature 1. Called from the worker thread a request is made on, before its
    payload is built; a list that could not be fetched is asked for again only after a
    minute, not on every request.
    """
    source = providers.of(config, model_id)
    if load_cache(max_age=None, url=source.models_url, provider=source.id) is not None:
        return
    key = (source.id, source.models_url)
    with _asked_lock:
        if time.monotonic() - _asked.get(key, -ASK_AGAIN_SECONDS) < ASK_AGAIN_SECONDS:
            return
        _asked[key] = time.monotonic()
    try:
        fetch(config, provider=source.id, timeout=timeout)
    except Exception as e:
        print(f"[models] catalogue not fetched: {e}")


def fetch(config, force=False, timeout=60, provider=None):
    """Return (models, from_cache) for a provider - NanoGPT unless one is named. Raises
    RuntimeError with a readable message."""
    source = providers.get(config, provider or providers.NANOGPT)
    # A key kept for another address is not sent here (key_withheld), and the list is
    # not asked for without it: that answers only "unauthorised".
    refused = source.url_problem() or source.withheld
    if refused:
        raise RuntimeError(refused)
    url = source.models_url
    if not force:
        cached = load_cache(url=url, provider=source.id)
        if cached:
            return cached, True

    headers = {"Authorization": f"Bearer {source.api_key}"} if source.api_key else {}

    last_error = None
    # Detailed first, where a list has two variants - it is the only one carrying
    # pricing and capabilities.
    attempts = [None] if source.listing in ("ollama", "openrouter", "anthropic",
                                            "chutes", "tinfoil") else [
        {"detailed": "true"}, None]
    for params in attempts:
        try:
            if source.listing in ("anthropic", "chutes", "tinfoil"):
                models = _fetch_listing(source, timeout)
                if not models:
                    raise ValueError("provider returned an empty model list")
            elif source.listing == "ollama":
                models = _fetch_ollama(source, headers, timeout)
            else:
                entries = _listed(_get_json(url, headers, params, timeout))
                if source.listing == "openrouter":
                    models = [normalise_openrouter(e) for e in entries]
                else:
                    if source.listing == "nanogpt" and \
                            privacy.offers_private_mode(source.chat_url):
                        entries += private_entries(fetch_private_ids(source.chat_url),
                                                   entries)
                    models = [normalise(e) for e in entries]
        except ValueError as e:
            last_error = str(e)
            continue

        models.sort(key=lambda m: m["id"].lower())
        save_cache(models, url, source.id)
        return models, False

    raise RuntimeError(f"Could not fetch {source.name}'s models from "
                       f"{netguard.shown(url)}: {last_error}")


def offering(models):
    """`models` without those their provider has paused, which answer nobody for now."""
    return [m for m in models if not m.get("paused")]


def search(models, query, vision_only=False, free_only=False, private_only=False):
    """Those offered, filtered by capability, then by all whitespace-separated terms."""
    results = offering(models)
    if private_only:
        results = [m for m in results if privacy.kind_of(m["id"])]
    if vision_only:
        results = [m for m in results if m["vision"]]
    if free_only:
        results = [m for m in results if (m.get("prompt_price") or 0) == 0]

    terms = (query or "").lower().split()
    if not terms:
        return results

    def matches(model):
        haystack = " ".join([
            model["id"], model["name"], model["owned_by"],
            model["category"], model["description"], " ".join(model["aliases"]),
        ]).lower()
        return all(term in haystack for term in terms)

    return [m for m in results if matches(m)]


def accepts_images(config, model_id):
    """Whether `model_id` accepts images, from the cached catalogue: True, False, or None
    when the catalogue has not been fetched or does not list it.

    Any age of cache will do - a model does not gain or lose vision often - so this never
    waits on the network; the app refreshes the catalogue in the background at startup.
    """
    model = resolve(cached_for(config, model_id) or [], model_id)
    return None if model is None else bool(model.get("vision"))


def sampling_for(config, model_id):
    """The temperature and top_p an Ollama model's own Modelfile sets, to be sent with
    each request to it; {} for any other model.

    Ollama's OpenAI-compatible endpoint, which is the one used, does not leave a model
    its own: a request that does not name a temperature is run at OpenAI's default of
    1, and top_p at 1, whatever the Modelfile says. glm-ocr's says 0, and at 1 it was
    measured skipping the second column of a page, garbling Greek and dropping dim text
    that it reads without fault at 0. qwen3's says 0.6 and 0.95.
    """
    if providers.provider_id(config, model_id) != providers.OLLAMA:
        return {}
    model = resolve(cached_for(config, model_id) or [], model_id)
    return dict((model or {}).get("sampling") or {})


def context_for(config, model_id):
    """How many tokens `model_id` takes in all, prompt and reply, from the cached
    catalogue; None when it does not say."""
    model = resolve(cached_for(config, model_id) or [], model_id)
    try:
        length = int((model or {}).get("context_length") or 0)
    except (TypeError, ValueError):
        return None
    return length or None


def cached_for(config, model_id):
    """The cached list of the provider `model_id` is asked of, whatever its age."""
    source = providers.of(config, model_id)
    return load_cache(max_age=None, url=source.models_url, provider=source.id)


def rates_for(config, model_id):
    """What the provider's list says `model_id` costs, as tee_price has it: thousandths
    of a dollar per million tokens (sent, answered, None) - or None."""
    model = resolve(cached_for(config, model_id) or [], model_id) or {}
    if model.get("price_unit") != "per_million_tokens":
        return None
    prices = [model.get("prompt_price"), model.get("completion_price")]
    if not all(isinstance(price, (int, float)) and 0 <= price < 1000 for price in prices):
        return None
    return (*(round(price * 1000) for price in prices), None)


EFFORT_ORDER = ["minimal", "low", "medium", "high", "xhigh", "max"]


def effort_for(config, model_id, wanted=None):
    """The reasoning effort to ask `model_id` for, or None to ask for nothing.

    A level is only ever sent to a model that lists its reasoning levels:
      - "none" (the setting None) goes to a model that lists "none" - one whose
        thinking can be switched off. A model that always thinks, GLM 5.3 for one, is
        asked for its lowest level instead: nano-gpt refuses "none" for it outright
        ("GLM 5.3 always thinks and does not support disabling reasoning").
      - any other level goes only to a model that always reasons, one that does not
        list "none". Measured live (Sept 2026), asking a model that thinks only when
        asked - deepseek/deepseek-v4-pro, listed as ["none", "high", "max"] - for any
        effort switched its thinking on: 35 tokens and 2s became 1,143 and 15s.
      - and to one that lists "none" but thinks unless told not to, where the provider
        says which those are (OpenRouter's default_enabled, any thinking model on
        Ollama): asking those for a level switches nothing on.
    A model the catalogue says nothing about is left alone.

    `wanted` (the setting, "low" by default) becomes the nearest level the model
    offers, rounding up: GLM 5.3 offers low, high and max, so "medium" is "high".
    """
    wanted = (wanted or getattr(config, "reasoning_effort", "low") or "low").lower()
    model = resolve(cached_for(config, model_id) or [], model_id)
    levels = (model or {}).get("efforts") or []
    if not levels:
        return None
    if wanted == "none":
        if "none" in levels:
            return "none"
        return next((level for level in EFFORT_ORDER if level in levels), None)
    if "none" in levels and not model.get("thinks"):
        return None
    if wanted in levels:
        return wanted
    at = EFFORT_ORDER.index(wanted) if wanted in EFFORT_ORDER else 1
    for level in EFFORT_ORDER[at:] + list(reversed(EFFORT_ORDER[:at])):
        if level in levels:
            return level
    return None


def resolve(models, name):
    """Find a model by exact id, then by alias, then case-insensitively."""
    if not name:
        return None
    for model in models:
        if model["id"] == name:
            return model
    for model in models:
        if name in model["aliases"]:
            return model
    lowered = name.lower()
    for model in models:
        if model["id"].lower() == lowered:
            return model
        if any(a.lower() == lowered for a in model["aliases"]):
            return model
    return None
