# Contextual prompt evals

Scoring for the contextual menu's prompts, so a prompt change is measurable instead of a
matter of opinion.

```bash
# what the app does, every case, no model call - assemble, check attachments, print sizes
.venv/bin/python -m evals.run --dry-run

# one variant against every case, with the real model
.venv/bin/python -m evals.run --variant required --character lois

# does dropping the character block actually cost anything?
.venv/bin/python -m evals.run --variant required,no-character-context --character lois

# see the prompt that is being scored
.venv/bin/python -m evals.run --case named-spells-are-read --dry-run --show-prompt

# keep the raw answers for a diff between two branches
.venv/bin/python -m evals.run --variant all --json /tmp/before.json
```

## Scenario/model harness

`scenario_harness.py` compares the local Ollama models against the same real
character-specific spell pool, class context, retrieved SRD sections, spell documents,
and `prompts.full_prompt()` used by recommendations. The default matrix is three
scenarios by three models: RollMind, its base Gemma 3 12B counterpart, and the configured
Qwen 3.5 4B model.

```bash
# Assemble and save the real prompts and retrieved context; do not generate answers
.venv/bin/python -m evals.scenario_harness --dry-run

# Run the full model/scenario matrix at the same temperature
.venv/bin/python -m evals.scenario_harness --temperature 0.3

# Narrow a run or inspect its prompt/response in the terminal
.venv/bin/python -m evals.scenario_harness --model rollmind --case grappled-ally
.venv/bin/python -m evals.scenario_harness --case rust-monster --dry-run --show-prompt
```

Each model/scenario call records elapsed time, time to first streamed text, response
throughput, the full response, and deterministic checks for book count, complete pick
lists, spell-pool eligibility, scenario-keyword relevance, and the known RollMind refusal.
These checks are a transparent regression signal, **not** a semantic judge of tactical
quality or rules accuracy. Inspect the saved response for that.

Results default to `.cache/evals/scenario-harness/`, including the full prompt, character
sheet text, retrieved documents, and responses. Keep that output local: it may contain
personal character data. `--dry-run` skips generation-model calls, but still uses the real
index and embedding-backed retrieval. Missing/unavailable models are recorded per matrix
entry and do not stop the remaining calls.

## RollMind diagnostics

The task suite narrows the failure from a short rules question to the complete application job:

```bash
# Rules question -> one spell choice -> one book -> full three-book task
.venv/bin/python -m evals.rollmind_diagnostics --suite task --model rollmind

# Repeat the same ladder to compare cold/warm behavior and latency variance
.venv/bin/python -m evals.rollmind_diagnostics --suite task --model gpt-5.6-luna --repeats 3
.venv/bin/python -m evals.rollmind_diagnostics --suite task --model qwen3:4b --repeats 3
```

Each task records deterministic non-empty/refusal checks, task-specific structural signals,
latency, time to first token, and Ollama prompt/evaluation token counts. The task suite is
particularly useful for models that answer ordinary rules questions but refuse the application
workflow.

Start with the cheap smoke suite; it does not load the application index or send the large
recommendation prompt:

```bash
# Check that Ollama is reachable, the model is installed, and it answers "OK"
.venv/bin/python -m evals.rollmind_diagnostics --suite smoke

# Probe another installed model or a non-default Ollama host
.venv/bin/python -m evals.rollmind_diagnostics --suite smoke --model qwen3:4b
.venv/bin/python -m evals.rollmind_diagnostics --suite smoke --ollama-host http://127.0.0.1:11434
```

The smoke result records the HTTP error, completion reason, prompt/evaluation counts, and
response text. If those pass, continue with the transport and context probes below.

The scenario run on 2026-11-21 captured the same 176-character out-of-domain refusal from
RollMind for all three ~39–40K-character recommendation prompts. In that run, Qwen 3
completed the book structure and legal-pick checks, while Qwen 3.5 returned an empty
completion for every case. The diagnostics below vary one transport or context factor at a
time to find where RollMind's refusal begins:

```bash
# Compare the model-card example through plain generation, Gemma turn markers, and chat
.venv/bin/python -m evals.rollmind_diagnostics --suite protocol

# Test context-block ablations and explicit Ollama context sizes
.venv/bin/python -m evals.rollmind_diagnostics --suite context

# Run all probes against RollMind and the configured Qwen controls
.venv/bin/python -m evals.rollmind_diagnostics --suite all --model all

# Inspect the exact prompt variants and retrieved documents without model calls
.venv/bin/python -m evals.rollmind_diagnostics --suite all --dry-run
```

