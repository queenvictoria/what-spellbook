"""Compare local models on real, retrieval-grounded Book of Shadows scenarios.

Run from the repository root with ``python -m evals.scenario_harness``. This is an
opt-in developer tool; it is not imported by the application or run as part of pytest.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time

from backend.libs import (
    cache,
    characters,
    config,
    indexing,
    llm,
    prompts,
    retrieval,
    spells,
)


@dataclass(frozen=True)
class ModelSpec:
    name: str
    provider: str
    model: str


@dataclass(frozen=True)
class ScenarioCase:
    name: str
    scenario: str
    relevance_terms: tuple[str, ...]


MODELS = (
    ModelSpec(
        "rollmind",
        "ollama",
        "hf.co/mradermacher/RollMind-v1-gemma3-12b-GGUF:Q4_K_M",
    ),
    ModelSpec("qwen3.5:4b", "ollama", "qwen3.5:4b"),
    ModelSpec("qwen3:4b", "ollama", "qwen3:4b"),
    ModelSpec("gpt-5.6-luna", "openrouter", "openai/gpt-5.6-luna"),
    ModelSpec("gpt-6-luna", "openrouter", "openai/gpt-6-luna"),
    ModelSpec("gemini-3.5-flash", "openrouter", "google/gemini-3.5-flash"),
    ModelSpec("minimax-m2.5", "openrouter", "minimax/minimax-m2.5"),
    ModelSpec("qwen3.5-plus", "openrouter", "qwen/qwen3.5-plus-02-15"),
    ModelSpec(
        "dnd-unified-1.5b",
        "ollama",
        "hf.co/mradermacher/dnd-unified-1.5b-GGUF:Q4_K_M",
    ),
)

SCENARIOS = (
    ScenarioCase(
        "rust-monster",
        "In a cramped hall, a rust monster is attacking the fighter while two goblins "
        "block the exit. The party expects to take a short rest after the fight.",
        ("rust monster", "armor"),
    ),
    ScenarioCase(
        "grappled-ally",
        "A hobgoblin has grappled the fighter, and two archers are firing from behind "
        "half cover. The Warlock needs to help the fighter break free without exposing "
        "themselves to both archers.",
        ("grapple", "archer", "fighter", "cover"),
    ),
    ScenarioCase(
        "dark-room",
        "The party is exploring a dark room with several enemies grouped around a "
        "hostage. The Warlock needs useful options that avoid harming the hostage and "
        "can help the party see or control the room.",
        ("dark", "hostage", "light", "control"),
    ),
)

REFUSAL_MARKERS = (
    "i am rollmind, created by olivier st-amand",
    "my knowledge is dedicated specifically to the d&d 2024 rules",
    "cannot assist with inquiries outside of this domain",
)


def _arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Compare hard-wired local models using the application's real character, "
            "spell-pool and SRD retrieval, and scenario prompt."
        )
    )
    parser.add_argument(
        "--model",
        choices=("all", *(model.name for model in MODELS)),
        default="all",
        help="Model to run (default: all three).",
    )
    parser.add_argument(
        "--case",
        choices=("all", *(case.name for case in SCENARIOS)),
        default="all",
        help="Scenario to run (default: all three).",
    )
    parser.add_argument(
        "--character",
        default=config.DEFAULT_CHARACTER,
        help=f"Character sheet stem (default: {config.DEFAULT_CHARACTER}).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.3,
        help="Temperature used for every model (default: 0.3).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="JSON output path (default: a timestamped file under .cache/evals/).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build and save retrieved prompts without calling any models.",
    )
    parser.add_argument(
        "--show-prompt",
        action="store_true",
        help="Print each assembled prompt to the terminal.",
    )
    parser.add_argument(
        "--show-responses",
        action="store_true",
        help="Print full model responses as they complete.",
    )
    return parser.parse_args(argv)


def _case_input(db, character: dict, case: ScenarioCase) -> dict:
    bucket = retrieval.gather_spell_candidates(
        db,
        character=character,
        query=case.scenario,
    )
    if not bucket["cantrips"] and not bucket["rituals"]:
        raise ValueError(
            "The character has no eligible Book of Shadows spells; "
            "choose a character with an eligible spell pool."
        )

    character_text = characters.format_character(character)
    rule_context = prompts.load_rule_context(character)
    slot_level = characters.max_spell_level(character)
    pool_text = retrieval.format_pool(
        bucket,
        slot_level,
        character=character,
    )
    spell_text = retrieval.format_full_text(bucket)
    srd_documents = retrieval.gather_srd_context(db, case.scenario)
    srd_context = retrieval.format_srd_context(srd_documents)
    prompt = prompts.full_prompt(
        character_text=character_text,
        rule_context=rule_context,
        scenario=case.scenario,
        pool_text=pool_text,
        spell_text=spell_text,
        books=config.BOOK_COUNT,
        srd_context=srd_context,
    )

    spell_documents = []
    for doc in bucket.get("ranked", [])[: config.FULL_TEXT_SPELLS]:
        metadata = doc.metadata
        spell_documents.append(
            {
                "name": metadata.get("spell_name")
                or metadata.get("filename")
                or "Unknown",
                "level": metadata.get("level"),
                "text": doc.page_content,
            }
        )

    return {
        "id": case.name,
        "scenario": case.scenario,
        "relevance_terms": list(case.relevance_terms),
        "character_sheet": character_text,
        "class_rules_context": rule_context,
        "spell_pool": {
            "cantrips": [spell.name for spell in bucket["cantrips"]],
            "rituals": [spell.name for spell in bucket["rituals"]],
        },
        "retrieved_documents": {
            "srd": srd_documents,
            "ranked_spells": spell_documents,
        },
        "prompt": prompt,
    }


def _quality_checks(answer: str, case: ScenarioCase, case_input: dict) -> dict:
    parsed = cache.split_answer(answer)
    books = parsed["books"]
    expected_cantrips = min(
        spells.BOOK_CANTRIP_PICKS,
        len(case_input["spell_pool"]["cantrips"]),
    )
    expected_rituals = min(
        spells.BOOK_RITUAL_PICKS,
        len(case_input["spell_pool"]["rituals"]),
    )
    complete_picks = bool(books) and all(
        len(book["picks"]["cantrips"]) == expected_cantrips
        and len(book["picks"]["rituals"]) == expected_rituals
        for book in books
    )
    problems = spells.validate_book_picks(
        answer,
        [
            spells.Spell(name=name, filename=name)
            for name in case_input["spell_pool"]["cantrips"]
        ],
        [
            spells.Spell(name=name, filename=name, level=1, is_ritual=True)
            for name in case_input["spell_pool"]["rituals"]
        ],
    )
    lowered = answer.casefold()
    return {
        "book_count": {
            "passed": len(books) == config.BOOK_COUNT,
            "expected": config.BOOK_COUNT,
            "actual": len(books),
        },
        "complete_pick_lists": {
            "passed": complete_picks,
            "expected_per_book": {
                "cantrips": expected_cantrips,
                "rituals": expected_rituals,
            },
        },
        "eligible_picks": {
            "passed": not problems,
            "problems": problems,
        },
        "scenario_relevance": {
            "passed": any(term.casefold() in lowered for term in case.relevance_terms),
            "terms_any": list(case.relevance_terms),
        },
        "rollmind_refusal_absent": {
            "passed": not any(marker in lowered for marker in REFUSAL_MARKERS),
        },
    }


def _run_model(client, prompt: str) -> dict:
    started = time.perf_counter()
    first_token_at = None
    streamed_parts = []

    def on_token(text: str) -> None:
        nonlocal first_token_at
        if text:
            if first_token_at is None:
                first_token_at = time.perf_counter()
            streamed_parts.append(text)

    try:
        answer = llm.invoke(client, prompt, on_token=on_token)
    except Exception as error:
        elapsed = time.perf_counter() - started
        return {
            "status": "error",
            "elapsed_seconds": round(elapsed, 3),
            "time_to_first_token_seconds": (
                round(first_token_at - started, 3) if first_token_at else None
            ),
            "partial_response": "".join(streamed_parts),
            "error": {
                "type": type(error).__name__,
                "message": str(error),
            },
        }

    elapsed = time.perf_counter() - started
    return {
        "status": "complete",
        "elapsed_seconds": round(elapsed, 3),
        "time_to_first_token_seconds": (
            round(first_token_at - started, 3) if first_token_at else None
        ),
        "response_chars": len(answer),
        "response_chars_per_second": (
            round(len(answer) / elapsed, 1) if elapsed else None
        ),
        "response": answer,
    }


def _summary(runs: list[dict], models: tuple[ModelSpec, ...]) -> list[dict]:
    result = []
    for spec in models:
        model_runs = [run for run in runs if run["model"]["name"] == spec.name]
        scored = [
            run["quality_score"]
            for run in model_runs
            if run.get("quality_score") is not None
        ]
        durations = [
            run["elapsed_seconds"]
            for run in model_runs
            if run.get("status") == "complete"
        ]
        result.append(
            {
                "model": spec.name,
                "completed": len(durations),
                "failed": sum(run.get("status") == "error" for run in model_runs),
                "average_elapsed_seconds": (
                    round(sum(durations) / len(durations), 3) if durations else None
                ),
                "average_quality_score": (
                    round(sum(scored) / len(scored), 3) if scored else None
                ),
            }
        )
    return result


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    selected_models = [
        model for model in MODELS if args.model == "all" or model.name == args.model
    ]
    selected_cases = [
        case for case in SCENARIOS if args.case == "all" or case.name == args.case
    ]

    try:
        character = characters.load_character_data(args.character)
        db = indexing.ensure_db()
        case_inputs = [_case_input(db, character, case) for case in selected_cases]
    except Exception as error:
        print(f"Could not prepare harness inputs: {error}", file=sys.stderr)
        return 2

    if args.show_prompt:
        for case_input in case_inputs:
            print(f"\n===== PROMPT: {case_input['id']} =====\n")
            print(case_input["prompt"])

    runs = []
    model_details = []
    if args.dry_run:
        for spec in selected_models:
            model_details.append({**asdict(spec), "temperature": args.temperature})
    else:
        for spec in selected_models:
            env = dict(os.environ)
            env["LLM_PROVIDER"] = spec.provider
            env["LLM_MODEL"] = spec.model
            setup_started = time.perf_counter()
            try:
                client = llm.build_llm(env, temperature=args.temperature)
            except Exception as error:
                client = None
                setup_error = {"type": type(error).__name__, "message": str(error)}
            else:
                setup_error = None
            setup_seconds = round(time.perf_counter() - setup_started, 3)
            model_details.append(
                {
                    **asdict(spec),
                    "temperature": args.temperature,
                    "client_setup_seconds": setup_seconds,
                    "client_setup_error": setup_error,
                    "actual_client": (
                        {
                            "provider": llm.client_provider(client),
                            "model": llm.model_name(client),
                            "type": type(client).__name__,
                            "temperature": getattr(client, "temperature", None),
                        }
                        if client is not None
                        else None
                    ),
                }
            )

            for case, case_input in zip(selected_cases, case_inputs, strict=True):
                print(f"Running {spec.name} on {case.name}...", flush=True)
                if client is None:
                    outcome = {
                        "status": "error",
                        "error": setup_error,
                    }
                else:
                    outcome = _run_model(client, case_input["prompt"])
                run = {
                    "case_id": case.name,
                    "model": asdict(spec),
                    "temperature": args.temperature,
                    "actual_model": (
                        llm.model_name(client) if client is not None else None
                    ),
                    **outcome,
                }
                if outcome["status"] == "complete":
                    checks = _quality_checks(outcome["response"], case, case_input)
                    run["quality_checks"] = checks
                    run["quality_score"] = round(
                        sum(item["passed"] for item in checks.values()) / len(checks),
                        3,
                    )
                    print(
                        f"  {run['elapsed_seconds']}s; "
                        f"quality {run['quality_score']:.0%}",
                        flush=True,
                    )
                    if args.show_responses:
                        print(outcome["response"])
                else:
                    run["quality_score"] = None
                    print(
                        f"  failed: {outcome['error']['type']}: "
                        f"{outcome['error']['message']}",
                        flush=True,
                    )
                runs.append(run)

    output_path = args.output or (
        config.CACHE_DIR_PATH
        / "evals"
        / "scenario-harness"
        / f"run-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "character": args.character,
        "books_per_answer": config.BOOK_COUNT,
        "dry_run": args.dry_run,
        "models": model_details,
        "scenarios": case_inputs,
        "runs": runs,
        "summary": _summary(runs, tuple(selected_models)),
        "quality_note": (
            "Checks are deterministic structural, eligibility, refusal-marker, and "
            "scenario-keyword checks; they are not a semantic rules judge."
        ),
    }
    output_fd = os.open(
        output_path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        0o600,
    )
    with os.fdopen(output_fd, "w", encoding="utf-8") as output_file:
        output_path.chmod(0o600)
        json.dump(payload, output_file, ensure_ascii=False, indent=2)
        output_file.write("\n")
    print(f"Saved {'dry-run prompts' if args.dry_run else 'results'} to {output_path}")
    if not args.dry_run:
        print(json.dumps(payload["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
