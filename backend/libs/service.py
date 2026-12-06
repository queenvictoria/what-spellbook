"""The application layer: one object that performs a recommendation.

This is the seam between "how we talk to the user" and "how a book gets built". The
CLI drives it today; an HTTP handler could drive the same methods tomorrow without
touching retrieval, prompting or caching.

It owns no presentation: it returns dataclasses and raises typed errors, and never
prints, prompts or exits. Anything a caller might want to render (the answer, the
per-book breakdown, the legality warnings, whether the cache was used) is on the
returned value.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import (
    cache,
    characters,
    config,
    conversations,
    llm,
    lookup,
    prompts,
    retrieval,
    rules,
    spellstats,
    spells,
)


def _diagnostic_preview(value: object) -> object:
    """Keep prompt diagnostics useful without logging complete rules or user context."""
    if isinstance(value, str):
        return {"preview": value[:100], "length": len(value)}
    if isinstance(value, dict):
        return {str(key): _diagnostic_preview(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_diagnostic_preview(item) for item in value]
    return value


def _log_rules_diagnostic(event: str, **details: object) -> None:
    # Keep identifiers and model metadata directly searchable; only prompt/context payloads
    # need truncating because they contain the full rules text and user-provided material.
    logged = dict(details)
    for key in ("context", "prompt"):
        if key in logged:
            logged[key] = _diagnostic_preview(logged[key])
    logging.info(json.dumps({"event": event, **logged}, ensure_ascii=False))


@dataclass
class Book:
    """One generated Book of Shadows loadout."""

    index: int
    name: str
    text: str
    picks: dict[str, list[str]] = field(default_factory=dict)
    cache_path: str | None = None
    rating: dict | None = None

    @classmethod
    def from_cache(cls, entry: dict) -> Book:
        output = entry.get("output") or {}
        return cls(
            index=output.get("book_index", 0),
            name=output.get("book_name", "Untitled"),
            text=output.get("text", ""),
            picks=output.get("picks") or {},
            cache_path=entry.get("_path"),
            rating=entry.get("rating"),
        )


@dataclass
class Generation:
    """The result of a recommendation, whether it was generated or replayed.

    ``from_cache`` is what a caller uses to tell the user why the answer was instant.
    """

    scenario: str
    answer: str
    books: list[Book] = field(default_factory=list)
    prompt: str = ""
    warnings: list[str] = field(default_factory=list)
    from_cache: bool = False
    model: str | None = None
    pool: dict = field(default_factory=dict)
    timings: dict = field(default_factory=dict)
    # The stored run's id, when there is one. A client needs it to rate a book: the
    # scenario text is not a reliable handle, because a run is keyed on the scenario
    # *and* the character, level and book count, so two runs can share a scenario.
    run_id: str | None = None
    # The conversation this answer belongs to, so a follow-up can be asked in context and
    # the exchange can be read back later. Null when there is no character to key it on.
    thread_id: str | None = None
    # Reasoning that applies to all the books, and the "which prepared spells pair with
    # each book" summary. Both are sections of the answer rather than of any one book, so
    # they are carried here instead of being left inside the last book's prose - which is
    # where the old format stranded the summary, making Book 3 recite Books 1 and 2.
    preamble: str = ""
    pairings: str = ""

    @property
    def summary(self) -> str:
        """One line describing what happened, for a progress display."""
        if self.from_cache:
            return f"Loaded {len(self.books)} book(s) from the cache"
        return f"Scribed {len(self.books)} book(s)"


class Timer:
    """Wall-clock stopwatch for the named phases of a run.

    Phases are recorded rather than merely totalled so a slow run can be attributed:
    retrieval embeds the scenario locally, prompting is pure CPU, and the model call is
    network-bound remote work. They fail independently and want different fixes.

    Every phase is recorded even when it raises, so a failed run still says how far it
    got and where it died.
    """

    def __init__(self, clock=time.perf_counter):
        self._clock = clock
        self.phases: dict[str, float] = {}
        self._started = self._clock()

    @contextmanager
    def phase(self, name: str):
        start = self._clock()
        try:
            yield
        finally:
            self.phases[name] = round(self._clock() - start, 3)

    def measured(self) -> dict:
        """The timing payload stored with the run."""
        total = round(self._clock() - self._started, 3)
        return {
            "phases": dict(self.phases),
            "total_seconds": total,
            "unaccounted_seconds": round(
                max(0.0, total - sum(self.phases.values())), 3
            ),
        }


class NoEligibleSpells(RuntimeError):
    """Raised when the character's rules allow no book picks at all."""


@dataclass
class Answer:
    """A reply to a question about the character or the rules.

    ``source`` says where the answer came from so the UI can be honest about it: a
    ``sheet`` lookup is exact and instant, ``model`` is the LLM reasoning over the sheet,
    ``rules`` is grounded in fetched 2024 SRD text, and ``rules-inferred`` is an answer
    interpreted from related SRD text when no heading names the question. Showing a model's
    guess as though it were a sheet value is the failure this distinction exists to
    prevent, and an interpretation wearing a quotation's badge is the same failure.
    """

    question: str
    answer: str
    source: str
    # The sheet field the answer was quoted from. Named ``field_name`` rather than
    # ``field`` because a dataclass attribute called ``field`` shadows the ``field()``
    # helper inside the class body, which breaks the next default_factory.
    field_name: str | None = None
    model_notice: str | None = None
    citations: list[str] = field(default_factory=list)
    from_cache: bool = False
    # The documents this answer was given, by name, in the order they were attached. A
    # reader needs to see *what the model actually read*: an answer that says the SRD does
    # not cover a spell reads very differently once it is clear the spell was never
    # attached, and that difference is invisible otherwise.
    attachments: list[str] = field(default_factory=list)
    # The conversation this answer belongs to, so a follow-up can be asked in context and
    # the exchange can be read back later. Null when there is no character to key it on.
    thread_id: str | None = None