The model card's example explicitly wraps a user turn in Gemma tokens. The installed
RollMind Modelfile template iterates chat messages, whereas the application's configured
`OllamaLLM` calls Ollama's generate endpoint with a plain prompt string. The protocol suite
compares the documented short example and the full app prompt over generate, explicit
Gemma-turn, and chat-message paths. This is a hypothesis to test, not yet a confirmed root
cause.

The current comparison matrix includes RollMind, Qwen 3.5 4B, Qwen 3 4B, OpenRouter
`openai/gpt-5.6-luna`, and Ollama `hf.co/mradermacher/dnd-unified-1.5b-GGUF:Q4_K_M`.
OpenRouter runs require the configured API key and are recorded as per-model failures when
unavailable.

The context suite compares the full prompt with class rules, SRD context, character sheet,
and spell descriptions removed individually, then holds the prompt fixed while setting
`num_ctx` to 8192, 16384, and 32768. Ollama's model metadata reports a 131072-token maximum,
but that does not establish the context size used by a particular runtime request. Where
Ollama returns usage data, the output records `prompt_eval_count`, `eval_count`, and timing
metadata to distinguish a context limit from a generation refusal. The character sheet and
prompt variants are included in private JSON output under `.cache/evals/`.

The index currently uses `nomic-embed-text` for every answering model. Embeddings select
which SRD/spell text is supplied; they do not condition the model directly. The saved
retrieved-document list plus the SRD/spell-text ablations help determine whether bad
retrieval is contributing, without rebuilding or mutating the user's Chroma index.

### Current evidence

The protocol suite established that RollMind can answer the model-card example through
plain generation, explicit Gemma turn markers, and chat. The full application prompt
returned the same refusal through all three paths, so transport formatting alone is not
the root cause.

The first live context probes narrowed the result further:

| Probe                             | Prompt estimate | `prompt_eval_count` | Result       |
| --------------------------------- | --------------: | ------------------: | ------------ |
| Minimal application context       |    ~2.3K tokens |               2,541 | Same refusal |
| Full prompt with `num_ctx=16,384` |     ~10K tokens |              11,347 | Same refusal |

The runtime context ceiling was therefore a real contributing risk in the original
request (the default path reported about 4,099 evaluated prompt tokens for a ~10K-token
prompt), but increasing it does **not** remove the refusal. The hypothesis that context
truncation is the sole cause is rejected. The remaining high-value experiments are the
block ablations and a prompt-format/content comparison against the model-card example:
RollMind appears to reject the application's recommendation task or prompt shape even
when the full input fits in the runtime context.

`app_minimal_context` is intentionally retained as a control: it shows that reducing
retrieved context and character/class material does not make this task acceptable to the
fine-tuned model. `prompt_eval_count` and other Ollama timings are captured for generate
probes as well as chat probes, so later runs can distinguish truncation from model-level
refusal without relying on character-count estimates alone.

### Incremental task comparison results

The cross-model task run is recorded in `.cache/evals/rollmind-diagnostics/run-20261207T020002Z.json`.
The quality score is a deterministic diagnostic signal, not a semantic judge:

| Model            | Rules question |    One spell |     One book |       Three books | Timing pattern                                         |
| ---------------- | -------------: | -----------: | -----------: | ----------------: | ------------------------------------------------------ |
| RollMind         |   100% / 22.7s | 100% / 10.4s | 100% / 10.5s |       20% / 17.6s | Works on small tasks, fixed refusal on full task       |
| Qwen 3 4B        |   100% / 15.2s |  100% / 8.8s |  100% / 8.8s |       80% / 14.2s | Best local full-task result in this run                |
| Qwen 3.5 4B      | empty / 64–69s |  empty / 69s |  empty / 68s |       empty / 38s | HTTP 200 but no visible response                       |
| D&D Unified 1.5B |   100% / 25.1s |  100% / 3.3s | 100% / 25.4s |       40% / 45.1s | Responds, but long and weaker on full structure        |
| GPT-5.6 Luna     |   100% / 18.6s |  100% / 5.0s |  100% / 1.8s |      100% / 43.1s | Best task quality; remote latency varies substantially |
| Gemini 3.5 Flash |              — |            — |            — |  **100% / 24.9s** | Fast, complete scenario result                         |
| MiniMax M2.5     |              — |            — |            — | **100% / 103.6s** | Complete but unsuitable for interactive latency        |
| Qwen 3.5 Plus    |              — |            — |            — | **100% / 191.3s** | Complete but extremely slow for this workload          |

