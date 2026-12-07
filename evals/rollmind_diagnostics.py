"""Probe RollMind prompt protocol, context size, and retrieved-context effects.

Run from the repository root with ``python -m evals.rollmind_diagnostics``. The
diagnostic matrix is opt-in and never runs as part of pytest.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from backend.libs import characters, config, indexing, llm
from evals.scenario_harness import MODELS, SCENARIOS, _case_input, _quality_checks


README_PROMPT = (
    "Character Profile: Wizard Level 5. Stats: INT 18 (+4), Spell DC 15. "
    "I cast Fireball at the group of goblins!"
)

APP_PROMPT_MARKERS = {
    "class_context": "=== RULES CONTEXT ===",
    "srd_context": "=== 2024 SRD TEXT FOR THIS SCENARIO ===",
    "character_sheet": "=== CHARACTER SHEET ===",
    "spell_text": "--- FULL TEXT FOR SHORTLISTED SPELLS ---",
    "output_requirements": "=== OUTPUT REQUIREMENTS ===",
    "scenario": "=== TACTICAL SCENARIO ===",
}

REFUSAL_MARKERS = (
    "i am rollmind, created by olivier st-amand",
    "my knowledge is dedicated specifically to the 2024 d&d",
    "cannot assist with inquiries outside of this domain",
)

PROBE_NAMES = (
    "ollama_up",
    "ollama_model_present",
    "readme_generate_plain",
    "readme_generate_gemma_turn",
    "readme_chat_message",
    "app_generate_plain",
    "app_generate_gemma_turn",
    "app_chat_message",
    "app_without_class_context",
    "app_without_srd_context",
    "app_without_character_sheet",
    "app_without_spell_descriptions",
    "app_minimal_context",
    "app_num_ctx_8192",
    "app_num_ctx_16384",
    "app_num_ctx_32768",
)


@dataclass(frozen=True)
class Probe:
    name: str
    protocol: str
    prompt: str
    app_recommendation: bool = False
    num_ctx: int | None = None
    hypothesis: str = ""


@dataclass(frozen=True)
class OllamaCheck:
    name: str
    endpoint: str
    hypothesis: str


def _shorten_output_prompt(prompt: str, books: int, prose: bool = True) -> str:
    marker = "=== OUTPUT REQUIREMENTS ==="
    start = prompt.find(marker)
    if start < 0:
        return prompt
    return prompt[:start] + (
        f"{marker}\nProduce exactly {books} distinct books.\n"
        "Use the exact delimiters `=== BOOK N ===`.\n"
        "For each book write `Cantrips:` and `Rituals:` lines with legal names.\n"
        + ("Write one short sentence after the pick lines.\n" if prose else "Do not write explanations.\n")
        + "After the books write `=== PAIRINGS ===` and one short sentence.\n"
    )


def _scaling_probes(prompt: str) -> list[Probe]:
    return [
        Probe("scaling_full_one_book", "generate", _shorten_output_prompt(prompt, 1), app_recommendation=True,
              hypothesis="Full application context with one book isolates prompt processing from book count."),
        Probe("scaling_three_names", "generate", _shorten_output_prompt(prompt, 3, prose=False), app_recommendation=True,
              hypothesis="Three books with no prose isolates selection/planning from output writing."),
        Probe("scaling_three_short", "generate", _shorten_output_prompt(prompt, 3), app_recommendation=True,
              hypothesis="Three books with short prose measures modest output expansion."),
        Probe("scaling_three_full", "generate", prompt, app_recommendation=True,
              hypothesis="Current full application prompt baseline."),
        Probe("scaling_minimal_three", "generate", _shorten_output_prompt(_minimal_context(prompt), 3), app_recommendation=True,
              hypothesis="Three books after removing retrieved context and character/class material."),
    ]


def _task_probes(prompt: str) -> list[Probe]:
    """Find the smallest application-shaped task that triggers model behavior."""
    return [
        Probe(
            "task_rules_question",
            "generate",
            "Under the 2024 D&D rules, what does the Grappled condition do?",
            hypothesis="Short in-domain rules question control.",
        ),
        Probe(
            "task_spell_choice",
            "generate",
            (
                "For a level 5 Warlock, choose one cantrip from Blade Ward, "
                "Booming Blade, or Fire Bolt for a Book of Shadows. Reply with "
                "the spell name and one reason."
            ),
            hypothesis="Tests a single legal spell-selection decision.",
        ),
        Probe(
            "task_one_book",
            "generate",
            (
                "Choose 3 cantrips and 2 level 1 rituals for a level 5 Warlock "
                "facing a grappled ally and two archers. Cantrips: Blade Ward, "
                "Booming Blade, Fire Bolt. Rituals: Find Familiar, Speak with "
                "Animals. Reply with exactly the five names and a short reason."
            ),
            hypothesis="Tests one complete Book of Shadows recommendation.",
        ),
        Probe(
            "task_three_books",
            "generate",
            prompt,
            app_recommendation=True,
            hypothesis="Tests the full three-book application task.",
        ),
    ]


def _arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Compare RollMind prompt protocols, retrieved-context ablations, and "
            "Ollama context sizes using one real app scenario."
        )
    )
    parser.add_argument(
        "--suite",
        choices=("all", "smoke", "task", "scaling", "protocol", "context"),
        default="smoke",
        help="Probe suite to run (default: smoke).",
    )
    parser.add_argument(
        "--skip-smoke",
        action="store_true",
        help="Skip Ollama availability/model smoke checks.",
    )
    parser.add_argument(
        "--ollama-host",
        default=llm.DEFAULT_OLLAMA_HOST,
        help="Ollama base URL (default: %(default)s).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="HTTP timeout for smoke checks in seconds (default: %(default)s).",
    )
    parser.add_argument(
        "--case",
        choices=tuple(case.name for case in SCENARIOS),
        default="grappled-ally",
        help="App scenario used for the recommendation probes.",
    )
    parser.add_argument(
        "--character",
        default=config.DEFAULT_CHARACTER,
        help=f"Character sheet stem (default: {config.DEFAULT_CHARACTER}).",
    )
    parser.add_argument(
        "--model",
        choices=("all", *(model.name for model in MODELS)),
        default="rollmind",
        help="Model to run (default: rollmind; use all for controls).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.3,
        help="Temperature used for each probe (default: 0.3).",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=1,
        help="Repeat each selected probe this many times (default: 1).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="JSON output path (default: a timestamped file under .cache/evals/).",
    )
    parser.add_argument(
        "--probe",
        action="append",
        choices=(*PROBE_NAMES, "task_rules_question", "task_spell_choice", "task_one_book", "task_three_books", "scaling_full_one_book", "scaling_three_names", "scaling_three_short", "scaling_three_full", "scaling_minimal_three"),
        help="Run only this probe; repeat to select multiple probes.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Assemble and save probe prompts without making generation calls.",
    )
    return parser.parse_args(argv)


def _smoke_checks(model: str, host: str, timeout: float) -> list[dict]:
    """Check the local server, model inventory, and one tiny generation request."""
    checks = (
        OllamaCheck("ollama_up", "/api/tags", "The Ollama HTTP server is reachable."),
        OllamaCheck(
            "ollama_model_present",
            "/api/show",
            "The requested model is installed and can be inspected.",
        ),
        OllamaCheck(
            "ollama_short_prompt",
            "/api/generate",
            "The model answers a short prompt before application context is added.",
        ),
    )
    results = []
    base_url = host.rstrip("/")
    for check in checks:
        started = time.perf_counter()
        payload = None
        if check.name == "ollama_model_present":
            payload = {"name": model}
        elif check.name == "ollama_short_prompt":
            payload = {
                "model": model,
                "prompt": "Reply with exactly: OK",
                "stream": False,
                "options": {"temperature": 0, "num_ctx": 1024},
            }
        request = Request(
            base_url + check.endpoint,
            data=(json.dumps(payload).encode("utf-8") if payload is not None else None),
            headers={"Content-Type": "application/json"},
            method="POST" if payload is not None else "GET",
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
            result = {
                "status": "complete",
                "http_status": response.status,
                "elapsed_seconds": round(time.perf_counter() - started, 3),
                "hypothesis": check.hypothesis,
            }
            if check.name == "ollama_short_prompt":
                text = llm.extract_text(body.get("response", ""))
                result.update({
                    "response": text,
                    "response_chars": len(text),
                    "empty_response": not bool(text.strip()),
                    "done_reason": body.get("done_reason"),
                    "prompt_eval_count": body.get("prompt_eval_count"),
                    "eval_count": body.get("eval_count"),
                })
                if not text.strip():
                    result["status"] = "error"
                    result["error"] = {
                        "type": "EmptyCompletion",
                        "message": "Ollama completed without visible response text.",
                    }
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as error:
            result = {
                "status": "error",
                "elapsed_seconds": round(time.perf_counter() - started, 3),
                "hypothesis": check.hypothesis,
                "error": {"type": type(error).__name__, "message": str(error)},
            }
        results.append({"check": check.name, **result})
        print(f"Smoke {check.name}: {result['status']}", flush=True)
    return results


def _gemma_turn(text: str) -> str:
    """Use the chat-turn tokens shown in the RollMind model documentation."""
    return f"<start_of_turn>user\n{text}<end_of_turn>\n<start_of_turn>model\n"


def _replace_block(prompt: str, start_marker: str, end_marker: str, replacement: str) -> str:
    start = prompt.find(start_marker)
    if start < 0:
        return prompt
    end = prompt.find(end_marker, start + len(start_marker))
    if end < 0:
        raise ValueError(f"Could not find prompt boundary {end_marker!r}.")
    return prompt[:start] + replacement + prompt[end:]


def _without_class_context(prompt: str) -> str:
    end_marker = (
        APP_PROMPT_MARKERS["srd_context"]
        if APP_PROMPT_MARKERS["srd_context"] in prompt
        else APP_PROMPT_MARKERS["character_sheet"]
    )
    return _replace_block(
        prompt,
        APP_PROMPT_MARKERS["class_context"],
        end_marker,
        "=== RULES CONTEXT ===\n(no class context supplied)\n\n",
    )


def _without_srd_context(prompt: str) -> str:
    return _replace_block(
        prompt,
        APP_PROMPT_MARKERS["srd_context"],
        APP_PROMPT_MARKERS["character_sheet"],
        "",
    )


def _without_character_sheet(prompt: str) -> str:
    return _replace_block(
        prompt,
        APP_PROMPT_MARKERS["character_sheet"],
        APP_PROMPT_MARKERS["scenario"],
        "=== CHARACTER SHEET ===\n(no character sheet supplied)\n\n",
    )


def _without_spell_text(prompt: str) -> str:
    return _replace_block(
        prompt,
        APP_PROMPT_MARKERS["spell_text"],
        APP_PROMPT_MARKERS["output_requirements"],
        "(full spell descriptions omitted; legal spell names remain)\n\n",
    )


def _minimal_context(prompt: str) -> str:
    prompt = _without_class_context(prompt)
    prompt = _without_srd_context(prompt)
    prompt = _without_character_sheet(prompt)
    return _without_spell_text(prompt)


def _probes(prompt: str, suite: str) -> list[Probe]:
    probes = []
    if suite in ("all", "protocol"):
        probes.extend((
            Probe(
                "readme_generate_plain",
                "generate",
                README_PROMPT,
                hypothesis="Baseline against the model card's short example.",
            ),
            Probe(
                "readme_generate_gemma_turn",
                "generate",
                _gemma_turn(README_PROMPT),
                hypothesis="Tests whether explicit Gemma turn markers are required.",
            ),
            Probe(
                "readme_chat_message",
                "chat",
                README_PROMPT,
                hypothesis="Uses Ollama chat messages with the model's message template.",
            ),
            Probe(
                "app_generate_plain",
                "generate",
                prompt,
                app_recommendation=True,
                hypothesis="Exact application prompt and current generate transport.",
            ),
            Probe(
                "app_generate_gemma_turn",
                "generate",
                _gemma_turn(prompt),
                app_recommendation=True,
                hypothesis="Tests explicit Gemma turn markers on the full prompt.",
            ),
            Probe(
                "app_chat_message",
                "chat",
                prompt,
                app_recommendation=True,
                hypothesis="Tests the full app prompt using Ollama chat messages.",
            ),
        ))

    if suite in ("all", "context"):
        probes.extend((
            Probe(
                "app_without_class_context",
                "generate",
                _without_class_context(prompt),
                app_recommendation=True,
                hypothesis="Tests whether the large class-rules block distracts or truncates.",
            ),
            Probe(
                "app_without_srd_context",
                "generate",
                _without_srd_context(prompt),
                app_recommendation=True,
                hypothesis="Tests whether scenario-specific SRD retrieval hurts or helps.",
            ),
            Probe(
                "app_without_character_sheet",
                "generate",
                _without_character_sheet(prompt),
                app_recommendation=True,
                hypothesis="Tests whether the character sheet is a harmful prompt load.",
            ),
            Probe(
                "app_without_spell_descriptions",
                "generate",
                _without_spell_text(prompt),
                app_recommendation=True,
                hypothesis="Keeps legal names but removes retrieved spell-document text.",
            ),
            Probe(
                "app_minimal_context",
                "generate",
                _minimal_context(prompt),
                app_recommendation=True,
                hypothesis=(
                    "Retains the scenario, eligible spell names, and output contract; "
                    "removes character and retrieved-document text."
                ),
            ),
        ))
        for num_ctx in (8192, 16384, 32768):
            probes.append(Probe(
                f"app_num_ctx_{num_ctx}",
                "generate",
                prompt,
                app_recommendation=True,
                num_ctx=num_ctx,
                hypothesis=(
                    "Tests whether Ollama's default context window is too small; "
                    "all other inputs are held constant."
                ),
            ))
    return probes


def _new_client(probe: Probe, model_spec, temperature: float):
    if model_spec.provider != "ollama":
        env = dict(os.environ)
        env["LLM_PROVIDER"] = model_spec.provider
        env["LLM_MODEL"] = model_spec.model
        return llm.build_llm(env, temperature=temperature)
    options = {
        "model": model_spec.model,
        "temperature": temperature,
    }
    if probe.num_ctx is not None:
        options["num_ctx"] = probe.num_ctx
    if probe.protocol == "chat":
        from langchain_ollama import ChatOllama

        return ChatOllama(**options)
    from langchain_ollama import OllamaLLM

    return OllamaLLM(**options)


def _stream_response(client, prompt: str, protocol: str) -> dict:
    started = time.perf_counter()
    first_token_at = None
    pieces = []
    backend_metadata = {}

    try:
        if llm.client_provider(client) != "ollama":
            def on_token(text: str) -> None:
                nonlocal first_token_at
                if text and first_token_at is None:
                    first_token_at = time.perf_counter()
                if text:
                    pieces.append(text)

            answer = llm.invoke(client, prompt, on_token=on_token)
            if not pieces:
                pieces.append(answer)
        elif protocol == "generate":
            from langchain_core.callbacks import BaseCallbackHandler

            class FirstTokenHandler(BaseCallbackHandler):
                def on_llm_new_token(self, token: str, **kwargs) -> None:
                    nonlocal first_token_at
                    if token and first_token_at is None:
                        first_token_at = time.perf_counter()

            result = client.generate([prompt], callbacks=[FirstTokenHandler()])
            generation = result.generations[0][0]
            text = llm.extract_text(generation)
            if text:
                pieces.append(text)
            generation_info = getattr(generation, "generation_info", None)
            if isinstance(generation_info, dict):
                backend_metadata.update(generation_info)
        else:
            for chunk in client.stream(prompt):
                content = getattr(chunk, "content", None)
                text = (
                    llm.extract_text(content)
                    if content is not None
                    else llm.extract_text(getattr(chunk, "text", ""))
                )
                if text:
                    if first_token_at is None:
                        first_token_at = time.perf_counter()
                    pieces.append(text)
                metadata = (
                    getattr(chunk, "generation_info", None)
                    or getattr(chunk, "response_metadata", None)
                )
                if isinstance(metadata, dict):
                    backend_metadata.update(metadata)
    except Exception as error:
        return {
            "status": "error",
            "elapsed_seconds": round(time.perf_counter() - started, 3),
            "time_to_first_token_seconds": (
                round(first_token_at - started, 3) if first_token_at else None
            ),
            "partial_response": "".join(pieces),
            "error": {"type": type(error).__name__, "message": str(error)},
            "backend_metadata": _selected_metadata(backend_metadata),
        }

    answer = "".join(pieces)
    if not answer.strip():
        return {
            "status": "error",
            "elapsed_seconds": round(time.perf_counter() - started, 3),
            "time_to_first_token_seconds": (
                round(first_token_at - started, 3) if first_token_at else None
            ),
            "error": {
                "type": "EmptyCompletion",
                "message": "The provider completed without visible response text.",
            },
            "backend_metadata": _selected_metadata(backend_metadata),
        }

    elapsed = time.perf_counter() - started
    return {
        "status": "complete",
        "elapsed_seconds": round(elapsed, 3),
        "time_to_first_token_seconds": (
            round(first_token_at - started, 3) if first_token_at else None
        ),
        "response_chars": len(answer),
        "response": answer,
        "backend_metadata": _selected_metadata(backend_metadata),
    }


def _selected_metadata(metadata: dict) -> dict:
    keys = (
        "done_reason",
        "prompt_eval_count",
        "eval_count",
        "total_duration",
        "load_duration",
        "prompt_eval_duration",
        "eval_duration",
    )
    selected = {key: metadata[key] for key in keys if key in metadata}
    for key in ("total_duration", "load_duration", "prompt_eval_duration", "eval_duration"):
        value = selected.get(key)
        if isinstance(value, (int, float)):
            selected[f"{key}_seconds"] = round(value / 1_000_000_000, 3)
    return selected


def _checks(response: str, probe: Probe, case, case_input: dict) -> dict:
    if probe.app_recommendation:
        return _quality_checks(response, case, case_input)
    lowered = response.casefold()
    checks = {
        "nonempty": {"passed": bool(response.strip())},
        "rollmind_refusal_absent": {
            "passed": not any(marker in lowered for marker in REFUSAL_MARKERS),
        },
    }
    if probe.name == "task_rules_question":
        checks["grappled_rule_terms"] = {
            "passed": any(term in lowered for term in ("condition", "speed", "attack roll")),
        }
    elif probe.name == "task_spell_choice":
        checks["allowed_spell_named"] = {
            "passed": any(term in lowered for term in ("blade ward", "booming blade", "fire bolt")),
        }
    elif probe.name == "task_one_book":
        checks["book_pick_terms"] = {
            "passed": sum(term in lowered for term in (
                "blade ward", "booming blade", "fire bolt", "find familiar", "speak with animals",
            )) >= 3,
        }
    else:
        checks["fireball_response"] = {
            "passed": any(term in lowered for term in ("fireball", "8d6", "fire damage")),
        }
    return checks


def _output_path(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return (
        config.CACHE_DIR_PATH / "evals" / "rollmind-diagnostics"
        / f"run-{timestamp}.json"
    )


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    selected_models = [
        model for model in MODELS
        if args.model == "all" or model.name == args.model
    ]
    case = next(case for case in SCENARIOS if case.name == args.case)

    smoke_results = []
    if not args.skip_smoke and args.suite in ("all", "smoke"):
        for model_spec in selected_models:
            smoke_results.extend(
                {
                    "model": model_spec.model,
                    **result,
                }
                for result in _smoke_checks(
                    model_spec.model, args.ollama_host, args.timeout,
                )
            )
    if args.suite == "smoke":
        output_path = _output_path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 2,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "suite": args.suite,
            "ollama_host": args.ollama_host,
            "models": [asdict(spec) for spec in selected_models],
            "smoke_checks": smoke_results,
        }
        output_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        output_path.chmod(0o600)
        print(f"Saved diagnostics to {output_path}")
        return 0

    try:
        character = characters.load_character_data(args.character)
        db = indexing.ensure_db()
        case_input = _case_input(db, character, case)
    except Exception as error:
        print(f"Could not prepare diagnostic inputs: {error}", file=sys.stderr)
        return 2

    probes = (
        _task_probes(case_input["prompt"])
        if args.suite == "task"
        else _scaling_probes(case_input["prompt"])
        if args.suite == "scaling"
        else _probes(case_input["prompt"], args.suite)
    )
    if args.probe:
        available = {probe.name for probe in probes}
        unavailable = [name for name in args.probe if name not in available]
        if unavailable:
            print(
                f"Probe(s) not included in the {args.suite!r} suite: "
                f"{', '.join(unavailable)}",
                file=sys.stderr,
            )
            return 2
        probes = [probe for probe in probes if probe.name in args.probe]
    if args.repeats < 1:
        print("--repeats must be at least 1", file=sys.stderr)
        return 2
    results = []
    for model_spec in selected_models:
        for probe in probes:
            for repeat in range(1, args.repeats + 1):
                prompt_chars = len(probe.prompt)
                entry = {
                    "model": asdict(model_spec),
                    "probe": probe.name,
                    "repeat": repeat,
                    "protocol": probe.protocol,
                    "hypothesis": probe.hypothesis,
                    "temperature": args.temperature,
                    "num_ctx": probe.num_ctx,
                    "prompt_chars": prompt_chars,
                    "prompt_tokens_estimate_chars_div_4": math.ceil(prompt_chars / 4),
                    "status": "not_run",
                    "prompt": probe.prompt,
                }
                if not args.dry_run:
                    print(
                        f"Running {model_spec.name}: {probe.name} "
                        f"(repeat {repeat}/{args.repeats})...",
                        flush=True,
                    )
                    try:
                        client = _new_client(probe, model_spec, args.temperature)
                        outcome = _stream_response(client, probe.prompt, probe.protocol)
                    except Exception as error:
                        outcome = {
                            "status": "error",
                            "error": {"type": type(error).__name__, "message": str(error)},
                        }
                    entry.update(outcome)
                    if outcome["status"] == "complete":
                        checks = _checks(outcome["response"], probe, case, case_input)
                        entry["quality_checks"] = checks
                        entry["quality_score"] = round(
                            sum(item["passed"] for item in checks.values()) / len(checks),
                            3,
                        )
                        print(
                            f"  {entry['elapsed_seconds']}s; "
                            f"quality checks {entry['quality_score']:.0%}; "
                            f"{outcome['backend_metadata']}",
                            flush=True,
                        )
                    else:
                        entry["quality_score"] = None
                        print(f"  failed: {entry['error']}", flush=True)
                results.append(entry)

    output_path = _output_path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(output_fd, "w", encoding="utf-8") as output_file:
        output_path.chmod(0o600)
        json.dump({
            "schema_version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "suite": args.suite,
            "repeats": args.repeats,
            "ollama_host": args.ollama_host,
            "smoke_checks": smoke_results,
            "case": case.name,
            "character": args.character,
            "embedding_model": config.EMBEDDING_MODEL,
            "models": [asdict(spec) for spec in selected_models],
            "retrieved_documents": case_input["retrieved_documents"],
            "character_sheet": case_input["character_sheet"],
            "class_rules_context_chars": len(case_input["class_rules_context"]),
            "character_sheet_chars": len(case_input["character_sheet"]),
            "scenario_prompt": case_input["scenario"],
            "probes": results,
            "quality_note": (
                "Keyword and structure checks are diagnostic signals, not semantic "
                "judgments of rules accuracy or tactical quality."
            ),
        }, output_file, ensure_ascii=False, indent=2)
        output_file.write("\n")
    print(f"Saved diagnostics to {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