# What the fast model may answer when the spell has no level-based change. Matched
# case-insensitively and only as a whole answer, so a note that merely contains the word
# is not thrown away.
_NO_SCALING = re.compile(r"^(?:none|n/?a|no change|nothing)\.?$", re.IGNORECASE)

# A note is rendered as a badge beside the spell's name, so a sentence would break the
# card. Anything longer than this is a model that ignored the instruction, and dropping it
# is better than printing a paragraph where a phrase belongs.
#
# The number is measured, not guessed. The two prose cantrips this path exists for answer
# in 45-106 characters ("extra 1d8 thunder damage on hit; movement damage 2d8"), because
# both have a two-part upgrade, while the sentence the cap is there to reject runs to 149
# ("At 5th level, the melee attack deals an extra 1d8 Thunder damage to the target on a
# hit, and the damage the target takes for moving increases to 2d8."). A cap of 60 - sized
# to the short example rather than to the answers - silently discarded every real reply and
# made Green-Flame Blade look like a spell that does not scale.
_MAX_NOTE = 120


def _clean_scaling(answer: str, level: int) -> str | None:
    """Normalise the fast model's reply into a note, or ``None`` if it is not one.

    The model is asked for a bare phrase, and this is what makes that instruction
    enforceable: a refusal, a sentence, or an answer that already carries its own level
    label is rejected rather than rendered. The level label is added here so every note
    reads the same way, whether it came from the file or from the model.
    """
    note = " ".join(str(answer).split()).strip().strip("*_`\"'")
    if not note or _NO_SCALING.match(note) or len(note) > _MAX_NOTE:
        return None
    # A trailing full stop is a sentence's punctuation, not part of a value.
    note = note.rstrip(".")
    if re.search(r"\(\s*L\d+\s*\)$", note, re.IGNORECASE):
        return note
    return f"{note} (L{level})"


def _document_names(documents) -> str:
    """``"Thorn Whip and Repelling Blast"`` - the attachment names, for a progress line."""
    names = [document["name"] for document in documents]
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + f" and {names[-1]}"


class CharacterNotLoaded(RuntimeError):
    """Raised when a character question is asked with no sheet loaded."""


