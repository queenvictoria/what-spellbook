"""The HTTP API: a transport layer over ``backend.service``.

Nothing here contains logic. Every endpoint validates its input, calls one service
method, and maps the result or a typed error to a status code. That is deliberate: the
service is shared with the CLI, so a rule that lives in a route handler would be a rule
the CLI does not have.

Error mapping is the main thing this layer owns:

===========================  ======  ============================================
Error                        Status  Meaning
===========================  ======  ============================================
``ValueError``               400     Bad input the caller can fix
``CharacterNotFound``        404     No such character sheet
``CharacterNotLoaded``       409     The request needs a character and none is loaded
``rules.RulesUnavailable``   404     The 2024 SRD has no rule for the question
``NoEligibleSpells``         422     The character's rules allow no book picks
``llm.EmptyCompletion``      502     The model returned nothing
``llm.LLMUnavailable``       503     The model could not be reached
``llm.EmbeddingUnavailable`` 503     The embedding server could not be reached
===========================  ======  ============================================

The distinction that matters most: 4xx means "your request cannot work", 5xx means "the
server could not do it just now". Retrying a 422 is pointless; retrying a 502 is not.

Every model failure carries a message written for the person who has to fix it - see
``llm.explain_failure``. The route handlers do not compose those messages; they hand the
typed error to ``_model_failure`` and let the library's wording through, so the CLI and
the API cannot drift into telling the user two different things.

Session model: one index load per process, one service per character. ``SpellbookService``
is stateless between calls beyond the loaded sheet, so it is created once at startup and
reused - loading the vector index per request would dominate the response time.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import threading
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from datetime import datetime, timezone
from pathlib import Path

import anyio
from fastapi import (
    FastAPI,
    File,
    HTTPException,
    Query,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import PlainTextResponse

from backend.libs import cache as cache_store
from backend.libs import (
    character_import,
    characters,
    config,
    context_install,
    context_manager,
    indexing,
    ionas,
    licensing,
    llm,
    rules,
    search,
    service,
    spellstats,
    spells,
    srd,
)

from . import schemas, streaming


def _error(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail=message)


def _status_for(error: BaseException) -> tuple[int, str] | None:
    """The status and message a *typed* failure should reach a client as, or ``None``.

    Shared by both transports, because a status code is a contract and the two must not be
    able to disagree about one. ``None`` means "not a failure this layer knows", which the
    caller decides about: the HTTP routes re-raise it so a traceback names the handler that
    was widened without this being taught about it, and the websocket reports it as a 500
    rather than pretending to know better.

    ``ValueError`` is checked last of the builtins because several typed errors subclass it
    (``CharacterImportError`` is one), so a broader check first would flatten the specific
    code into 400.
    """
    if isinstance(error, characters.CharacterNotFound):
        return 404, str(error)
    if isinstance(error, rules.RulesUnavailable):
        return 404, str(error)
    if isinstance(error, service.CharacterNotLoaded):
        return 409, str(error)
    if isinstance(error, service.NoEligibleSpells):
        return 422, str(error)
    if isinstance(error, character_import.CharacterImportError):
        return 422, str(error)
    if isinstance(error, llm.EmptyCompletion):
        return 502, str(error)
    if isinstance(error, llm.LLMUnavailable):
        # Includes ``EmbeddingUnavailable``: embeddings go to the same Ollama, so the same
        # advice applies and the same retry is honest.
        return 503, str(error)
    if isinstance(error, indexing.IndexUnavailable):
        return 503, str(error)
    if isinstance(error, ValueError):
        return 400, str(error)
    return None


def _model_failure(error) -> HTTPException:
    """Map a model or embedding failure to the status its caller should act on.

    Two codes, because they mean different things to a client:

    * 502 - the model answered, but with nothing (a thinking model spent its budget on
      hidden reasoning). Retrying or a smaller scenario may work; the server is reachable.
    * 503 - the model could not be reached at all. Ollama is down, or a remote provider
      refused the key. Retrying is pointless until someone fixes the backend.

    Embeddings go to the same Ollama, so ``EmbeddingUnavailable`` is a 503 too, and the
    message explains that the *local stack* is down rather than that the model answered
    badly - the difference is what tells a user to run `ollama serve`.

    Anything else is re-raised rather than dressed up as a 500: the routes catch exactly
    these two types, so a third arriving here means a handler was widened without this
    being taught about it, and a traceback in the log is more use than a plausible status.
    """
    mapped = _status_for(error)
    if mapped is None:
        raise error
    status, message = mapped
    provider_error = getattr(error, "provider_error", None)
    if provider_error:
        return HTTPException(
            status_code=status,
            detail={"message": message, "provider_error": provider_error},
        )
    return _error(status, message)


def _model_cost_label(item: dict) -> str:
    pricing = item.get("pricing") or {}
    prompt = pricing.get("prompt")
    completion = pricing.get("completion")
    if prompt is None and completion is None:
        return ""
    try:
        prompt_value = float(prompt or 0) * 1_000_000
        completion_value = float(completion or 0) * 1_000_000
        return f"${prompt_value:.2f}/M in · ${completion_value:.2f}/M out"
    except (TypeError, ValueError):
        return ""


def _run_id(directory) -> str:
    """The directory name used as an opaque run id.

    The name is already ``<level>-<party>-<db>-<books>-<scenario hash>``, so it is
    unique within a character without a lookup table, and exposing it reveals nothing a
    caller cannot compute from the scenario it just sent.
    """
    return Path(directory).name


def _scaling_for(service_for, character: str | None, spell: dict) -> str | None:
    """The spell's note for ``character``, or ``None`` if it cannot be worked out.

    Best-effort on purpose. The note is an addition to a card whose text is read straight
    from a file, so a missing or unreadable sheet must not turn a working spell lookup into
    a 404 - the spell is still quotable, it just cannot be contextualised. That is the same
    bargain ``spell_scaling`` makes with a model failure.
    """
    try:
        return service_for(character).spell_scaling(spell)
    except HTTPException as e:
        logging.warning(f"No character for the spell note ({e.detail}); omitting it.")
        return None


def _resolve_run(svc, reference: str) -> str:
    """Turn an opaque run id back into the directory ``replay`` expects.

    An id is only resolvable against the current cache, so a directory that has since
    been deleted falls through to ``replay`` as an ordinary unmatched reference. Any
    other reference - a scenario fragment, a hash, a path - is passed straight through
    so the CLI and the API accept exactly the same set of things.
    """
    for run in svc.history():
        if _run_id(run["directory"]) == reference:
            return run["directory"]
    return reference


def create_app(
    *, vector_db=None, backend=None, character_name=None, cache_dir=None
) -> FastAPI:
    """Build the app, optionally around an injected index and model.

    Injection is what makes this testable: a test passes a fake index and a fake model
    and gets real routing, real serialisation and real error mapping without Ollama or
    OpenRouter. Without it every test would need the live index.
    """
    app = FastAPI(
        title="What Loadout API",
        version=config.APP_VERSION,
        description=(
            "Spell recommendations and character lookups for a D&D 5.5e (2024) Warlock. "
            "The rules answers are grounded in the 2024 SRD only."
        ),
    )

    # The Vite dev server runs on a different origin, so the browser needs CORS. Scoped
    # to the dev origins rather than '*' so a deployment must make the choice explicitly.
    # The origins follow FRONTEND_PORT so a second dev server on another port works
    # without editing this file.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.dev_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    state = {
        "db": vector_db,
        "backend": backend,
        "character_name": character_name,
        "cache_dir": (
            Path(cache_dir) if cache_dir is not None else config.CACHE_DIR_PATH
        ),
        "services": {},
        # What the browser last pushed, held **in memory for the life of the process**. The
        # server writes no settings file: the key is a credential, and a copy of it on disk is
        # a liability nobody asked for. The browser is the durable store and re-pushes on load,
        # so a restart is recovered from rather than lost.
        "overrides": {},
        "index_status": {"state": "unknown", "indexed": 0, "total": 0, "size": 0,
                          "index_version": None, "indexed_at": None, "error": None},
        "index_lock": threading.Lock(),
    }

    def get_db():
        """The vector index, loaded once per process."""
        if state["db"] is None:
            try:
                state["db"] = indexing.ensure_db()
            except indexing.IndexUnavailable as e:
                raise _error(503, f"The spell index is unavailable: {e}")
        return state["db"]

    def resolved_character(name: str | None) -> str:
        """The sheet stem the server would load for ``name``, applying its own default.

        One helper rather than the expression repeated, because ``/api/character`` has to
        report the stem it resolved as well as the service having to pick one - and two copies
        of "which character?" is the same class of bug as two copies of "where is the rule?".
        """
        wanted = name or state["character_name"] or config.DEFAULT_CHARACTER
        return Path(str(wanted)).stem

    def service_for(name: str | None) -> service.SpellbookService:
        """A service for one character, memoised so a sheet is read once."""
        key = resolved_character(name)
        if key not in state["services"]:
            try:
                sheet = characters.load_character_data(key)
            except characters.CharacterNotFound as e:
                raise _error(404, str(e))
            state["services"][key] = service.SpellbookService(
                get_db(),
                sheet,
                backend=state["backend"],
                cache_dir=state["cache_dir"],
                overrides=state["overrides"],
            )
        return state["services"][key]

    # --- health ---

    @app.get("/api/health", response_model=schemas.HealthSchema, tags=["meta"])
    def health():
        """Liveness plus the settings a client needs to describe the session."""
        try:
            svc = service_for(None)
            name = characters.character_name(svc.character)
            model = llm.model_name(svc.llm)
        except HTTPException:
            name, model = None, None
        return schemas.HealthSchema(
            status="ok",
            character=name,
            model=model,
            index_version=config.INDEX_VERSION,
            cache_dir=str(state["cache_dir"]),
        )

    # --- character ---

    @app.get(
        "/api/character", response_model=schemas.CharacterSchema, tags=["character"]
    )
    def get_character(name: str | None = Query(default=None)):
        """The loaded sheet, for the character screen."""
        svc = service_for(name)
        return schemas.CharacterSchema(
            name=characters.character_name(svc.character) or "unknown",
            # The stem the service actually loaded, not the one requested: with no `name` the
            # server picks its own from `CHARACTER`, and a picker has to show what it is
            # looking at rather than a blank selection.
            id=resolved_character(name),
            sheet=svc.character,
            text=svc.character_text,
        )

    @app.get(
        "/api/characters",
        response_model=list[schemas.CharacterEntrySchema],
        tags=["character"],
    )
    def list_characters():
        """Sheets available on disk, for a character picker.

        Each entry carries both the stem to select and the name to display. Reading every sheet
        to find its `Name` costs one small YAML parse per character - there are a handful - and
        the alternative is a picker listing `lois` next to a card titled `Lois`.

        A sheet that cannot be read is still listed, displaying its stem. A picker that silently
        omitted a file would make a broken sheet look like a missing one, and the error belongs
        on the screen that tries to load it.
        """
        directory = config.resolve(config.CHARACTERS_DIR)
        entries = []
        for path in sorted(directory.glob("*.yaml")):
            try:
                data = characters.load_character_data(path.stem)
            except characters.CharacterNotFound:
                entries.append(
                    schemas.CharacterEntrySchema(id=path.stem, name=path.stem)
                )
            else:
                entries.append(
                    schemas.CharacterEntrySchema(
                        id=path.stem,
                        name=characters.character_name(data) or path.stem,
                    )
                )
        return entries

    @app.post(
        "/api/characters",
        response_model=schemas.CharacterEntrySchema,
        status_code=201,
        tags=["character"],
    )
    def import_character(request: schemas.CharacterImportRequest):
        """Validate and save a YAML sheet in the user's character directory."""
        try:
            stem, data = characters.import_character(
                request.filename,
                request.content,
                overwrite=request.overwrite,
            )
        except characters.CharacterAlreadyExists as e:
            raise _error(409, str(e))
        except ValueError as e:
            raise _error(422, str(e))

        # A service holds the parsed sheet. Replace it on the next request if this import
        # deliberately updated the sheet already loaded in this process.
        if request.overwrite:
            state["services"].pop(stem, None)

        return schemas.CharacterEntrySchema(
            id=stem,
            name=characters.character_name(data) or stem,
        )

    @app.post(
        "/api/characters/parse-pdf",
        response_model=schemas.CharacterParseSchema,
        tags=["character"],
    )
    def parse_character_pdf(file: UploadFile = File(...)):
        """Parse a D&D Beyond PDF to YAML for review; does not save the sheet."""
        if Path(file.filename or "").suffix.lower() != ".pdf":
            raise _error(422, "Choose a PDF character sheet.")
        content = file.file.read(character_import.MAX_PDF_BYTES + 1)
        if len(content) > character_import.MAX_PDF_BYTES:
            raise _error(422, "PDF files must be no larger than 20 MB.")
        try:
            model = state["backend"] or llm.build_llm(
                config.model_overrides(state["overrides"])
            )
            stem, _, parsed_yaml = character_import.parse_character_pdf(
                content,
                filename=file.filename or "character.pdf",
                model=model,
            )
        except character_import.CharacterImportError as e:
            raise _error(422, str(e))
        except llm.EmptyCompletion as e:
            raise _model_failure(e)
        except llm.LLMUnavailable as e:
            raise _model_failure(e)
        return schemas.CharacterParseSchema(
            suggested_filename=f"{stem}.yaml",
            content=parsed_yaml,
        )

    # --- settings ---

    def settings_payload() -> schemas.SettingsSchema:
        """The editable names, the server's own fallbacks, and what is actually in effect.

        Resolved through ``config.model_overrides`` rather than from the environment, because
        the environment is only *half* the answer once a browser has pushed something. Reading
        it directly made this endpoint disagree with ``/api/health`` after a save - the page
        reported the server's old model while the service, which does merge, used the new one.
        """
        effective = config.model_overrides(state["overrides"])
        launch = config._launch_env()
        reasoning_provider, reasoning_model = config.select_model(effective)
        fast_provider, fast_model = config.select_fast_model(effective)
        # What each box *resolves* to, which is what a fresh browser needs to open on. A box
        # can be empty while the server still runs a model - the provider falls back to what
        # the key allows, and an unset fast model follows the reasoning one - so the form
        # would otherwise show five blanks beside a card confidently naming a model.
        in_effect = {
            "reasoning_provider": reasoning_provider,
            "reasoning_model": reasoning_model,
            "fast_provider": fast_provider,
            "fast_model": fast_model,
            "ollama_model": config._clean(effective.get("OLLAMA_MODEL"))
            or config.OLLAMA_MODEL,
        }
        fields = []
        for setting in config.MODEL_SETTINGS:
            value = config._clean(effective.get(setting.env)) or None
            resolved = in_effect.get(setting.key)
            # Whether a *stored* secret cannot work, which is the one thing the page cannot
            # see for itself: a key is masked on the way out, so a mask or a truncated paste
            # looks like a loaded credential until the provider rejects it.
            #
            # Only when a value is present. "No key" is not a broken key - the Claude field is
            # empty for anyone using OpenRouter, and flagging it would put a red badge on a
            # page whose settings are fine. A provider chosen *with no key* is already reported
            # by the resolved card, because the server falls back to Ollama there.
            problem = None
            if setting.secret and value:
                owner = config.PROVIDER_BY_KEY_ENV.get(setting.env)
                problem = config.key_problem(owner, value) if owner else None
            fields.append(
                schemas.SettingFieldSchema(
                    key=setting.key,
                    label=setting.label,
                    help=setting.help,
                    # A secret is masked, always - including when it came from the environment, so
                    # the response is never a way to read the key back out of the server.
                    value=config.mask_secret(value) if setting.secret else value,
                    secret=setting.secret,
                    choices=list(setting.choices) if setting.choices else None,
                    group=setting.group,
                    resolved=config.mask_secret(value) if setting.secret else resolved,
                    problem=problem,
                )
            )
        pinned = [
            setting.key
            for setting in config.MODEL_SETTINGS
            if config._clean(launch.get(setting.env))
        ]
        notices = {
            "reasoning": None,
            "fast": None,
        }
        for role, provider_name, model_name, model_key, provider_key in (
            (
                "reasoning",
                reasoning_provider,
                reasoning_model,
                "reasoning_model",
                "reasoning_provider",
            ),
            ("fast", fast_provider, fast_model, "fast_model", "fast_provider"),
        ):
            if model_key in pinned or provider_key in pinned:
                notices[role] = (
                    f"Using {provider_name} / {model_name} because this setting was pinned "
                    "when the server started; browser settings cannot override it."
                )
            elif provider_name == "ollama" and model_name == config.OLLAMA_MODEL:
                notices[role] = (
                    f"Using Ollama / {model_name}. A remote provider was not selected, "
                    "usually because its API key is missing or unusable."
                )
        return schemas.SettingsSchema(
            version=config.APP_VERSION,
            fields=fields,
            reasoning_model=reasoning_model,
            reasoning_provider=reasoning_provider,
            fast_model=fast_model,
            fast_provider=fast_provider,
            reasoning_notice=notices["reasoning"],
            fast_notice=notices["fast"],
            pinned=pinned,
            any_pinned=bool(pinned),
        )

    @app.get("/api/models", response_model=list[schemas.ModelCatalogSchema], tags=["settings"])
    def list_models(provider: str | None = Query(default=None), q: str = Query(default="")):
        """Return provider-aware model suggestions without exposing credentials."""
        catalogs = [
            schemas.ModelCatalogSchema(
                provider="openrouter",
                models=[],
                message="OpenRouter models are fetched from your account.",
            ),
            schemas.ModelCatalogSchema(
                provider="ollama",
                models=[config.OLLAMA_MODEL, "qwen3:4b", "qwen3.5:4b", "nomic-embed-text"],
                message="Installed-model discovery requires a reachable Ollama server.",
            ),
        ]
        try:
            openrouter_key = config._clean(os.environ.get("OPENROUTER_API_KEY"))
            if openrouter_key and config.key_problem("openrouter", openrouter_key) is None:
                request = Request(
                    f"{config.OPENROUTER_BASE_URL.rstrip('/')}/models",
                    headers={"Accept": "application/json", "Authorization": f"Bearer {openrouter_key}"},
                )
                with urlopen(request, timeout=10) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                entries = [item for item in payload.get("data", [])
                           if isinstance(item, dict) and isinstance(item.get("id"), str)]
                models = sorted(item["id"] for item in entries)
                costs = {
                    item["id"]: _model_cost_label(item)
                    for item in entries
                    if _model_cost_label(item)
                }
                urls = {item["id"]: f"https://openrouter.ai/{item['id']}" for item in entries}
                catalogs[0] = catalogs[0].model_copy(update={"models": models, "costs": costs, "urls": urls})
            else:
                catalogs[0] = catalogs[0].model_copy(update={
                    "available": False, "message": "OpenRouter API key is unavailable."
                })
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
            catalogs[0] = catalogs[0].model_copy(update={
                "available": False, "message": f"OpenRouter model list unavailable: {error}"
            })

        try:
            request = Request(f"{llm.ollama_host().rstrip('/')}/api/tags",
                              headers={"Accept": "application/json"})
            with urlopen(request, timeout=3) as response:
                payload = json.loads(response.read().decode("utf-8"))
            installed = [item.get("name") for item in payload.get("models", [])]
            catalogs[1] = catalogs[1].model_copy(update={
                "models": sorted(set(catalogs[1].models + [name for name in installed if name]))
            })
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
            catalogs[1] = catalogs[1].model_copy(update={
                "available": False, "message": f"Ollama model list unavailable: {error}"
            })
        if provider:
            catalogs = [catalog for catalog in catalogs if catalog.provider == provider]
        if q.strip():
            needle = q.casefold()
            catalogs = [catalog.model_copy(update={
                "models": [model for model in catalog.models if needle in model.casefold()]
            }) for catalog in catalogs]
        for index, catalog in enumerate(catalogs):
            if catalog.provider == "openrouter":
                catalogs[index] = catalog.model_copy(update={"models": catalog.models[:10]})
        return catalogs

    @app.get("/api/settings", response_model=schemas.SettingsSchema, tags=["settings"])
    def get_settings():
        """The editable settings, for the settings page.

        The server's own values are returned rather than only echoed back on a write, because
        a fresh browser has nothing stored and needs somewhere to start. They are *fallbacks*,
        not the current state: the browser holds the settings and is the authority on them.
        """
        return settings_payload()

    @app.put("/api/settings", response_model=schemas.SettingsSchema, tags=["settings"])
    def put_settings(request: schemas.SettingsRequest):
        """Take the client's settings, so the next request is served with them.

        **Absent and blank mean different things, and that difference is what keeps the key
        alive.** An absent field is *no change*: a secret box is never pre-filled (the server
        only sends a mask), so the page cannot resend a key it already holds, and reading
        "not resent" as "cleared" wiped the credential on every save after the first. A blank
        string is a deliberate removal, which is how the Clear button forgets a key.

        **Forgetting everything is ``reset``, not an empty body.** An empty push used to mean
        "forget everything", which collided with a page that genuinely had nothing stored: the
        settings page pushed whatever its own origin held, so opening it from a second dev
        server - a different `localStorage` - sent `{}` and reverted a configured server to
        Ollama. Merging is now unconditional, and only the Reset button sets the flag.

        **The service cache is dropped on every push.** A service holds the model client it was
        built with, so keeping them would mean the page saved a new model and the next
        recommendation used the old one - the page would look broken while doing exactly what
        it said. Services are rebuilt on the next request, which is cheap (the vector index is
        shared); rebuilding only the model client would be marginally cheaper, and would be
        wrong the moment a second setting joined the cache key.
        """
        if request.reset:
            state["overrides"].clear()
        else:
            state["overrides"].update(request.supplied())
        state["services"].clear()
        return settings_payload()

    # --- context installation ---

    def index_status():
        status = dict(state["index_status"])
        db_path = config.resolve(config.DB_DIR)
        if db_path.exists():
            status["size"] = sum(path.stat().st_size for path in db_path.rglob("*") if path.is_file())
        breakdown = []
        try:
            if (db_path / "chroma.sqlite3").exists():
                db = indexing.Chroma(persist_directory=str(db_path), embedding_function=indexing.get_embeddings())
                rows = db.get(include=["metadatas"])["metadatas"] or []
                counts = {}
                for metadata in rows:
                    doc_type = str(metadata.get("doc_type") or "unknown")
                    source = str(metadata.get("source") or "unknown")
                    if doc_type == "ionas-politis":
                        source = "ionas-politis"
                    elif doc_type in {"spell", "item"}:
                        source = "spell corpus"
                    key = (doc_type, source)
                    counts[key] = counts.get(key, 0) + 1
                breakdown = [schemas.IndexBreakdownSchema(doc_type=doc_type, source=source, chunks=count)
                             for (doc_type, source), count in sorted(counts.items())]
        except Exception:
            logging.debug("Could not read index breakdown.", exc_info=True)
        status["breakdown"] = breakdown
        if status["state"] == "unknown" and breakdown:
            status["state"] = "complete"
            status["indexed"] = sum(item.chunks for item in breakdown)
            status["total"] = status["indexed"]
            status["index_version"] = indexing.index_metadata().get("index_version")
        return schemas.IndexStatusSchema(**status)

    @app.get("/api/context/index", response_model=schemas.IndexStatusSchema, tags=["settings"])
    def get_index_status():
        return index_status()

    @app.post("/api/context/index", response_model=schemas.IndexStatusSchema, tags=["settings"])
    def start_index():
        if state["index_status"]["state"] == "running":
            return index_status()
        state["index_status"] = {"state": "running", "indexed": 0, "total": 0, "size": 0,
                                  "index_version": None, "indexed_at": None, "error": None}

        def run():
            try:
                def progress(indexed, total):
                    db_path = config.resolve(config.DB_DIR)
                    size = sum(path.stat().st_size for path in db_path.rglob("*") if path.is_file()) if db_path.exists() else 0
                    state["index_status"].update(indexed=indexed, total=total, size=size)
                indexing.build_index(config.DOCS_DIR_PATH, config.DB_DIR, srd_path=config.CONTEXT_DIR_PATH / "srd",
                                     ionas_path=config.IONAS_DIR_PATH, progress=progress)
                state["index_status"].update(state="complete", indexed_at=datetime.now(timezone.utc).isoformat(),
                                              index_version=config.INDEX_VERSION)
            except Exception as error:
                state["index_status"].update(state="error", error=str(error))

        threading.Thread(target=run, daemon=True).start()
        return index_status()


    @app.post(
        "/api/context/install",
        response_model=schemas.ContextInstallSchema,
        tags=["settings"],
    )
    async def install_context(
        archive: UploadFile = File(...), provenance: UploadFile = File(...)
    ):
        """Install a local ZIP package and its required PROVENANCE.md sibling."""
        if not provenance.filename or not provenance.filename.lower().endswith(".md"):
            raise _error(400, "The provenance upload must be a Markdown file.")
        try:
            installed = context_install.install(
                await archive.read(), await provenance.read(), config.USER_CONTEXT_DIR_PATH
            )
        except context_install.ContextInstallError as error:
            raise _error(400, str(error)) from error
        # A changed context source must be picked up by directory-derived readers and by the
        # next index validation; no user-uploaded path or content is returned here.
        return schemas.ContextInstallSchema(
            installed=installed,
            provenance="data/context/<context>.PROVENANCE.md",
        )

    @app.post(
        "/api/context/provenance-preview",
        response_model=schemas.ContextProvenanceSchema,
        tags=["settings"],
    )
    def provenance_preview(request: schemas.ContextUrlRequest):
        """Download an HTTPS archive and draft attribution without installing it."""
        try:
            archive = context_manager.download_archive(request.url)
            files = context_install._archive_bytes(archive)
            names = [name for name, _ in files[:80]]
            prompt = (
                "Draft a concise Markdown PROVENANCE.md for a context archive. "
                "State that the source was downloaded from the URL, list the archive files, "
                "and leave licence/author claims as TODO unless evidenced by filenames. "
                f"URL: {request.url}\nFiles:\n" + "\n".join(names)
            )
            model = state["backend"] or llm.build_llm(config.model_overrides(state["overrides"]))
            provenance = llm.invoke(model, prompt)
        except (context_manager.ContextManagerError, context_install.ContextInstallError) as error:
            raise _error(400, str(error)) from error
        except llm.LLMUnavailable as error:
            raise _model_failure(error)
        return schemas.ContextProvenanceSchema(url=request.url, provenance=provenance)

    @app.post(
        "/api/context/install-url",
        response_model=schemas.ContextInstallSchema,
        tags=["settings"],
    )
    def install_context_url(request: schemas.ContextUrlRequest):
        """Install a context archive fetched from HTTPS, using supplied provenance."""
        try:
            archive = context_manager.download_archive(request.url)
            provenance = request.provenance.encode("utf-8")
            installed = context_install.install(archive, provenance, config.USER_CONTEXT_DIR_PATH)
        except (context_manager.ContextManagerError, context_install.ContextInstallError) as error:
            raise _error(400, str(error)) from error
        return schemas.ContextInstallSchema(installed=installed, provenance="data/context/<context>.PROVENANCE.md")

    @app.get("/api/context/installed", response_model=list[schemas.InstalledContextSchema], tags=["settings"])
    def installed_contexts():
        root = config.USER_CONTEXT_DIR_PATH
        result = []
        srd_path = config.CONTEXT_DIR_PATH / "srd"
        result.append(schemas.InstalledContextSchema(
            name="System Reference Document 5.2.1", key="srd",
            provenance_url="/api/context/provenance/srd" if (srd_path / "PROVENANCE.md").is_file() else None,
        ))
        if not root.is_dir():
            return result
        for path in sorted(root.iterdir()):
            if path.name.startswith(".") or path.name.endswith(".PROVENANCE.md"):
                continue
            if not path.is_dir() and not path.is_file():
                continue
            source_key = "ionas-politis" if path.name in {"DnD-Character-Sheet-Helper", "DnD-Vault-Companion-main"} else path.name
            display_name = "Vault Companion" if source_key == "ionas-politis" else ("Spell notes" if path.name == "spells.md" else path.name)
            provenance = (path / "PROVENANCE.md") if path.name == "srd" else root / f"{path.name}.PROVENANCE.md"
            result.append(schemas.InstalledContextSchema(
                name=display_name, key=source_key,
                provenance_url=f"/api/context/provenance/{source_key}" if provenance.is_file() else None,
            ))
        class_context = root / "classes"
        if class_context.is_dir():
            result.append(schemas.InstalledContextSchema(
                name="Class context", key="classes", provenance_url=None,
            ))
        return result

    @app.delete(
        "/api/context/{source}",
        response_model=schemas.ContextActionSchema,
        tags=["settings"],
    )
    def delete_context(source: str):
        try:
            context_manager.delete(
                source,
                config.CONTEXT_DIR_PATH if source == "srd" else config.USER_CONTEXT_DIR_PATH,
            )
        except context_manager.ContextManagerError as error:
            raise _error(404, str(error)) from error
        if source == "ionas-politis":
            try:
                indexing.remove_source_rows(source)
            except Exception:
                logging.warning("Could not remove deleted context rows from the index.", exc_info=True)
        return schemas.ContextActionSchema(source=source, status="deleted")

    @app.post(
        "/api/context/srd/update",
        response_model=schemas.ContextActionSchema,
        tags=["settings"],
    )
    def update_srd():
        try:
            context_manager.update_srd(config.CONTEXT_DIR_PATH)
        except context_manager.ContextManagerError as error:
            raise _error(502, str(error)) from error
        return schemas.ContextActionSchema(source="srd", status="updated")

    # --- generation ---

    @app.post(
        "/api/scenario", response_model=schemas.GenerationSchema, tags=["generation"]
    )
    def post_scenario(
        request: schemas.ScenarioRequest, character: str | None = Query(default=None)
    ):
        """Generate book loadouts for a scenario.

        Long-running: the model call dominates (tens of seconds). A client should show a
        progress state rather than assume a fast reply.
        """
        svc = service_for(character)
        try:
            generation = svc.scenario(request.scenario)
        except service.NoEligibleSpells as e:
            raise _error(422, str(e))
        except service.CharacterNotLoaded as e:
            raise _error(409, str(e))
        except (llm.EmptyCompletion, llm.LLMUnavailable) as e:
            raise _model_failure(e)
        except ValueError as e:
            raise _error(400, str(e))
        return schemas.GenerationSchema.from_generation(generation)

    @app.post("/api/ask", response_model=schemas.GenerationSchema, tags=["generation"])
    def post_ask(
        request: schemas.AskRequest,
        scenario: str = Query(description="The scenario the question refines."),
        character: str | None = Query(default=None),
    ):
        """Answer a follow-up about a previous scenario's books.

        Takes the scenario rather than a session id, because the cache already keys on
        the scenario - so this works after a server restart with no session state.
        """
        svc = service_for(character)
        previous = svc.find_cached(scenario)
        if previous is None:
            raise _error(
                404, "No books are cached for that scenario; generate it first."
            )
        try:
            return schemas.GenerationSchema.from_generation(
                svc.refine(request.question, previous, thread_id=request.thread_id)
            )
        except (llm.EmptyCompletion, llm.LLMUnavailable) as e:
            raise _model_failure(e)
        except ValueError as e:
            raise _error(400, str(e))

    # --- streaming (websocket) ---

    # The one shape a ws request takes. Modelled on the two request bodies the HTTP routes
    # already take, with `op` naming which one this is - so a socket can carry a scenario, a
    # refinement, a rules question or a selection explanation without four endpoints.
    #
    #   {"op": "scenario", "scenario": "...", "character": "lois"}
    #   {"op": "refine", "question": "...", "scenario": "...", "thread_id": "..."}
    #   {"op": "character", "question": "...", "character": "lois"}
    #   {"op": "rules", "question": "...", "thread_id": "..."}
    #   {"op": "selection", "selected_text": "...", "context": "...", "document": [...]}

    def _stream_sync(op: str, request: dict, emit, on_token):
        """Run one operation, returning the wire payload. Blocking; runs off the loop.

        Kept as a plain function so the work is testable without a socket, and so the
        conversion to the schema - the one thing the HTTP routes already do - happens in
        exactly one place per type rather than in a dict comprehension here.
        """
        svc = service_for(request.get("character"))
        thread_id = request.get("thread_id")

        if op == "scenario":
            generation = svc.scenario(
                request["scenario"], progress=emit, on_token=on_token
            )
            return schemas.GenerationSchema.from_generation(generation).model_dump()

        if op == "refine":
            previous = svc.find_cached(request["scenario"])
            if previous is None:
                raise _error(
                    404, "No books are cached for that scenario; generate it first."
                )
            generation = svc.refine(
                request["question"],
                previous,
                progress=emit,
                thread_id=thread_id,
                on_token=on_token,
            )
            return schemas.GenerationSchema.from_generation(generation).model_dump()

        if op == "character":
            answer = svc.ask_character(
                request["question"],
                progress=emit,
                thread_id=thread_id,
                on_token=on_token,
            )
            return schemas.AnswerSchema.from_answer(answer).model_dump()

        if op == "rules":
            answer = svc.ask_rules(
                request["question"],
                progress=emit,
                thread_id=thread_id,
                on_token=on_token,
            )
            return schemas.AnswerSchema.from_answer(answer).model_dump()

        if op == "selection":
            answer = svc.ask_rules_contextual(
                request["selected_text"],
                context=request.get("context") or "",
                attachments=request.get("document"),
                progress=emit,
                thread_id=thread_id,
                on_token=on_token,
            )
            return schemas.AnswerSchema.from_answer(answer).model_dump()

        raise _error(400, f"Unknown streaming operation '{op}'.")

    @app.websocket("/api/stream")
    async def stream(websocket: WebSocket):
        """Run long operations, reporting their stages as they happen.

        A message is a request, not a connection: the socket stays open for the panel that
        opened it, so a follow-up reuses it and its frames keep their order with the answer
        before them. Each request gets exactly one ``result`` or one ``error``, and both are
        terminal for that request alone - the socket stays open afterwards.

        **Requests run concurrently and are told apart by their ``id``.** One socket is
        shared by every panel in the app, so a recommendation and a rules question can be in
        flight at once - which is what makes switching tabs not cancel the work. Echoing the
        caller's ``id`` is the only way each panel can tell its own frames from the other's.

        The status codes are the HTTP ones, produced by the same ``_status_for`` the routes
        use, so a client's error handling does not depend on which transport a request took.
        """
        await websocket.accept()
        # One socket, many writers: every operation's frames go through this lock so two
        # concurrent runs cannot interleave halfway through a JSON document.
        lock = anyio.Lock()

        async def send(event) -> None:
            async with lock:
                await websocket.send_json(event.as_dict())

        async def run(op: str, ident: str | None, message: dict) -> None:
            await send(streaming.start(op, ident))

            def work(emit, emit_token, op=op, message=message):
                # The failure is caught *inside* the worker rather than around
                # ``with_progress``: a raising worker tears down the task group, and anyio
                # reports that as a ``BaseExceptionGroup`` - so ``except HTTPException``
                # outside it never matches and every typed failure arrived as a 500. Handing
                # the exception back as a value keeps the group clean and the mapping exact.
                try:
                    return True, _stream_sync(op, message, emit, emit_token)
                except Exception as e:  # noqa: BLE001 - reported, not swallowed
                    return False, e

            ok, value = await streaming.with_progress(send, work, id=ident)
            if ok:
                await send(streaming.result(op, value, ident))
                return

            if isinstance(value, HTTPException):
                await send(
                    streaming.error(op, value.status_code, str(value.detail), ident)
                )
                return
            mapped = _status_for(value)
            if mapped is None:
                logging.exception("Streaming operation failed", exc_info=value)
                mapped = (500, "The server failed to complete that request.")
            await send(streaming.error(op, mapped[0], mapped[1], ident))

        try:
            async with anyio.create_task_group() as group:

                async def receive_loop() -> None:
                    # The socket's only job is to keep reading requests; each one runs in its
                    # own task so a long generation does not block the next question.
                    try:
                        while True:
                            message = await websocket.receive_json()
                            group.start_soon(
                                run, str(message.get("op")), message.get("id"), message
                            )
                    except WebSocketDisconnect:
                        # A closed tab is how a panel says "I am done". Cancelling the group
                        # is what stops everything in flight - nobody is left to read it.
                        group.cancel_scope.cancel()

                group.start_soon(receive_loop)
        except Exception:  # noqa: BLE001 - log the loop breaking, not a peer leaving
            logging.exception("Streaming socket closed unexpectedly")

    @app.get(
        "/api/cached",
        response_model=schemas.GenerationSchema | None,
        tags=["generation"],
    )
    def get_cached(
        scenario: str = Query(...), character: str | None = Query(default=None)
    ):
        """The stored run for a scenario, or null. Lets a client avoid a duplicate run."""
        svc = service_for(character)
        generation = svc.find_cached(scenario)
        return (
            schemas.GenerationSchema.from_generation(generation) if generation else None
        )

    # --- history and reading ---

    @app.get("/api/history", response_model=list[schemas.RunSummary], tags=["history"])
    def get_history(character: str | None = Query(default=None)):
        """Every stored run, newest first. Runs, not books: a book is ambiguous alone.

        A run is identified by an opaque ``id``, never by its directory: a browser
        cannot use a server path, and publishing the cache layout is a leak with no
        upside. ``replay`` also still accepts a scenario fragment, so a caller can skip
        the listing when it already knows which scenario it wants.
        """
        svc = service_for(character)
        return [
            schemas.RunSummary(
                id=_run_id(run["directory"]),
                scenario=run["scenario"],
                character=run.get("character"),
                level=run.get("level"),
                created_at=run.get("created_at"),
                model=run.get("model"),
                book_count=run.get("book_count", 0),
                book_names=[n for n in run.get("book_names", []) if n],
                timings=schemas.TimingsSchema(
                    phases=(run.get("timings") or {}).get("phases") or {},
                    total_seconds=(run.get("timings") or {}).get("total_seconds"),
                ),
            )
            for run in svc.history()
        ]

    @app.get(
        "/api/runs/{reference:path}",
        response_model=schemas.RunBooksSchema,
        tags=["history"],
    )
    def get_run(reference: str, character: str | None = Query(default=None)):
        """Reopen a stored run by opaque id, scenario hash, directory or text fragment.

        Before this, the only way back into a result was a cache path on disk, which a
        browser cannot use.
        """
        svc = service_for(character)
        resolved = _resolve_run(svc, reference)
        try:
            generation = svc.replay(resolved)
        except OSError as e:
            raise _error(500, f"Could not read the cache: {e}")
        if generation is None:
            raise _error(404, f"No cached run matched '{reference}'.")

        directory = cache_store.find_run_dir(resolved, svc.cache_dir)
        stored = cache_store.load_run(directory) if directory else {}
        return schemas.RunBooksSchema(
            scenario=generation.scenario,
            created_at=(stored.get("run") or {}).get("created_at"),
            run_id=generation.run_id,
            preamble=generation.preamble,
            pairings=generation.pairings,
            books=[
                schemas.BookSchema(
                    index=b.index,
                    name=b.name,
                    text=b.text,
                    picks=b.picks or {},
                    cache_path=b.cache_path,
                    rating=b.rating,
                )
                for b in generation.books
            ],
        )

    @app.post(
        "/api/runs/{reference:path}/rate",
        response_model=list[schemas.BookSchema],
        tags=["history"],
    )
    def post_rate(
        reference: str,
        request: schemas.RateRequest,
        character: str | None = Query(default=None),
    ):
        """Record an outcome rating for one book, or every book in the run.

        A rating belongs to a book *slot*, so re-generating a scenario carries it
        forward. This is the data the project exists to collect: it records what was
        asked, what was suggested and how it actually went.
        """
        svc = service_for(character)
        generation = svc.replay(_resolve_run(svc, reference))
        if generation is None:
            raise _error(404, f"No cached run matched '{reference}'.")

        targets = _select_books(generation.books, request.book)
        if not targets:
            available = ", ".join(b.name for b in generation.books)
            raise _error(
                404, f"No book matched '{request.book}'. Available: {available}."
            )

        rated = []
        for book in targets:
            if not book.cache_path:
                continue
            try:
                entry = cache_store.rate(
                    book.cache_path,
                    score=request.score,
                    notes=request.notes,
                    outcome=request.outcome,
                )
            except OSError as e:
                raise _error(500, f"Could not write the rating: {e}")
            output = entry.get("output") or {}
            rated.append(
                schemas.BookSchema(
                    index=output.get("book_index", book.index),
                    name=output.get("book_name", book.name),
                    text=output.get("text", book.text),
                    picks=output.get("picks") or {},
                    cache_path=book.cache_path,
                    rating=entry.get("rating"),
                )
            )
        return rated

    # --- conversations ---

    @app.get(
        "/api/conversations",
        response_model=list[schemas.ConversationSummary],
        tags=["conversations"],
    )
    def get_conversations(
        kind: str | None = Query(default=None),
        character: str | None = Query(default=None),
    ):
        """Every stored ask/chat conversation, newest first.

        A conversation is a *thread*: the questions asked and the answers given, in order.
        Listed rather than the individual answers because a follow-up is only meaningful
        beside the question it followed - "and a grapple?" is not a question on its own.

        ``kind`` filters to one surface: ``rules`` (``/?``), ``character`` (``/c``),
        ``selection`` (the contextual menu) or ``refine`` (``/ask``).
        """
        svc = service_for(character)
        return [
            schemas.ConversationSummary.from_conversation(conversation)
            for conversation in svc.conversations(kind=kind)
        ]

    @app.get(
        "/api/conversations/{reference:path}",
        response_model=schemas.ConversationSchema,
        tags=["conversations"],
    )
    def get_conversation(
        reference: str,
        kind: str | None = Query(default=None),
        character: str | None = Query(default=None),
    ):
        """One stored conversation, every turn in order.

        ``reference`` is the thread's id, or a fragment of its opening question - so a
        caller that already knows what it wants can skip the listing.
        """
        svc = service_for(character)
        conversation = svc.conversation(reference, kind=kind)
        if conversation is None:
            raise _error(404, f"No stored conversation matched '{reference}'.")
        return schemas.ConversationSchema.from_conversation(conversation)

    # --- questions ---

    @app.get(
        "/api/character/ask", response_model=schemas.AnswerSchema, tags=["character"]
    )
    def get_character_answer(
        question: str = Query(min_length=1),
        thread_id: str | None = Query(default=None),
        character: str | None = Query(default=None),
    ):
        """Ask about the character: the ``/c`` command.

        A sheet fact (``/c perception``) is answered exactly from the YAML with no model
        call, so it is instant and cannot be wrong. ``source`` says which happened.

        ``thread_id`` continues a stored conversation, so a follow-up is read in context.
        The answer carries the thread's id back, which is what a client passes next.
        """
        svc = service_for(character)
        try:
            return schemas.AnswerSchema.from_answer(
                svc.ask_character(question, thread_id=thread_id)
            )
        except service.CharacterNotLoaded as e:
            raise _error(409, str(e))
        except (llm.EmptyCompletion, llm.LLMUnavailable) as e:
            raise _model_failure(e)
        except ValueError as e:
            raise _error(400, str(e))

    @app.get("/api/rules", response_model=schemas.AnswerSchema, tags=["rules"])
    def get_rules_answer(
        question: str = Query(min_length=1),
        thread_id: str | None = Query(default=None),
        character: str | None = Query(default=None),
    ):
        """Ask a rules question: the ``/?`` command, grounded in the 2024 SRD.

        A 404 here means the SRD genuinely has no rule for the question - rests, the
        Rules Glossary and most conditions are not in it. That is reported rather than
        answered from the model's memory, which is how 2014 numbers leak into 2024
        answers.

        ``thread_id`` continues a stored conversation, so a follow-up is read in context.
        """
        svc = service_for(character)
        try:
            return schemas.AnswerSchema.from_answer(
                svc.ask_rules(question, thread_id=thread_id)
            )
        except rules.RulesUnavailable as e:
            raise _error(404, str(e))
        except (llm.EmptyCompletion, llm.LLMUnavailable) as e:
            raise _model_failure(e)
        except ValueError as e:
            raise _error(400, str(e))

    @app.get(
        "/api/rules/contextual", response_model=schemas.AnswerSchema, tags=["rules"]
    )
    def get_rules_contextual(
        selected_text: str = Query(
            min_length=1, description="Text selected from the book prose"
        ),
        context: str | None = Query(
            default=None, description="The sentence the selection came from"
        ),
        document: list[str] | None = Query(
            default=None, description="A document attached to the selection, repeatable"
        ),
        thread_id: str | None = Query(default=None),
        character: str | None = Query(default=None),
    ):
        """Explain a phrase selected from a book's prose, grounded in the 2024 SRD.

        Three retrieval paths are tried in falling order of precision - a heading naming the
        selection, a heading naming its subject, and finally the selection's own words - so
        a fragment like "2 beams" is answered from the "Cantrip Upgrade" rule it came from
        rather than being refused for lacking a heading of its own. ``source`` says which
        path ran; ``rules`` is a quotation and ``rules-inferred`` is not.

        ``context`` is the sentence around the selection, and it reaches the prompt only.
        A fragment is ambiguous in the way its sentence resolves ("2 beams" could be any
        spell), but the selection is what was asked about, so the sentence never steers
        retrieval.

        ``document`` attaches a named rule - a spell or an invocation - to the selection, and
        may be repeated. This is what makes a book's sentence answerable: "Repelling Blast
        misses, so Thorn Whip pulls it" names two spells, and no retrieval over the
        *selection* can turn those names into their rules, because their descriptions are
        written in different words. Pass none and the mentions in the selection are resolved
        automatically; a selection whose documents cover it is answered from them even when
        the SRD has no rule of its own for the sentence.

        A 404 here means the SRD does not discuss the selection at all - a monster ability
        it does not carry, or a term like "flanking" that appears nowhere in 2024. That is
        reported rather than answered from the model's memory, which is how 2014 numbers
        leak into 2024 answers.
        """
        svc = service_for(character)
        try:
            return schemas.AnswerSchema.from_answer(
                svc.ask_rules_contextual(
                    selected_text,
                    context=context or "",
                    attachments=document,
                    thread_id=thread_id,
                )
            )
        except rules.RulesUnavailable as e:
            raise _error(404, str(e))
        except (llm.EmptyCompletion, llm.LLMUnavailable) as e:
            raise _model_failure(e)
        except ValueError as e:
            raise _error(400, str(e))

    @app.get("/api/spell", response_model=schemas.SpellSchema, tags=["rules"])
    def get_spell(
        name: str = Query(min_length=1, description="Spell name, e.g. Fireball"),
        character: str | None = Query(default=None),
    ):
        """One spell's own text, quoted from a vendored file.

        Deterministic - no model is involved, so this cannot hallucinate a damage die. The
        SRD is tried first and the retrieval corpus second, because the SRD carries only
        339 of the corpus's 544 spells and the missing ones include cantrips the app
        recommends. A 404 therefore means neither source has it, which is a real miss
        rather than a branding difference.

        ``scaling`` is the one field that is *about* the loaded character rather than about
        the spell: "2 beams (L5)" for a level 5 Warlock's Eldritch Blast. It is read out of
        the spell's own text, so it is still a rule and not a guess - but it is this app's
        reading of the rule applied to a sheet, which is why it is a field of its own.
        """
        spell = rules.find_spell(name)
        if spell is None:
            raise _error(
                404,
                f"No spell named '{name}' is in the 2024 SRD or the spell corpus. "
                "Check the spelling - the corpus uses the name as published, so "
                '"Tenser\'s Floating Disk" rather than "Floating Disk".',
            )
        return schemas.SpellSchema(
            **spellstats.attach(spell),
            scaling=_scaling_for(service_for, character, spell),
        )

    @app.get("/api/invocation", response_model=schemas.SpellSchema, tags=["rules"])
    def get_invocation(
        name: str = Query(
            min_length=1, description="Invocation name, e.g. Agonizing Blast"
        ),
        character: str | None = Query(default=None),
    ):
        """One Eldritch Invocation's rules, read from our own class context.

        A separate endpoint from ``/api/spell`` because an invocation is not a spell: the
        2024 SRD does not publish them at all, so the text comes from
        ``context/classes/warlock/`` and the response's ``source`` says so. Folding them
        into the spell lookup would make a class feature look like an SRD quote.

        The response shape is the same as a spell's, because the card that renders it is
        the same card - and that includes ``stats``, which comes back null here. An
        invocation has no Casting Time, Range or Duration, and the shared card must not
        offer it a strip of empty tiles implying it does.

        ``scaling`` is null for the same reason: an invocation's effect is not a value that
        changes with level, and the one that does - Eldritch Spear's range - states it as a
        formula over the Warlock's level rather than as a table.
        """
        invocation = rules.find_invocation(name)
        if invocation is None:
            raise _error(
                404,
                f"No Eldritch Invocation named '{name}' is in the class context. "
                "Check the spelling - the context uses the name as published, so "
                '"Agonizing Blast" rather than "Agonizing".',
            )
        return schemas.SpellSchema(
            **spellstats.attach(invocation),
            scaling=_scaling_for(service_for, character, invocation),
        )

    @app.get("/api/spells", response_model=list[str], tags=["rules"])
    def spell_names():
        """Every name the front end may link, for turning prose into links.

        Sent from the server rather than hard-coded in the front end so there is one
        authority on which names exist: a spell added to the corpus or the SRD should
        become linkable without editing the UI.

        This is the union of the corpus and the SRD, not the corpus alone. The SRD has 22
        spells the corpus does not - the 2024 generic renames of the 2014 branded ones,
        "Hideous Laughter" for "Tasha's Hideous Laughter" - and a model writing 2024 prose
        may use either name.

        Eldritch Invocations are included even though they are not spells, because the
        books name them in the same prose ("Agonizing Blast on Eldritch Blast") and a
        mention that does not link is the same defect either way. The front end resolves
        each name against ``/api/spell`` and falls back to ``/api/invocation``, so the
        list does not need to say which is which.
        """
        return sorted(set(rules.linkable_spell_names()) | set(rules.invocation_names()))

    @app.get("/api/sheet-keys", response_model=list[str], tags=["character"])
    def sheet_keys():
        """Every value ``/c`` can look up, for autocomplete and a help panel."""
        from backend.libs import lookup

        return lookup.sheet_keys()

    # --- index search ---

    @app.get("/api/search", response_model=schemas.SearchResultSchema, tags=["search"])
    def get_search(
        query: str = Query(
            default="", description="Text to search for. May be empty in text mode."
        ),
        mode: str = Query(
            default="vector",
            description="vector (similarity), text (substring), or hybrid",
        ),
        limit: int = Query(default=search.DEFAULT_LIMIT, ge=1, le=search.MAX_LIMIT),
        offset: int = Query(default=0, ge=0),
        class_name: list[str] | None = Query(
            default=None, alias="class", description="Class list to require, repeatable"
        ),
        school: str | None = Query(default=None),
        level_min: int | None = Query(default=None, ge=0, le=9),
        level_max: int | None = Query(default=None, ge=0, le=9),
        ritual: bool | None = Query(default=None),
        spells_only: bool = Query(default=True),
        doc_type: str | None = Query(
            default=None,
            description=(
                "all, spell, item, srd or ionas-politis. An explicit "
                "value wins over spells_only; omit it to leave the "
                "choice to spells_only"
            ),
        ),
        all_terms: bool = Query(
            default=True, description="Text mode: require every word, not just one"
        ),
    ):
        """Search the vector index directly, for inspection and testing.

        This is the diagnostic surface, not the recommender: it can return a spell the
        character could never pick, on purpose. ``retrieval`` answers "what is legal for
        this character"; this answers "what is in the index, and what does a query bring
        back", which is how a missing recommendation gets explained.

        Three modes, because they fail differently:

        * ``vector`` - a similarity search, i.e. what the recommender itself does. Needs
          text to embed; ``distance`` is Chroma's, lower being closer.
        * ``text`` - a substring scan over the chunk bodies, which is the only mode that
          can answer "which chunks mention X". Accepts an empty query to list everything
          the filters admit.
        * ``hybrid`` - the vector candidates re-ordered so hits containing the query's
          words come first. A ranking aid, not a retrieval algorithm: it cannot find a
          spell the embedding did not return.

        ``class`` is repeatable and matches any of the named classes. It is applied as an
        ``$or`` over the exact class-list strings the index stores, because the field is
        one comma-joined value and Chroma's ``$contains`` does not match inside it - see
        ``search._class_clause``.

        ``doc_type`` narrows to one kind of indexed text: ``all``, ``spell``, ``item``,
        ``srd`` or ``ionas-politis``. **An explicit value wins outright**, so ``doc_type=all``
        returns the whole collection including the rulebooks and the magic items - which is
        what a caller asking about a *rule* needs. Omitting it leaves the choice to
        ``spells_only``, whose default gives the recommender's view. The two are not
        combined: ``doc_type=all`` with the default ``spells_only=true`` used to resolve to
        spells only, so the value that reads as "everything" returned the narrowest set and
        silently defeated a rules search.

        A 400 means the request cannot work (an unknown mode, an inverted level range, a
        vector search with nothing to embed); an empty result is a normal answer.
        """
        try:
            result = search.search(
                get_db(),
                query,
                mode=mode,
                limit=limit,
                offset=offset,
                classes=class_name or (),
                school=school,
                level_min=level_min,
                level_max=level_max,
                ritual=ritual,
                spells_only=spells_only,
                all_terms=all_terms,
                doc_type=doc_type,
            )
        except ValueError as e:
            raise _error(400, str(e))
        except (llm.EmptyCompletion, llm.LLMUnavailable) as e:
            raise _model_failure(e)
        return schemas.SearchResultSchema.from_result(result)

    @app.get(
        "/api/search/facets",
        response_model=schemas.SearchFacetsResponse,
        tags=["search"],
    )
    def get_search_facets():
        """Every class, school and level the index actually holds, with counts.

        Sent from the server rather than hard-coded in the front end so the filter values
        cannot drift from the corpus: a class added to the index becomes filterable with no
        UI edit, and a value that exists nowhere is never offered.
        """
        found = search.facets(get_db())
        return schemas.SearchFacetsResponse(
            index_version=config.INDEX_VERSION,
            facets=schemas.SearchFacetsSchema(
                classes=[
                    schemas.SearchFacetSchema(value=f.value, count=f.count)
                    for f in found.classes
                ],
                schools=[
                    schemas.SearchFacetSchema(value=f.value, count=f.count)
                    for f in found.schools
                ],
                levels=[
                    schemas.SearchLevelFacetSchema(
                        level=f.level, label=f.label, count=f.count
                    )
                    for f in found.levels
                ],
                rituals=found.rituals,
                spells=found.spells,
                chunks=found.chunks,
                doc_types=[
                    schemas.SearchFacetSchema(value=f.value, count=f.count)
                    for f in found.doc_types
                ],
            ),
        )

    # --- browsing the vendored SRD ---

    @app.get("/api/srd", response_model=list[schemas.SrdDocumentSchema], tags=["rules"])
    def srd_documents():
        """Every vendored SRD file, with its headings nested.

        The table of contents for the Rules screen. Sent whole rather than per file because
        it is small - seven files, ~1280 headings, no text - and a client that had to ask
        seven times to draw one list would show it filling in.

        ``PROVENANCE.md`` is excluded by ``rules.source_files``: it is the CC-BY-4.0
        attribution, not SRD text, and listing it would offer licence boilerplate as a
        rule.
        """
        return [schemas.SrdDocumentSchema.from_document(d) for d in srd.documents()]

    @app.get("/api/srd/{name}", response_model=schemas.SrdSectionSchema, tags=["rules"])
    def srd_section(
        name: str,
        slug: str | None = Query(
            default=None, description="Heading anchor; omit for the whole file"
        ),
    ):
        """One section of one vendored SRD file, as renderable Markdown.

        Deterministic, like ``/api/spell``: the text is read from the file, so this cannot
        paraphrase a rule. HTML tables are converted to Markdown pipe tables on the way out
        - the numbers in a table *are* the rule, and ``### Cover``'s prose only says "as
        detailed in the Cover table".

        Omitting ``slug`` returns the whole document under its own title, which is what a
        click on the file name asks for. A 404 means the file or the heading does not
        exist, which is a real miss: the anchors are derived from the vendored text, so a
        stale link means the corpus changed.
        """
        try:
            if slug:
                return schemas.SrdSectionSchema.from_section(srd.section(name, slug))
            found = srd.document(name)
            return schemas.SrdSectionSchema(
                document=found.name,
                title=found.title,
                heading=found.title,
                slug="",
                path=found.path,
                text=srd.text(name),
            )
        except rules.RulesUnavailable as e:
            raise _error(404, str(e))

    # --- our own class context ---

    @app.get("/api/context/provenance/{source}", response_class=PlainTextResponse,
              tags=["settings"])
    def context_provenance(source: str):
        if source == "srd":
            path = config.CONTEXT_DIR_PATH / "srd" / "PROVENANCE.md"
        else:
            # Installed archives use their top-level directory name for the adjacent
            # provenance filename. Keep the URL to one filename component so it cannot
            # escape the context directory.
            if source == "ionas-politis":
                candidates = ("DnD-Vault-Companion-main.PROVENANCE.md", "DnD-Character-Sheet-Helper.PROVENANCE.md")
                path = next((config.USER_CONTEXT_DIR_PATH / name for name in candidates if (config.USER_CONTEXT_DIR_PATH / name).is_file()), config.USER_CONTEXT_DIR_PATH / candidates[0])
            else:
                if not source or source in {".", ".."} or "/" in source or "\\" in source:
                    raise _error(404, "No provenance file is available for this context.")
                path = config.USER_CONTEXT_DIR_PATH / f"{source}.PROVENANCE.md"
        if not path.is_file():
            raise _error(404, "No provenance file is available for this context.")
        return path.read_text(encoding="utf-8")

    @app.get(
        "/api/class-context",
        response_model=list[schemas.ClassContextFileSchema],
        tags=["rules"],
    )
    def class_context_files():
        """Every class context file, class-wide rules first, then pacts, then patrons.

        These are the files spliced into a prompt as ``=== CHARACTER CONTEXT ===``, and
        they are listed so a reader can see what the answer was given. They are *not* SRD
        text: they are our own summary of a class, and the response says so through
        ``source``.

        Derived from the directory rather than listed in code, so a class added to
        ``context/classes/`` appears here without an edit - and a file that does not exist
        is never offered as a link.
        """
        return [
            schemas.ClassContextFileSchema(**found)
            for found in rules.class_context_index()
        ]

    @app.get(
        "/api/class-context/{path:path}",
        response_model=schemas.ClassContextSchema,
        tags=["rules"],
    )
    def class_context_file(path: str):
        """One class context file, as renderable Markdown.

        Deterministic, like ``/api/srd/{name}``: the text is read from the file, so this
        cannot paraphrase. A 404 means the file is not there, which is a real miss - the
        list above is derived from the same directory, so a stale link means the file was
        removed.

        The path is checked rather than trusted, because it arrives from a URL: anything
        resolving outside ``context/classes`` is refused, so this cannot be turned into a
        reader for the rest of the machine.
        """
        try:
            return schemas.ClassContextSchema.from_document(
                rules.class_context_document(path)
            )
        except rules.RulesUnavailable as e:
            raise _error(404, str(e))

    # --- the optional second rulebook ---

    @app.get("/api/ionas", response_model=list[schemas.IonasFileSchema], tags=["rules"])
    def ionas_files():
        """Every file of the optional rulebook, or an empty list when it is not installed.

        **Empty is a normal answer, not an error.** This source is a third-party plugin's
        JSON that most checkouts will not have, so a 404 would make "you do not have this"
        look like a fault and force every client to treat an expected absence as a failure.
        The client renders nothing for an empty list.

        Derived from the directory rather than listed in code, for the same reason the class
        context list is: a file added to the source appears here without an edit.
        """
        return [schemas.IonasFileSchema(**found) for found in ionas.files()]

    @app.get(
        "/api/ionas/{name}", response_model=schemas.IonasSectionSchema, tags=["rules"]
    )
    def ionas_rule(name: str):
        """One rule from the optional rulebook, quoted, by name.

        Deterministic, like ``/api/spell``: the text is read from the JSON and repaired for
        the scan's artifacts, but never paraphrased. A 404 means no rule of that name is in
        the installed source, which is a real miss - including when the source is not there
        at all, since the list above is derived from the same directory.
        """
        if not ionas.available():
            raise _error(
                404,
                "The optional rulebook source is not installed. It is read from "
                f"'{config.IONAS_DIR}' when present.",
            )
        found = ionas.lookup(name)
        if found is None:
            raise _error(
                404, f"No rule named '{name}' in the optional rulebook source."
            )
        return schemas.IonasSectionSchema(**found)

    # --- licensing ---

    @app.get(
        "/api/licensing",
        response_model=list[schemas.LicenceSourceSchema],
        tags=["meta"],
    )
    def licensing_sources():
        """Every third-party source this app knows about, and the attribution it requires.

        Returned in full rather than filtered to what is installed, so a licensing screen
        can say "not installed" for the optional rulebook instead of silently omitting it.
        ``present`` is the field a client filters on when it only wants the obligations
        that actually apply.

        The SRD's notice is unconditional because its text is vendored into this
        repository and redistributed. The optional rulebook's is conditional because it is
        fetched and read in place, so a checkout without it owes nothing - and a notice for
        content that is not there would be a claim about a redistribution that never
        happened.
        """
        return [
            schemas.LicenceSourceSchema(**dataclasses.asdict(source))
            for source in licensing.sources()
        ]

    return app


def _select_books(books, reference: str | None):
    """Resolve a book reference the way the CLI does, so both behave identically."""
    if not reference:
        return list(books)
    needle = reference.strip().lower()
    if needle.isdigit():
        wanted = int(needle)
        return [b for b in books if b.index == wanted]
    exact = [b for b in books if b.name.lower() == needle]
    if exact:
        return exact
    return [b for b in books if needle in b.name.lower()]


app = None


def get_app() -> FastAPI:
    """The module-level app, built on first use.

    Deferred so importing this module never loads the vector index - a test that only
    wants the schemas should not pay for an index build, and ``uvicorn --reload``
    restarts would otherwise rebuild it on every edit.
    """
    global app
    if app is None:
        app = create_app()
    return app