The Luna-only result is recorded in `.cache/evals/rollmind-diagnostics/run-20261207T021334Z.json`.
Unlike the earlier invalid run, this test confirmed `OpenRouter (openai/gpt-5.6-luna)` and
received HTTP 200 responses for all four tasks. The probe currently uses the non-streaming
provider path, so its time-to-first-token field is not meaningful; total elapsed time is
reliable. The first rules question took 18.6 seconds, while the one-book task took 1.8 seconds.

A controlled Luna scaling run (`run-20261207T045648Z.json`) separates the costs more clearly:

| Probe                                | Prompt chars | Output chars |   Time | Quality |
| ------------------------------------ | -----------: | -----------: | -----: | ------: |
| Full context, one book               |       37,167 |          478 | 12.4 s |     80% |
| Full context, three names-only books |       37,147 |          418 |  8.1 s |    100% |
| Full context, three short books      |       37,167 |          857 | 18.8 s |    100% |
| Full context, three full books       |       39,061 |        5,151 | 32.0 s |    100% |
| Minimal context, three short books   |        7,157 |          941 | 11.8 s |    100% |

This confirms that three books are not simply three times a one-book call. The full prompt
processing cost is about 8–12 seconds, while longer output and planning add most of the rest:
three names-only books took 8.1 seconds, three short books 18.8 seconds, and full prose 32.0
seconds. Removing most context reduced the short three-book result from 18.8 to 11.8 seconds.
The original 31.5-second result is therefore expected: it combines a large prompt, global
three-book selection, and roughly 5,000 characters of generated prose.

A three-repeat Luna run (`run-20261207T044610Z.json`) showed stable task-dependent latency:
three rules questions took 12.4–14.2 seconds, spell choices 3.4–4.0 seconds, one-book tasks
2.7–5.9 seconds, and full three-book tasks 28.1–32.2 seconds. Every response passed its
available deterministic checks. This points to output/reasoning workload and prompt/task shape,
not a one-off cold start, as the main source of latency. The full task is roughly 8–12 times
slower than the one-book task, so streaming should improve perceived wait but will not remove
the underlying generation cost.

The new OpenRouter scenario runs are recorded at:

- `run-20261207T050016Z.json` — Gemini 3.5 Flash, 24.9 seconds, quality 100%
- `run-20261207T050135Z.json` — MiniMax M2.5, 103.6 seconds, quality 100%
- `run-20261207T050302Z.json` — Qwen 3.5 Plus, 191.3 seconds, quality 100%

These are one-run results on the same `grappled-ally` scenario and should be treated as
indicative rather than a cost benchmark. The harness currently records elapsed time and quality
but not provider price metadata. The result confirms the task-boundary diagnosis. RollMind and D&D Unified can answer small
D&D or book-shaped prompts, while Qwen 3 and Luna provide useful full-application behavior;
Qwen 3.5's empty completions are a separate model/runtime issue. The next benchmark improvement is to separate retrieval from generation:
use the 2024 SRD QA dataset as a provenance-rich rules suite, measure passage/document recall
before calling a model, and keep recommendation-task scores separate.

## 2024 SRD QA benchmark candidate