class SpellbookService:
    """Builds book loadouts for one character against one vector index.

    Construct once per character/session; ``scenario()`` and ``refine()`` are the two
    entry points. The service is stateless between calls beyond the loaded sheet, so a
    future API can hold one per session and a test can hold one per case.
    """

    def __init__(self, vector_db, character: dict, *, db_version=None,
                 refresh=False, backend=None, fast_backend=None, context_dir=None,
                 cache_dir=None, books=None, overrides=None):
        self.db = vector_db
        self.character = character or {}
        self.character_text = characters.format_character(self.character)
        self.db_version = config.INDEX_VERSION if db_version is None else db_version
        self.refresh = refresh
        self.books = config.select_book_count() if books is None else books
        self.context_dir = context_dir or config.USER_CONTEXT_DIR_PATH
        self.cache_dir = cache_dir or config.CACHE_DIR_PATH
        # The model settings a client sent, resolved against the environment. Held rather than
        # passed to each call because a client is constructed here and then used by a dozen
        # methods - and because the *effective* map is needed again for the scaling cache's
        # model label, which would otherwise record the environment's model for an answer the
        # browser's model produced.
        self.model_env = config.model_overrides(overrides) if overrides else dict(os.environ)
        self.llm = backend if backend is not None else llm.build_llm(self.model_env)
        # A second client for the one-line questions, so a small model can answer them
        # without the reasoning model's latency. Built lazily: a session that never opens
        # a spell should not pay for a second client, and `LLM_MODEL_FAST` unset means
        # this is the main model anyway.
        #
        # An *injected* backend is reused rather than built around, because injection means
        # "use this instead of constructing clients" - a test that passes a fake and then
        # gets a real network call from the fast path would be testing nothing.
        self._fast_llm = fast_backend if fast_backend is not None else backend
        self.rule_context = (
            prompts.load_rule_context(self.character, self.context_dir) if self.character else ""
        )

    @property
    def fast_llm(self):
        """The small model used for one-line questions, built on first use.

        Falls back to the reasoning model when ``LLM_MODEL_FAST`` is unset, which is what
        makes the setting optional rather than required.
        """
        if self._fast_llm is None:
            self._fast_llm = llm.build_fast_llm(self.model_env)
        return self._fast_llm

    def _invoke(self, prompt: str, on_token=None) -> str:
        """Use the ordinary call unless a transport asked for incremental text.

        Omitting the keyword when there is no callback preserves the long-standing
        ``llm.invoke(client, prompt)`` call shape used by CLI code and test doubles.
        """
        if on_token is None:
            return llm.invoke(self.llm, prompt)
        return llm.invoke(self.llm, prompt, on_token=on_token)

    # --- conversations ---

    def _thread(self, kind: str, opening: str, thread_id: str | None = None):
        """The stored thread for a question, or ``None``.

        ``thread_id`` is what a client passes to continue a conversation. It is resolved
        against the store rather than trusted as a path, so a client cannot name a file
        outside the cache, and a thread that has since been deleted simply starts fresh.
        """
        if not self.character:
            return None
        name = characters.character_name(self.character)
        if thread_id:
            return conversations.load_by_id(name, thread_id, self.cache_dir)
        return conversations.load(name, kind, opening, self.cache_dir)

    def _record(self, kind: str, opening: str, answer: Answer, *,
                thread_id: str | None = None, run_id: str | None = None,
                context_fingerprint: str | None = None) -> str | None:
        """Append an answer to its thread and return the thread's id.

        The thread is keyed on the *opening* question, so a follow-up joins the
        conversation it followed rather than starting a new one. ``opening`` is therefore
        the thread's first question when there is one, and the current question otherwise.

        The turn carries the sheet fingerprint, so a replay can tell whether the answer
        still applies. ``context_fingerprint`` does the same for a refinement, which is
        only valid against the previous answer it refined.
        """
        if not self.character:
            return None
        name = characters.character_name(self.character)
        existing = self._thread(kind, opening, thread_id)
        opening_question = existing.opening if existing else opening
        turn = conversations.Turn(
            question=answer.question,
            answer=answer.answer,
            source=answer.source,
            field_name=answer.field_name,
            citations=list(answer.citations or []),
            attachments=list(answer.attachments or []),
            from_cache=answer.from_cache,
            model=llm.model_name(self.llm),
            sheet_fingerprint=cache.character_fingerprint(self.character),
            context_fingerprint=context_fingerprint,
        )
        conversation = conversations.append(
            name, kind, opening_question, turn, run_id=run_id, cache_dir=self.cache_dir,
        )
        return conversation.id

    def _replay(self, kind: str, question: str, *, opening: str | None = None,
                thread_id: str | None = None,
                context_fingerprint: str | None = None):
        """The stored turn that already answers this question, when one still applies.

        The rules and selection paths already replay from their own caches; this is the
        same bargain for the surfaces that have no cache of their own. A character answer
        is only replayed while the sheet is unchanged, and a refinement only against the
        same previous answer, so a stale hit cannot outlive the state it described.

        ``opening`` is the thread's key when it differs from the question - a refinement
        is keyed on the scenario it refines, not on the question asked about it.

        Returns the :class:`conversations.Turn` rather than an ``Answer`` because a
        refinement needs the stored ``model`` as well as the prose, and rebuilding an
        ``Answer`` would drop it.
        """
        if not self.character:
            return None
        thread = self._thread(kind, opening or question, thread_id)
        return conversations.replay(
            thread, question,
            sheet_fingerprint=cache.character_fingerprint(self.character),
            context_fingerprint=context_fingerprint,
        )

    @staticmethod
    def _answer_from_turn(turn, thread_id: str | None = None) -> Answer:
        """An ``Answer`` rebuilt from a stored turn, marked as a replay."""
        return Answer(
            question=turn.question, answer=turn.answer, source=turn.source,
            field_name=turn.field_name, citations=list(turn.citations or []),
            from_cache=True, attachments=list(turn.attachments or []),
            thread_id=thread_id,
        )

    def conversations(self, *, kind: str | None = None) -> list[conversations.Conversation]:
        """Every stored conversation for the loaded character, newest first."""
        if not self.character:
            return []
        try:
            return conversations.list_threads(
                self.cache_dir, character=characters.character_name(self.character), kind=kind,
            )
        except OSError as e:
            logging.warning(f"Could not read the conversations ({e}).")
            return []

    def conversation(self, reference: str, *, kind: str | None = None):
        """One stored conversation by id, path or a fragment of its opening question."""
        if not self.character:
            return None
        try:
            return conversations.find(
                reference, self.cache_dir,
                character=characters.character_name(self.character), kind=kind,
            )
        except OSError as e:
            logging.warning(f"Could not read the conversations ({e}).")
            return None

    # --- keying ---

    def cache_key(self, scenario: str) -> dict:
        return cache.key_parts(
            character=characters.character_name(self.character),
            level=characters.character_level(self.character),
            party=characters.first_present(self.character, "Party", "party"),
            db_version=self.db_version,
            scenario=scenario,
            books=self.books,
        )

    def _cache_lookup_args(self, scenario: str) -> dict:
        return {
            "cache_dir": self.cache_dir,
            "character": characters.character_name(self.character),
            "level": characters.character_level(self.character),
            "party": characters.first_present(self.character, "Party", "party"),
            "db_version": self.db_version,
            "scenario": scenario,
            "character_fingerprint": cache.character_fingerprint(self.character),
            "book_count": self.books,
        }

    # --- public API ---

    def find_cached(self, scenario: str) -> Generation | None:
        """Return a previously generated run for these inputs, if there is one.

        Looked up before any work is done, so a repeat costs nothing: no embedding call
        for the ranking lane, no prompt assembly, no model call.
        """
        if self.refresh or not self.character:
            return None

        try:
            cached = cache.find_run(**self._cache_lookup_args(scenario))
        except OSError as e:
            # A broken cache must never block a fresh recommendation.
            logging.warning(f"Could not read the cache ({e}); regenerating.")
            return None
        if cached is None:
            return None

        run = cached["run"]
        books = [Book.from_cache(entry) for entry in cached["books"]]
        # Read back from the run, not re-derived from the response: the stored sections are
        # what the model actually produced, and a parser change must not silently re-split an
        # answer that was already recorded.
        preamble, pairings = self._stored_sections(run)
        books = self._trim_legacy_summary(books, run.get("response") or "")
        return Generation(
            scenario=scenario,
            answer=run.get("response", ""),
            books=books,
            preamble=preamble,
            pairings=pairings,
            prompt=(run.get("prompt") or {}).get("prompt", ""),
            from_cache=True,
            model=run.get("model"),
            pool=self._pool_from_context(run.get("context") or {}),
            # Replayed unchanged so a caller can show what the original run cost.
            timings=run.get("timings") or {},
            warnings=self.validate(run.get("response", ""), self._pool_from_context(
                run.get("context") or {})),
        )

    def scenario(self, scenario: str, progress=None, *, on_token=None) -> Generation:
        """Build three books for ``scenario``, or replay a cached run.

        Raises NoEligibleSpells when the character's rules allow no book picks, and
        llm.EmptyCompletion / llm.LLMUnavailable when the backend fails.
        """
        if not scenario.strip():
            raise ValueError("Please provide a scenario description.")

        cached = self.find_cached(scenario)
        if cached is not None:
            return cached

        emit = progress or (lambda _message: None)
        slot_level = characters.max_spell_level(self.character) if self.character else None
        timer = Timer()

        # Stage 1: the legal pool. Class, pact and subclass decide what can go in the
        # book; the scenario only ranks which legal candidates get their full text.
        emit("Fetching spells from the grimoire")
        with timer.phase("retrieval"):
            bucket = retrieval.gather_spell_candidates(
                self.db, character=self.character, query=scenario
            )
            if not bucket["cantrips"] and not bucket["rituals"]:
                raise NoEligibleSpells(
                    "There are no spells matching this character's eligibility rules."
                )

            pool_text = retrieval.format_pool(bucket, slot_level, character=self.character)
            spell_text = retrieval.format_full_text(bucket)
            # The rules the *situation* turns on, as opposed to the class rules above. A
            # scenario about being grappled is answered from the Grappled condition, and
            # without this the model supplies that from memory - which is where a 2014
            # reading of it comes from.
            srd_context = retrieval.format_srd_context(
                retrieval.gather_srd_context(self.db, scenario)
            )

        if not self.rule_context:
            logging.warning(
                f"No rule context found under {self.context_dir}/; "
                "the model gets no rules grounding."
            )

        # Stage 2: the model ranks an already-legal pool, with rules and sheet in hand.
        emit("Crafting the prompt")
        with timer.phase("prompt"):
            full_prompt = prompts.full_prompt(
                character_text=self.character_text,
                rule_context=self.rule_context,
                scenario=scenario,
                pool_text=pool_text,
                spell_text=spell_text,
                books=self.books,
                srd_context=srd_context,
            )
            if warning := prompts.prompt_budget_warning(full_prompt):
                logging.warning(warning)

        emit("Scribing the Books of Shadows")
        with timer.phase("books"):
            answer = self._invoke(full_prompt, on_token)

        books, preamble, pairings = self._split_books(answer)
        generation = Generation(
            scenario=scenario,
            answer=answer,
            prompt=full_prompt,
            books=books,
            preamble=preamble,
            pairings=pairings,
            model=llm.model_name(self.llm),
            pool=bucket,
            timings=timer.measured(),
        )
        generation.warnings = self.validate(answer, bucket)
        self._persist(generation, bucket, pool_text)
        return generation

    def refine(self, question: str, previous: Generation | None, progress=None, *,
               thread_id: str | None = None, on_token=None) -> Generation:
        """Answer a follow-up question about a previous answer.

        The exchange is recorded in a conversation keyed on the scenario, so a follow-up
        can be asked in context and the whole refinement can be read back later. The
        thread is keyed on the scenario rather than the question because a refinement is
        only meaningful beside the books it refines.
        """
        if previous is None or not previous.answer:
            raise ValueError(
                "No books have been generated yet. Set a scenario first with /scenario."
            )
        if not question.strip():
            raise ValueError("Please provide a question.")

        opening = previous.scenario or question
        thread = self._thread("refine", opening, thread_id)
        history = conversations.history_block(thread.turns) if thread else ""

        # A repeat refinement is only valid against the same previous answer: refining
        # different books with the same words is a different request. The fingerprint is
        # the previous answer's text, which is what the model actually read.
        context = cache.scenario_fingerprint(previous.answer)
        if (stored := self._replay("refine", question, opening=opening,
                                   thread_id=thread_id,
                                   context_fingerprint=context)) is not None:
            books, preamble, pairings = self._split_books(stored.answer)
            generation = Generation(
                scenario=previous.scenario, answer=stored.answer, books=books,
                preamble=preamble, pairings=pairings, from_cache=True,
                model=stored.model, pool=previous.pool, run_id=previous.run_id,
            )
            # Recorded as a replay, not as the original turn: the thread must show that
            # this exchange was revisited rather than pretending it was asked afresh.
            replay = Answer(question=stored.question, answer=stored.answer,
                            source=stored.source, from_cache=True)
            generation.thread_id = self._record(
                "refine", opening, replay, thread_id=thread_id,
                run_id=previous.run_id, context_fingerprint=context,
            )
            return generation

        emit = progress or (lambda _message: None)
        emit("Refining the current choices")
        prompt = prompts.refine_prompt(
            question=question,
            previous_response=previous.answer,
            scenario=previous.scenario,
            rule_context=self.rule_context,
            history=history,
            pool_text=retrieval.format_pool(
                previous.pool,
                characters.max_spell_level(self.character) if self.character else None,
                character=self.character,
            ) if previous.pool else "",
        )
        emit("Cogitating")
        answer = self._invoke(prompt, on_token)
        books, preamble, pairings = self._split_books(answer)
        generation = Generation(
            scenario=previous.scenario,
            answer=answer,
            prompt=prompt,
            books=books,
            preamble=preamble,
            pairings=pairings,
            model=llm.model_name(self.llm),
            pool=previous.pool,
        )
        # Recorded as a turn so the refinement can be read back and continued. The answer
        # is the model's prose, which is what a reader wants to see again; the books are
        # re-split from it on read, exactly as a fresh generation's are.
        if self.character:
            turn = conversations.Turn(
                question=question, answer=answer, source="model",
                model=llm.model_name(self.llm),
                sheet_fingerprint=cache.character_fingerprint(self.character),
                context_fingerprint=context,
            )
            conversation = conversations.append(
                characters.character_name(self.character), "refine", opening, turn,
                run_id=previous.run_id, cache_dir=self.cache_dir,
            )
            generation.thread_id = conversation.id
        return generation

    def ask_character(self, question: str, progress=None, *,
                      thread_id: str | None = None, on_token=None) -> Answer:
        """Answer a question about the character sheet: ``/c <question>``.

        Two-stage on purpose. A question whose answer is already a field on the sheet
        ("what's my passive perception?") is resolved by lookup, because a model adds
        latency and a chance of being wrong about a fact we hold verbatim. Anything else
        ("why do I have two Light spells?") is answered by the model *with the sheet in
        context*, so it is grounded rather than recalled.

        A duplicate-spell question is resolved by lookup too, since the sheet records
        which field granted each spell and that is the whole answer.

        Every answer is recorded in a conversation, so a follow-up can be asked in context
        and the exchange can be read back later. ``thread_id`` continues an existing
        conversation; without it the question opens one, or joins the thread it already
        opened.
        """
        if not question.strip():
            raise ValueError("Please provide a question about your character.")
        if not self.character:
            raise CharacterNotLoaded("No character is loaded, so there is nothing to ask about.")

        thread = self._thread("character", question, thread_id)
        history = conversations.history_block(thread.turns) if thread else ""

        # A repeat is served from the thread rather than asked again. The sheet lookup
        # below is already instant, so this only saves the model call - but that is the
        # expensive half, and the stored answer is the one the user already read.
        if (turn := self._replay("character", question, thread_id=thread_id)) is not None:
            answer = self._answer_from_turn(turn)
            answer.thread_id = self._record("character", question, answer,
                                            thread_id=thread_id)
            return answer

        # Duplicate spell: the sheet already names the granting fields.
        duplicate = re.match(
            r"\s*why\s+(?:do\s+i\s+)?(?:have\s+)?(?:\w+\s+){0,3}?(?:two|2|multiple|duplicate)"
            r"\s+(?P<spell>[A-Za-z' ]+?)(?:\s+spells?)?\s*\??\s*$",
            question, re.IGNORECASE,
        )
        if duplicate:
            name = duplicate.group("spell").strip()
            origins = lookup.spell_origins(self.character, name)
            if len(origins) > 1:
                answer = Answer(
                    question=question,
                    answer=(
                        f"You have {name} from {len(origins)} separate sources: "
                        + "; ".join(origins) + "."
                    ),
                    source="sheet",
                    field_name=", ".join(origins),
                )
                answer.thread_id = self._record("character", question, answer,
                                                thread_id=thread_id)
                return answer

        found = lookup.answer(question, self.character)
        if found is not None:
            answer = Answer(question=question, answer=found["answer"], source="sheet",
                            field_name=found.get("field"))
            answer.thread_id = self._record("character", question, answer,
                                            thread_id=thread_id)
            return answer

        emit = progress or (lambda _message: None)
        emit("Reading the character sheet")
        prompt = prompts.character_prompt(
            question=question,
            character_text=self.character_text,
            rule_context=self.rule_context,
            history=history,
        )
        emit("Cogitating")
        answer = Answer(question=question, answer=self._invoke(prompt, on_token),
                        source="model")
        answer.thread_id = self._record("character", question, answer, thread_id=thread_id)
        return answer

    def model_notice(self) -> str | None:
        """Explain when the effective reasoning model differs from the browser choice."""
        provider_name, model_name = config.select_model(self.model_env)
        launch = config._launch_env()
        pinned = any(config._clean(launch.get(name)) for name in ("LLM_PROVIDER", "LLM_MODEL"))
        requested_provider = config.provider(self.model_env, "LLM_PROVIDER")
        requested_model = config._clean(self.model_env.get("LLM_MODEL"))
        if pinned:
            return (
                f"Using {provider_name} / {model_name}; a server launch setting overrides "
                "the browser setting."
            )
        if requested_provider in {"openrouter", "claude"} and provider_name == "ollama":
            return (
                f"Using Ollama / {model_name}; the requested remote provider was unavailable, "
                "usually because its API key is missing or unusable."
            )
        if requested_model and requested_model != model_name:
            return f"Using {provider_name} / {model_name} instead of the requested model."
        return None

    def ask_rules(self, question: str, progress=None, *,
                  thread_id: str | None = None, on_token=None) -> Answer:
        """Answer a rules question from the 2024 SRD: ``/? <question>``.

        Grounded in fetched text rather than model recall, because a rules answer is
        checkable and a wrong one silently corrupts a recommendation. Raises
        ``rules.RulesUnavailable`` when the SRD has no matching rule, which the caller
        reports rather than answering from memory.

        When no heading names the question, the answer is *interpreted* from the closest
        related text and labelled ``rules-inferred``. That label is the point: an answer
        assembled from surrounding prose is not a quotation, and letting it wear the
        ``rules`` badge would present an interpretation as a sourced rule.

        Three retrieval paths, tried in order, and the last one is the only one that is not
        heading-anchored: ``rules.gather`` (a heading names the question), then
        ``rules.gather_inferred`` (a heading names it generically), then
        ``rules.gather_from_index`` (a similarity search over the indexed rulebook). The
        first two are the precise paths and are deliberately left strict; the third exists
        because a question phrased in words the SRD does not use in a heading is otherwise
        refused even when the SRD discusses it at length.

        Every answer is recorded in a conversation, so a follow-up can be asked in context
        and the exchange can be read back later. ``thread_id`` continues an existing
        conversation; without it the question opens one, or joins the thread it already
        opened.
        """
        if not question.strip():
            raise ValueError("Please provide a rules question.")

        request_id = uuid.uuid4().hex
        thread = self._thread("rules", question, thread_id)
        history = conversations.history_block(thread.turns) if thread else ""

        emit = progress or (lambda _message: None)
        emit("Consulting the 2024 SRD")
        try:
            retrieved = rules.gather(question, cache_dir=self.cache_dir)
            source = "rules"
        except rules.RulesUnavailable:
            # No heading names the question. Fall back to the best related text, which
            # raises in turn when the SRD does not discuss the subject at all.
            try:
                retrieved = rules.gather_inferred(question, cache_dir=self.cache_dir)
                source = "rules-inferred"
            except rules.RulesUnavailable:
                # Neither anchored path found a heading. The indexed rulebook is the last
                # resort: an embedding can find the section a question is *about* when the
                # question shares no distinctive word with its heading, which is exactly the
                # case the anchor refuses. Still labelled ``rules-inferred``, because a
                # similarity hit is not a quotation.
                retrieved = rules.gather_from_index(self.db, question)
                source = "rules-inferred"

        context = {
            "retrieved_rules_text": retrieved["text"],
            "character_context": self.rule_context,
            "conversation_history": history,
        }
        if retrieved["from_cache"] and (cached := rules.load_cached(question, self.cache_dir)):
            answer = Answer(question=question, answer=cached["answer"],
                            source=cached.get("answer_source") or source,
                            model_notice=self.model_notice(),
                            # The re-anchored url from `gather`, not the stored one: an entry
                            # written before citations carried anchors holds the bare file,
                            # and the UI turns that path into a link - so a cached answer
                            # would open the rulebook at the top while a fresh one opened the
                            # rule.
                            citations=[retrieved["url"]], from_cache=True)
            _log_rules_diagnostic(
                "rules_llm_cache_hit",
                request_id=request_id,
                question=question,
                source=answer.source,
                context=context,
                prompt=None,
                model=None,
                provider=None,
                temperature=None,
                response=answer.answer,
            )
            answer.thread_id = self._record("rules", question, answer, thread_id=thread_id)
            return answer

        emit("Reading the rules")
        build = (prompts.rules_prompt if source == "rules"
                 else prompts.rules_inferred_prompt)
        prompt = build(
            question=question, rule_text=retrieved["text"], rule_context=self.rule_context,
            history=history,
        )
        emit("Cogitating")
        temperature = getattr(self.llm, "temperature", None)
        _log_rules_diagnostic(
            "rules_llm_request",
            request_id=request_id,
            question=question,
            source=source,
            context=context,
            prompt=prompt,
            model=llm.model_name(self.llm),
            provider=llm.client_provider(self.llm),
            temperature=temperature,
            temperature_source=(
                "provider default (not set by the client)"
                if temperature is None
                else "client configuration"
            ),
        )
        try:
            answer = self._invoke(prompt, on_token)
        except Exception as error:
            _log_rules_diagnostic(
                "rules_llm_failure",
                request_id=request_id,
                error_type=type(error).__name__,
                error=str(error),
            )
            raise
        _log_rules_diagnostic(
            "rules_llm_response",
            request_id=request_id,
            response=answer,
        )
        rules.save_cached(question, answer, passages=retrieved["passages"],
                          url=retrieved["url"], answer_source=source,
                          cache_dir=self.cache_dir)
        result = Answer(question=question, answer=answer, source=source,
                        model_notice=self.model_notice(), citations=[retrieved["url"]])
        result.thread_id = self._record("rules", question, result, thread_id=thread_id)
        return result

    def spell_scaling(self, spell: dict, progress=None) -> str | None:
        """What ``spell`` does at this character's level, or ``None`` if nothing applies.

        The note is the spell's own rule applied to the loaded sheet: "2 beams (L5)" for a
        level 5 Warlock's Eldritch Blast. It is read out of the spell's text
        deterministically, because the value is already written there and a model asked to
        restate it could restate it wrongly.

        The fast model is the fallback, and only for a spell whose text *does* state a
        level-based change but whose scaling sentence the reader could not parse - a cantrip
        that scales in prose rather than in a table. It is a small model on purpose: the
        question is one line and the answer is a phrase, so waiting for the reasoning model
        would cost more than the note is worth. A failure here is not an error - the note is
        an addition to the card, and a card without it is still correct.

        Only the model's answer is cached, keyed on the character's name and level. The
        deterministic read is deliberately left uncached: it costs nothing, and a stored
        copy of it would go on being served after the corpus changed underneath it.
        """
        level = characters.character_level(self.character)
        if level is None:
            return None

        text = spell.get("text", "")
        note = spellstats.scaling(text, level)
        if note is not None:
            return note
        if not spellstats.scaling_needs_reading(text, level):
            return None

        name = spell.get("name", "")
        character = characters.character_name(self.character)
        cached = cache.load_scaling(character=character, level=level, spell=name,
                                    cache_dir=self.cache_dir)
        if cached is not None:
            # A stored ``None`` is a real answer - "this spell does not scale" - and it cost
            # a model call to obtain, so it is returned rather than asked for again.
            return cached["note"]

        emit = progress or (lambda _message: None)
        emit(f"Reading {name or 'the spell'} at level {level}")
        try:
            answer = llm.invoke(
                self.fast_llm,
                prompts.scaling_prompt(
                    name=name, text=text, level=level,
                    character_text=self.character_text,
                ),
            )
        except (llm.EmptyCompletion, llm.LLMUnavailable) as e:
            # Not cached: a failure is not an answer, and storing it would make one bad
            # call permanent for this character and level.
            logging.warning(f"Could not contextualise {name!r} ({e}).")
            return None
        note = _clean_scaling(answer, level)
        cache.save_scaling(character=character, level=level, spell=name, note=note,
                           model=config.select_fast_model(self.model_env)[1], source="model",
                           cache_dir=self.cache_dir)
        return note

    def ask_rules_contextual(self, selected_text: str, context: str = "",
                             attachments=None, progress=None, *,
                             thread_id: str | None = None, on_token=None) -> Answer:
        """Explain a phrase selected out of a book's prose, grounded in the 2024 SRD.

        A selection is a fragment, not a question, so the answer is assembled rather than
        quoted and is always labelled. Three retrieval paths are tried, in falling order of
        how precisely each one can identify what the selection is about - and the label
        records which one ran, because an interpretation must never wear a quotation's
        badge:

        1. ``rules`` - a heading names the selection. "Eldritch Blast" and "Pact Magic" are
           rules in their own right, and quoting them verbatim is the best answer there is.
        2. ``rules-inferred`` - no heading names it, but the SRD defines the subject under
           a heading whose words differ. "spell attack" is answered by the glossary's own
           "Spell Attack".
        3. ``rules-inferred`` from :func:`rules.gather_from_selection` - for the fragments
           neither of the above can reach, where the words that identify the rule are in a
           section's *body* ("2 beams" under "Cantrip Upgrade", "nonmagical plate" under
           "Crafting Nonmagical Items"). It still refuses a selection the SRD has the
           vocabulary for nowhere, so "Rust Metal" reports the gap.

        4. ``rules-inferred`` with no passages at all - when the selection is *entirely*
           explained by the documents attached to it. A sentence naming two spells and
           saying what they do has no SRD *rule* behind it and does not need one: the two
           spell descriptions are the rules, and they arrive as attachments.

        ``context`` is the surrounding sentence, when the caller has it. It reaches the
        prompt only - never retrieval - because the selection is what was asked about and
        letting a whole sentence steer the search would answer the book's prose instead.
        It is what lets "2 beams" be read as *two beams of Eldritch Blast*, which is the
        phrase the reader highlighted.

        ``attachments`` are the documents named by the selection - the spell texts the UI
        has already resolved into lozenges, or the mentions found in the selection text when
        the caller passes none. They are the difference between answering a sentence that
        discusses spells and reporting that the SRD does not cover them: a selection's own
        words rarely reach a spell's *description*, because a book writes "2d6 and pulls it
        10 ft", not "_Level 0 Transmutation (Druid)_".
        """
        if not selected_text.strip():
            raise ValueError("Please provide selected text.")

        documents = rules.resolve_attachments(attachments) if attachments \
            else rules.mentioned_documents(selected_text)

        thread = self._thread("selection", selected_text, thread_id)
        history = conversations.history_block(thread.turns) if thread else ""

        emit = progress or (lambda _message: None)

        # Read before retrieving: the answer is a pure function of the selection, and every
        # retrieval path below costs a pass over the whole SRD.
        cached = rules.load_cached(selected_text, self.cache_dir)
        if cached is not None:
            answer = Answer(question=selected_text, answer=cached["answer"],
                            source=cached.get("answer_source", "rules"),
                            citations=[cached["url"]], from_cache=True,
                            attachments=list(cached.get("attachments") or []))
            answer.thread_id = self._record("selection", selected_text, answer,
                                            thread_id=thread_id)
            return answer

        if documents:
            emit(f"Attached {_document_names(documents)}")

        emit("Consulting the 2024 SRD")
        source = "rules-inferred"
        retrieved = None
        try:
            retrieved = rules.gather(selected_text, cache_dir=self.cache_dir)
            source = "rules"
        except rules.RulesUnavailable:
            try:
                retrieved = rules.gather_inferred(selected_text, cache_dir=self.cache_dir)
            except rules.RulesUnavailable:
                # Neither anchored path can take a fragment. The selection path ranks the
                # selection's own words, and raises in turn when the SRD has none of them.
                try:
                    retrieved = rules.gather_from_selection(selected_text)
                except rules.RulesUnavailable:
                    # Nothing in the SRD's vocabulary, and nothing in the SRD about it. That
                    # is a refusal *of the selection*, and an attached document is grounds to
                    # answer anyway - "Repelling Blast misses, so Thorn Whip pulls it" is a
                    # question about two spells, and their descriptions are the rules. With
                    # no document either there is genuinely nothing to answer from, and the
                    # refusal stands.
                    if not documents:
                        raise

        if retrieved is None:
            # A grounded answer needs a citation, so the first attachment stands in as the
            # source. It is not a stretch: the answer really is drawn from it.
            url = rules.find_spell(documents[0]["name"]) or {}
            retrieved = {"passages": [], "text": "", "from_cache": False,
                         "url": url.get("url") or rules.RULES_INDEX}

        emit("Reading the rules")
        build = (prompts.rules_prompt if source == "rules"
                 else prompts.rules_inferred_prompt)
        prompt = build(
            question=selected_text, rule_text=retrieved["text"],
            rule_context=self.rule_context, selection_context=context,
            attachments=documents, history=history,
        )
        emit("Cogitating")
        answer = self._invoke(prompt, on_token)
        rules.save_cached(selected_text, answer, passages=retrieved["passages"],
                          url=retrieved["url"], answer_source=source,
                          cache_dir=self.cache_dir,
                          attachments=[document["name"] for document in documents])
        result = Answer(question=selected_text, answer=answer, source=source,
                        citations=[retrieved["url"]],
                        attachments=[document["name"] for document in documents])
        result.thread_id = self._record("selection", selected_text, result,
                                        thread_id=thread_id)
        return result

    def history(self) -> list[dict]:
        try:
            return cache.load_runs(self.cache_dir)
        except OSError as e:
            logging.warning(f"Could not read the cache ({e}).")
            return []

    def replay(self, reference: str) -> Generation | None:
        """Re-open a stored run by reference, so a past recommendation can be read.

        A run's books only make sense beside the scenario and sheet that produced them,
        so this returns a full ``Generation`` - the same shape a cache hit produces, and
        the same shape the REPL renders. Picks are re-validated against the current
        rules, because an entry may predate a change.

        Accepts a run directory, a ``run.json`` path, a scenario hash or a fragment of
        the scenario text.
        """
        try:
            directory = cache.find_run_dir(reference, self.cache_dir)
            if directory is None:
                return None
            stored = cache.load_run(directory)
        except OSError as e:
            logging.warning(f"Could not read the cache ({e}).")
            return None
        if stored is None:
            return None

        run = stored["run"]
        pool = self._pool_from_context(run.get("context") or {})
        answer = run.get("response", "")
        preamble, pairings = self._stored_sections(run)
        books = self._trim_legacy_summary(
            [Book.from_cache(entry) for entry in stored["books"]], answer)
        return Generation(
            run_id=Path(directory).name,
            scenario=(run.get("key") or {}).get("scenario_text", ""),
            answer=answer,
            books=books,
            preamble=preamble,
            pairings=pairings,
            prompt=(run.get("prompt") or {}).get("prompt", ""),
            from_cache=True,
            model=run.get("model"),
            pool=pool,
            timings=run.get("timings") or {},
            warnings=self.validate(answer, pool),
        )

    def validate(self, answer: str, pool: dict) -> list[str]:
        """Check the answer's book picks against the eligible pool.

        The pool is filtered before the model sees it, and models still mis-file picks.
        The recurring real failure: a Celestial Warlock's always-prepared Guiding Bolt
        appears in the rules context, so the model puts it in a book where it is
        illegal. Re-run on cache hits too, since an entry may predate a rules change.
        """
        return spells.validate_book_picks(
            answer,
            pool.get("cantrips", []),
            pool.get("rituals", []),
            known=characters.known_spells(self.character),
        )

    # --- internals ---

    @staticmethod
    def _stored_sections(run: dict) -> tuple[str, str]:
        """``(preamble, pairings)`` for a stored run, deriving them when it predates them.

        A run written before the delimited format has neither key, and its summary is still
        sitting at the end of its last book. Re-splitting the *response* recovers it - the
        legacy parser looks for a trailing heading naming pairings or invocations, which the
        model wrote in 7 of the 12 stored runs - and the books themselves are left alone,
        because those were already recorded and a parser change must not re-cut them.

        Deriving rather than storing is deliberate: it needs no migration, and a run whose
        summary has no heading of its own still yields an empty string, which is the honest
        answer for it.
        """
        if run.get("pairings") or run.get("preamble"):
            return run.get("preamble") or "", run.get("pairings") or ""
        split = cache.split_answer(run.get("response") or "")
        return split["preamble"], split["pairings"]

    @staticmethod
    def _trim_legacy_summary(books: list[Book], answer: str) -> list[Book]:
        """Drop a legacy answer's trailing summary from the last book's recorded text.

        The books of a stored run are read back as they were written, not re-cut, so the
        summary a legacy run left inside its last book is still there. Deriving the pairings
        without trimming them would show the same text twice - once at the end of the book
        and once in the pairings card.
        """
        heading = cache.legacy_summary_heading(answer)
        if heading is None or not books:
            return books
        last = books[-1]
        # The recorded text is a slice of the answer, so its offset locates the heading
        # within it. A book whose text is not found is left alone rather than guessed at.
        offset = answer.find(last.text)
        if offset < 0 or heading.start() <= offset:
            return books
        trimmed = answer[offset:heading.start()].rstrip()
        if not trimmed:
            return books
        books[-1] = replace(last, text=trimmed)
        return books

    @staticmethod
    def _split_books(answer: str) -> tuple[list[Book], str, str]:
        """``(books, preamble, pairings)`` from one model answer.

        Returns all three rather than just the books because the other two sections *are*
        the answer - the pairings say which prepared spells and invocations belong with each
        book, and dropping them would lose content the model was asked for.
        """
        split = cache.split_answer(answer)
        books = [
            Book(index=b["index"], name=b["name"], text=b["text"], picks=b["picks"])
            for b in split["books"]
        ]
        return books, split["preamble"], split["pairings"]

    @staticmethod
    def _pool_from_context(context: dict) -> dict:
        """Rebuild the pool shape from a cached run so picks can still be validated."""
        def spell(name, level, ritual):
            return spells.Spell(name=name, filename="", level=level, school="",
                                classes=(), is_ritual=ritual, is_spell=True)

        return {
            "cantrips": [spell(n, 0, False) for n in context.get("pool_cantrips", [])],
            "rituals": [spell(n, 1, True) for n in context.get("pool_rituals", [])],
            "ranked": [],
        }

    def _persist(self, generation: Generation, bucket: dict, pool_text: str) -> None:
        """Write the run so it can be replayed and rated. Never raises.

        Reported failures only: losing the cache must not lose an answer the user is
        about to read.
        """
        if not self.character:
            return
        try:
            written = cache.save_run(
                answer=generation.answer,
                cache_dir=self.cache_dir,
                character=characters.character_name(self.character),
                level=characters.character_level(self.character),
                party=characters.first_present(self.character, "Party", "party"),
                db_version=self.db_version,
                scenario=generation.scenario,
                input_data={"character_sheet": self.character},
                context={
                    "database_version": self.db_version,
                    "rule_context_files": prompts.context_files_for(self.character),
                    "pool_cantrips": [s.name for s in bucket.get("cantrips", [])],
                    "pool_rituals": [s.name for s in bucket.get("rituals", [])],
                    "pool_text": pool_text,
                },
                prompts={"prompt": generation.prompt},
                model=generation.model,
                character_fingerprint=cache.character_fingerprint(self.character),
                timings=generation.timings,
                book_count=self.books,
            )
        except OSError as e:
            logging.warning(f"Could not write the cache ({e}); the answer is unaffected.")
            return

        by_index = {b.index: b for b in generation.books}
        for path in written:
            if Path(path).name == cache.RUN_FILENAME:
                generation.run_id = Path(path).parent.name
                continue
            index = int(Path(path).name.split("-", 1)[0]) if Path(path).name[0].isdigit() else 0
            if index in by_index:
                by_index[index].cache_path = str(path)
        logging.info(f"Cached {len(generation.books)} book(s) under {written[0].parent}")
