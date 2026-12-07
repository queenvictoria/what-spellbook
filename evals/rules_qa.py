"""Evaluate retrieval and generation against the 2024 SRD QA dataset.

This is an opt-in development tool.  It downloads only the pinned Hugging Face JSON
files, uses the application's SRD index, and never writes credentials to its output.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.request import Request, urlopen

from backend.libs import config, indexing, llm, search
from evals.scenario_harness import MODELS

DATASET = "datapizza-ai-lab/dnd5e-srd-qa"
REVISION = "656d81fa82987d9286fd077f025e4b575db148f2"
DATASET_URL = f"https://huggingface.co/datasets/{DATASET}"
RAW_URL = f"https://huggingface.co/datasets/{DATASET}/resolve/{REVISION}"
LICENSE = "CC-BY-4.0"
EDITION = "D&D 5.2.1 SRD (2024)"


def _args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark 2024 SRD QA retrieval and generation.")
    parser.add_argument("--config", choices=("easy", "medium", "all"), default="all")
    parser.add_argument("--model", choices=("all", *(m.name for m in MODELS)), default="all")
    parser.add_argument("--dry-run", action="store_true", help="Retrieve and score context, but call no model.")
    parser.add_argument("--output", type=Path, help="JSON output path (default: .cache/evals/rules-qa/...).")
    return parser.parse_args(argv)


def _load_config(name: str) -> list[dict]:
    url = f"{RAW_URL}/{name}.json"
    request = Request(url, headers={"User-Agent": "what-loadout-rules-qa/1"})
    with urlopen(request, timeout=60) as response:
        data = json.load(response)
    if not isinstance(data, list):
        raise ValueError(f"Dataset config {name!r} was not a JSON array")
    return data


def _rows(config_name: str) -> list[dict]:
    names = ("easy", "medium") if config_name == "all" else (config_name,)
    rows = []
    for name in names:
        for row in _load_config(name):
            if not isinstance(row, dict):
                raise ValueError(f"Dataset config {name!r} contains a non-object row")
            # Keep the source row intact: passages, paths, offsets, and ids are benchmark evidence.
            rows.append({"config": name, "row": row})
    return rows


def _text(value) -> str:
    return value if isinstance(value, str) else str(value or "")


def _passage_rows(row: dict) -> list[dict]:
    value = row.get("passages") or row.get("contexts") or row.get("evidence") or []
    if isinstance(value, str):
        return [{"content": value}]
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _paths(row: dict) -> list[str]:
    passage_paths = [item["document_path"] for item in _passage_rows(row)
                     if isinstance(item.get("document_path"), str)]
    if passage_paths:
        return passage_paths
    for key in ("document_paths", "source_documents", "documents", "document_path", "source_document", "source"):
        value = row.get(key)
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return [_text(item) for item in value]
    return []


def _passages(row: dict) -> list[str]:
    return [_text(item.get("content") or item.get("text")) for item in _passage_rows(row)]


def _offsets(row: dict):
    passage_offsets = [
        {key: item[key] for key in ("start_char", "end_char") if key in item}
        for item in _passage_rows(row)
        if "start_char" in item or "end_char" in item
    ]
    if passage_offsets:
        return passage_offsets
    for key in ("offsets", "character_offsets", "passage_offsets", "source_offsets"):
        if key in row:
            return row[key]
    return None


def _tokens(value: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", value.casefold()))


def _path_match(expected: str, actual: str | None) -> bool:
    if not actual:
        return False
    a = expected.replace("\\", "/").casefold()
    b = actual.replace("\\", "/").casefold()
    return a == b or a.endswith("/" + b) or b.endswith("/" + a) or Path(a).name == Path(b).name


def _overlap(expected: str, actual: str) -> float:
    wanted, got = _tokens(expected), _tokens(actual)
    return len(wanted & got) / len(wanted) if wanted else 0.0


def _retrieve(db, question: str) -> dict:
    result = search.search(db, question, mode="vector", limit=10, doc_type="srd")
    hits = []
    for hit in result.hits:
        hits.append({
            "name": hit.name, "document": hit.document, "slug": hit.slug,
            "text": hit.text, "distance": hit.distance,
        })
    return {"hits": hits, "distance": result.hits[0].distance if result.hits else None}


def _retrieval_metrics(row: dict, retrieved: dict) -> dict:
    expected_paths = _paths(row)
    expected_passages = _passages(row)
    hits = retrieved["hits"]
    documents = [h.get("document") for h in hits]
    document_hit = any(_path_match(path, doc) for path in expected_paths for doc in documents)
    overlaps = [max((_overlap(passage, h.get("text", "")) for h in hits), default=0.0)
                for passage in expected_passages]
    return {
        "document_hit": document_hit if expected_paths else None,
        "passage_overlap": round(sum(overlaps) / len(overlaps), 4) if overlaps else None,
        "passages_hit_at_50pct": sum(value >= 0.5 for value in overlaps),
        "passages_expected": len(expected_passages),
        "documents_expected": expected_paths,
    }


def _prompt(question: str, hits: list[dict]) -> str:
    context = "\n\n---\n\n".join(
        f"[{hit.get('document') or 'SRD'} > {hit.get('name')}]\n{hit.get('text', '').strip()}"
        for hit in hits
    )
    return ("Answer the following question using only the supplied 2024 D&D 5.2.1 SRD context. "
            "If it is insufficient, say so. Give a concise answer and do not invent citations.\n\n"
            f"QUESTION:\n{question}\n\nSRD CONTEXT:\n{context}")


def _run_model(client, prompt: str) -> dict:
    started = time.perf_counter()
    try:
        answer = llm.invoke(client, prompt)
    except Exception as error:
        return {"status": "error", "elapsed_seconds": round(time.perf_counter() - started, 3),
                "error": {"type": type(error).__name__, "message": str(error)}}
    return {"status": "complete", "elapsed_seconds": round(time.perf_counter() - started, 3),
            "answer": answer}


def main(argv: list[str] | None = None) -> int:
    args = _args(argv)
    try:
        rows = _rows(args.config)
        db = indexing.ensure_db()
    except Exception as error:
        print(f"Could not prepare benchmark: {error}", file=sys.stderr)
        return 2

    cases = []
    for item in rows:
        row = item["row"]
        question = _text(row.get("question"))
        retrieved = _retrieve(db, question)
        cases.append({
            "config": item["config"],
            "row_id": row.get("id"),
            "question": question,
            "answer": row.get("answer"),
            "passages": _passages(row),
            "document_paths": _paths(row),
            "offsets": _offsets(row),
            "retrieved": retrieved,
            "retrieval_metrics": _retrieval_metrics(row, retrieved),
        })

    selected = [m for m in MODELS if args.model == "all" or m.name == args.model]
    model_details = [{**asdict(model), "temperature": 0.3} for model in selected]
    runs = []
    if not args.dry_run:
        for model in selected:
            env = dict(os.environ)
            env["LLM_PROVIDER"], env["LLM_MODEL"] = model.provider, model.model
            try:
                client = llm.build_llm(env, temperature=0.3)
            except Exception as error:
                for case in cases:
                    runs.append({"row_id": case["row_id"], "model": asdict(model), "status": "error",
                                 "error": {"type": type(error).__name__, "message": str(error)}})
                continue
            for case in cases:
                outcome = _run_model(client, _prompt(case["question"], case["retrieved"]["hits"]))
                runs.append({"row_id": case["row_id"], "model": asdict(model), **outcome})

    output = args.output or (config.CACHE_DIR_PATH / "evals" / "rules-qa" /
                             f"run-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
        "dataset": {"name": DATASET, "url": DATASET_URL, "revision": REVISION,
                     "license": LICENSE, "edition": EDITION, "configs": args.config},
        "dry_run": args.dry_run, "models": model_details, "cases": cases, "generation_runs": runs,
        "metrics_note": "Retrieval metrics are independent of generation; passage overlap is token recall against indexed SRD text.",
    }
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        output.chmod(0o600)
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(f"Saved {'retrieval' if args.dry_run else 'benchmark'} results to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