The Hugging Face dataset [`datapizza-ai-lab/dnd5e-srd-qa`](https://huggingface.co/datasets/datapizza-ai-lab/dnd5e-srd-qa)
is a separate rules-grounding benchmark, not a replacement for these recommendation cases.
The inspected revision contains 56 test examples (25 easy and 31 medium), each with a question,
answer, one or more passages, source document paths, and character offsets. It is derived from
2024 SRD 5.2.1 and marked CC BY 4.0. Its answers may contain errors, so treat it as a
provenance-rich regression set rather than unquestionable ground truth.

A future `evals/rules_qa.py` should pin the dataset revision, preserve attribution, and measure
retrieval before generation: document hit rate, passage/range overlap, and multi-passage recall.
Generation scoring should separately track answer correctness, context use, provenance, and
abstention. Keep this suite isolated from Book of Shadows recommendation scores and record the
source URL, revision, license, and edition in result JSON.

## Model-role guidance

Use separate evaluation criteria for the two configured model roles:

- **Reasoning model:** full Book of Shadows generation; prioritize legal picks, complete
  structure, scenario relevance, grounded rules use, and total latency.
- **Fast model:** one-line spell scaling and contextual notes; prioritize concise correctness,
  empty-completion rate, and latency. Do not score it with the full recommendation rubric.

Current evidence suggests GPT-5.6 Luna and Gemini 3.5 Flash are strong remote reasoning
candidates, while Qwen 3 4B is the strongest local reasoning candidate tested. D&D Unified
1.5B is suitable only for experiments with short D&D prompts: it was quick for one spell but
slow and weaker on the full task. Qwen 3.5 4B returned HTTP 200 with empty completions across
the task ladder, so it should not be the fast default until its hidden-reasoning/token-budget
behavior is fixed. Keep separate token caps for the two roles, and always record the effective
provider/model because fallback can invalidate a comparison.

## 2024 SRD QA benchmark

Run the provenance-rich Hugging Face QA benchmark separately from recommendation evals. It
pins the dataset revision, uses the existing SRD index, reports document and passage retrieval
metrics before any generation, and preserves each row's passages, source paths, offsets, and
reference answer in a mode-600 JSON result. Generation is optional and scored as a separate
set of model runs; no credentials are written.

```bash
# Retrieval-only (no model call)
.venv/bin/python -m evals.rules_qa --config easy --dry-run

# All 56 rows against one configured local/OpenRouter model
.venv/bin/python -m evals.rules_qa --config all --model qwen3:4b --output rules-qa.json
```

The dataset is D&D 5.2.1 SRD (2024), CC BY 4.0. The script uses stdlib `urllib`/`json`; the
pinned revision and source URL are included in every result. Retrieval metrics are not answer
correctness metrics, and generation output should be reviewed separately.

## Why it is shaped like this

**The cases are real sessions, not inventions.** Several are cases the app used to get
wrong, which is the point: an eval whose cases all pass already measures nothing.

**The checks are substrings, and that is deliberate.** A model-graded rubric would be smoother
and would also be a second model's opinion, so a prompt change could score better by pleasing
the grader. These checks can only be satisfied by producing the fact - `1d6` for Thorn Whip's
base damage is in that spell's text and nowhere else in the SRD, so only actually reading the
attached document can produce it.

**Attachments are checked before the model runs.** An answer that is right about a spell it
was never given looks exactly like a good answer, so nothing in the answer text can reveal it.
`must_attach` is checked against the assembled prompt instead.

**A dry run prints no score.** The numbers it does produce are attachment checks; a "0.57"
beside a variant that was never asked anything would be a lie the reader cannot detect. It
prints `(dry)` and says so.

## Variants

| Variant                | What it changes                                                                            |
| ---------------------- | ------------------------------------------------------------------------------------------ |
| `required`             | Nothing - it _is_ `backend.libs.prompts`. The baseline.                                    |
| `treat-as-quoted`      | Tells the model to quote, and hides the book's paragraph.                                  |
| `no-character-context` | Drops the class context, which is most of the prompt.                                      |
| `no-selection-context` | Drops the book's paragraph; measures whether it helps or distracts.                        |
| `no-attachments`       | The control: the shape that produced _"the retrieved SRD text does not cover Thorn Whip"_. |
| `attachments-only`     | Drops retrieval entirely; tests whether it buys anything once documents are attached.      |

Every block a variant switches off is **physically absent** from the prompt it builds -
`evals/variants.py` assembles from `Blocks` rather than trusting a label. A variant that
claimed to omit a block while still emitting it would produce numbers that look like evidence
and are not.

## Adding a case

Record it from a session where the answer was wrong or thin, put the **fact only the attached
document carries** in `must_mention`, and write `why` so a failure report says what broke. A
case without a reason attached is not actionable when it starts failing.

## This is not `pytest`

`evals/` is a development tool: it calls a model and costs time or money, and `backend/` must
never import it. The deterministic half of this behaviour - mention resolution, prompt block
assembly, the retrieval cascade - belongs in `tests/`, and is tested there.
