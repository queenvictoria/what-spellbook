# What Loadout?

This project is designed to recommend spells to suit a scenario or encounter given a prompt and grounded in a ruleset and spell list.

The first proof-of-concept is for a D&D 5.5e (2024) Celestial Warlock with Pact of the Tome. Pact of the Tome enables rewriting of the spell-book after a short or long rest. And the class combo means spells can be selected from _any class_ if it has the [xxxx?] tag.

Given markdown (or similar) formatted spell lists, a character's level, and any other relevant information, and provided with a prompt (a scenario or encounter) it will recommend the cantrips and spells the new spellbook should contain, a rationale, and a cheatsheet of how to deploy them (possibly in combination with other prepared spells).

This project will store all settings in localstorage exportable to JSON and the cloud. The prompt and scenario history will be stored along with a rating from the player as to how well the recommendation performed (including an updated scenario or encounter prompt).

It will run as a webapp optimised for mobile. The interface should be minimal: character selection and storage, a history of scenarios, an editor for the character.

## Repository layout

A monorepo: one Python package and one npm project, side by side at the root.

```
backend/          the Python package
  libs/             rules, retrieval, prompting, caching - the domain, no printing
  cli/              the terminal front end
  api/              the HTTP front end
  __main__.py       `python -m backend` runs the CLI
frontend/         the npm project
  app/              the React source
context/          rules text injected into the model prompt
  srd/              the vendored 2024 SRD, also indexed into the vector store
  classes/          our own class rules, resolved per character
  DnD-Character-Sheet-Helper/   fetched on demand, gitignored (see its PROVENANCE)
data/             character sheets and the Chroma index (untracked)
scripts/          fetch-context.sh - pulls the gitignored context checkout
tests/            pytest
```

There is no `src/`. Nothing here compiles, so a `src/` root would only have meant inserting
`src/` onto `sys.path` so that `from backend import config` resolved - a directory's _name_
doing work its contents did not. The repo root is the import root instead, which is why
every import is written in full as `backend.libs.<module>`.

Within `backend/`, `libs` is the domain and `cli`/`api` are peers over it. The dependency
direction is one-way and a test enforces it: **`backend/libs` never imports `backend/cli`
or `backend/api`**. That is the whole reason the API could be added without touching the
recommendation logic.

## Sources

5.5e SRD has 339 spells. DNDBeyond 400+ (includes legacy and trademarked spells).

Rules text (`/?`) is grounded in the vendored SRD 5.2.1 Markdown under `context/srd/`,
which is CC-BY-4.0. See `context/srd/PROVENANCE.md` for attribution. The same files are
indexed into the vector store, one row per section, so the rulebook is searchable alongside
the spells.

Rules model calls emit structured `rules_llm_request` and `rules_llm_response` records in the
backend logs. They include the full prompt, retrieved and character context, conversation
history, actual client model/provider, configured temperature, and response. These logs can
contain user-provided questions and conversation text. A cached answer emits a
`rules_llm_cache_hit` record instead and explicitly has no model or prompt, because no model
call occurred. For Ollama, a `null` temperature means the application did not set one and
the provider default is used.

- https://github.com/downfallx/dnd-5e-srd-markdown/blob/master/spells.md
- https://drive.google.com/drive/folders/16T2y1UaSgLQtEBWXmSU3zc0L7L6TKVT8
- https://www.dndbeyond.com/srd
- https://toolsandtaverns.com/spells
- https://dungeonmister.com/guides/classes-in-dungeons-dragons/celestial-warlock-dnd-2024-guide/
- https://www.dndbeyond.com/classes/2190885-warlock#CelestialPatron

### LLM models

- [https://arxiv.org/html/2510.18112v1](Paper on LLMs for DND)
- [https://huggingface.co/ostamand/RollMind-v1-gemma3-12b](Rollmind: 2024 tuned model)

### Fetched, not committed

`context/DnD-Character-Sheet-Helper/` is a checkout of a third-party Obsidian plugin whose
`rulebook/` data covers 2024 rules the SRD lacks - notably the Archfey, Celestial and Great
Old One Warlock subclasses, since the SRD ships only the Fiend Patron. It is **gitignored**
and fetched on demand:

```bash
scripts/fetch-context.sh          # fetch into context/DnD-Character-Sheet-Helper
scripts/fetch-context.sh --check  # verify an existing checkout, fetch nothing
```

The download is pinned to a commit and verified against a SHA-256, so a moved tag or a
re-published tarball fails loudly rather than silently changing the rules text. The backend
reads it **in place** as an optional second rules source (`backend/libs/ionas.py`): the
rules are indexed and searchable under their own `ionas-politis` tag, and the feature simply
does not appear when the folder is absent.
`context/DnD-Character-Sheet-Helper.PROVENANCE.md` records the pin, the licence, what the
source is worth (the SRD ships only one subclass per class) and the verification of its
content against the SRD.

It is ignored rather than left untracked so that `git add -A` cannot turn its nested `.git`
into a **gitlink** - a submodule pointer that commits no content, leaving a fresh clone with
an empty directory and no warning that anything is missing.

### Licensing

Two third-party sources need a notice, and they need different things. The SRD is
**vendored**, so its CC-BY-4.0 attribution travels with the work and applies always. The
optional rulebook is **fetched and read in place**, so its GPL-3.0 notice applies only when
the checkout is installed — a notice for content that is not there would be a claim about a
redistribution that never happened.

`backend/libs/licensing.py` holds both attributions, `GET /api/licensing` serves them, and
`LicensingNotice` renders the installed ones as a footer in the app. `NOTICE.md` is the
long-form record; a test pins its SRD sentence to the module's so the two cannot drift.

**No licence has been chosen for this project's own code**, so there is no root `LICENSE`.
That is a decision still to make, not an oversight.

## Desktop packaging

The local Electron wrapper packages the built React UI and starts the existing FastAPI service as a child process. It does not bundle user data, the vendored/fetched `context/` tree, `.env` files, or secret material. The application version is the semver in [`VERSION`](./VERSION), mirrored by the frontend and Electron manifests and shown in Settings.

From the repository root:

```bash
npm install
npm run dist:linux   # AppImage and deb
npm run dist:win     # NSIS installer and portable executable (run on Windows or with Wine)
```

The generated installers are written to `dist-electron/`. The packaged app expects Python (and the backend dependencies) to be available on the target machine; set `PYTHON` if the interpreter is not `python3`/`python`. Use `npm run electron:local` to open the built local app, or `npm run electron:dev` alongside the existing Vite/API development servers for hot reload.

## Versions

### Front end

Framework: React + Vite + Tailwind v4 + shadcn-style components
Status: working — scenario, history, chats, character, rules and search screens

```bash
cd frontend
npm install
npm run dev            # http://localhost:5173
```

The API must be running first (below). The dev server talks to `http://localhost:8000`
directly rather than proxying, because the API allows that origin explicitly — a proxy
would hide the CORS setup from the dev loop and only fail in a real deployment.
`VITE_API_BASE` overrides the address for a build.

Both ports are overridable, because more than one copy of each may be running on the same
machine. `VITE_PORT` moves the dev server and `FRONTEND_PORT` tells the API which origin to
allow; they must be set to the same value or the browser will block the request. `API_PORT`
is documentation only — uvicorn takes `--port` — and `CORS_ORIGINS` adds any further
origins as a comma-separated list.

```bash
VITE_PORT=5273 VITE_API_BASE=http://localhost:8100 npm run dev
API_PORT=8100 FRONTEND_PORT=5273 uvicorn backend.api.main:get_app --factory --reload \
  --reload-dir backend --reload-dir context --port 8100
```

The dev server is already live: Vite replaces a changed module in place, so an edit to
anything under `frontend/app/` appears without a reload and without losing the scenario
typed into the form. Only the API needs the flag, and only because uvicorn does not watch
by default.

`.vscode/tasks.json` starts both, one terminal each, with `⌘⇧B`. The pairs are `Vite: dev`
and `API: dev` for the default ports, and `Vite: dev (5273)` and `API: dev (8100)` for a
second copy running alongside someone else's.

The one thing the UI is careful about: an answer's `source` is always visible. A `sheet`
answer is read verbatim from the character file and cannot be wrong, a `model` answer is
generated and can be, and a `rules` answer is quoted from the 2024 SRD. Showing one as
another would let a plausible guess look like a recorded fact.

On the Character screen, a D&D Beyond PDF can be parsed by the configured model into a
YAML preview. Review or edit it before saving; the PDF itself is not retained. The API
extracts layout-preserving text with Poppler's `pdftotext`, so install `poppler-utils` on
Debian/Ubuntu systems to enable PDF imports.

A spell mentioned in a book opens in a pull-out drawer rather than navigating away, so the
recommendation stays on screen while you compare. The link is still a real `<a href>` to
`/rules?spell=…`: only an unmodified left click is intercepted, so Ctrl/Cmd/Shift-click and
middle-click still open a new tab. The panel is Base UI's `Drawer` (what shadcn's current
drawer wraps, `@base-ui/react`), which supplies the focus trap, Escape handling and
`aria-*` wiring.

### Backend API

Framework: FastAPI + uvicorn
Status: working

```bash
uvicorn backend.api.main:get_app --factory --reload \
  --reload-dir backend --reload-dir context --port 8000
```

`--reload` is what makes the API live: an edit to a module under `backend/` restarts it
within about a second, and the front end picks up the new routes on its next request with
no restart of its own. The two `--reload-dir` flags matter more than they look. Without
them uvicorn watches the whole repository, and `.cache/` is written on _every run_ — so
each generated book would restart the server, terminating the request that was writing it.
Watching `context/` as well means editing a vendored SRD file or a class context file takes
effect without a manual restart, which is the other half of the rule text this app reads.

Interactive docs are at `http://localhost:8000/docs`. The API contains no logic: every
route validates its input, calls one `SpellbookService` method, and maps the result or a
typed error to a status code. That is what keeps the CLI and the API from drifting apart.

| Endpoint                           | Purpose                                                                   |
| ---------------------------------- | ------------------------------------------------------------------------- |
| `GET /api/health`                  | Liveness, loaded model, index version                                     |
| `GET /api/settings`                | Editable settings and application semver                                 |
| `GET /api/characters`              | Sheet names on disk, for a picker                                         |
| `GET /api/character`               | The loaded sheet                                                          |
| `GET /api/character/ask?question=` | The `/c` command                                                          |
| `GET /api/sheet-keys`              | Every value `/c` can look up                                              |
| `POST /api/scenario`               | Generate, or replay the stored run for the same key                       |
| `GET /api/cached?scenario=`        | The stored run, or `null` — a miss is not an error                        |
| `POST /api/ask?scenario=`          | The `/ask` command                                                        |
| `GET /api/history`                 | Every stored run, newest first                                            |
| `GET /api/runs/{id}`               | One run reopened for reading                                              |
| `POST /api/runs/{id}/rate`         | Record an outcome rating                                                  |
| `GET /api/rules?question=`         | The `/?` command, grounded in the 2024 SRD                                |
| `GET /api/spell?name=`             | One spell's description, for every spell mention in the UI                |
| `GET /api/invocation?name=`        | One Eldritch Invocation, from the SRD's class chapter                     |
| `GET /api/spells`                  | Every name the UI should link — spells and invocations                    |
| `GET /api/srd`                     | The vendored SRD as a table of contents, file by file                     |
| `GET /api/srd/{name}?slug=`        | One section of one SRD file, quoted; omit `slug` for the whole file       |
| `GET /api/class-context`           | Our own class context files, without their text                           |
| `GET /api/class-context/{path}`    | One class context file, quoted; not SRD text                              |
| `GET /api/ionas`                   | The optional rulebook's files, or `[]` when it is not installed           |
| `GET /api/ionas/{name}`            | One rule from the optional rulebook, quoted; not SRD text                 |
| `GET /api/licensing`               | Every third-party source and the attribution it requires                  |
| `GET /api/search`                  | Search the vector index directly, for inspection                          |
| `GET /api/search/facets`           | Every class, school, level and document type the index holds, with counts |
| `WS /api/stream`                   | The long operations above, reporting their stages as they run             |

Errors are mapped deliberately, because the distinction a client acts on is whether
retrying could help:

| Exception                               | Status                                                |
| --------------------------------------- | ----------------------------------------------------- |
| `ValueError`                            | 400 — bad input the caller can fix                    |
| `CharacterNotFound`, `RulesUnavailable` | 404                                                   |
| `CharacterNotLoaded`                    | 409                                                   |
| `NoEligibleSpells`                      | 422 — the rules allow no picks; retrying is pointless |
| `EmptyCompletion`                       | 502 — the model returned nothing; retrying may help   |
| `LLMUnavailable`                        | 503                                                   |

### Streaming: one socket, and the stages are reported rather than guessed

Every endpoint above returns the whole answer, so a client only knows a stage has changed
by watching a clock. `WS /api/stream` runs the five operations that take seconds —
`scenario`, `refine`, `character`, `rules` and `selection` — and forwards the stage the
service is actually in, because the service already announces them for the CLI. During a
model call it also forwards text chunks as they arrive.

```jsonc
{"id": "op-1", "op": "scenario", "scenario": "A rust monster eats the armour."}

{"type": "start",  "id": "op-1", "op": "scenario",
 "stages": ["retrieval", "prompt", "books"]}
{"type": "stage",  "id": "op-1", "key": "retrieval",
 "label": "Fetching spells from the grimoire"}
{"type": "token",  "id": "op-1", "text": "=== PREAMBLE ===\n"}
{"type": "result", "id": "op-1", "op": "scenario", "data": { /* GenerationSchema */ }}
```

The `token` frames carry the model's text as it is generated; their concatenation is the
answer in the terminal `result` frame. The UI shows that draft while waiting, then replaces
it with the final parsed answer. Cached replies and deterministic sheet lookups have no token
frames because they do not call the model.

Five properties are deliberate, and each replaced a heuristic:

- **The stage is reported.** The browser used to advance a three-stage bar from elapsed
  time, which showed "Scribing" while the server was still embedding. The label is the
  service's own wording; `key` is the stable identifier to switch on, from
  `timing.STAGE_KEYS` — one table, so the letters on the terminal and the rows in the panel
  cannot drift.
- **Progress and result travel on one channel.** A client that had to poll a second
  endpoint for the result would still be guessing when to stop.
- **The final response remains authoritative.** Token boundaries are transport chunks, not
  words or Markdown blocks; the service still validates/parses the complete response before
  returning it.
- **A message is a request, not a connection.** The socket stays open for the panel, so a
  follow-up costs no handshake, and requests are multiplexed by `id` — a recommendation and
  a rules question can be in flight at once, which is what makes switching tabs not cancel
  the work.
- **An error is a message, not a close.** The statuses are the HTTP ones from the table
  below, produced by the same mapping, so one client handler covers both transports.

`start.stages` is the operation's full stage list, so a panel draws what is still to come.
`answering` is the model call itself and is announced like any other stage, rather than
being inferred from the last message seen.

The HTTP routes remain the contract: the socket is a second transport over the same service
methods and the same schemas, and the front end falls back to the route when the upgrade
cannot be made (a proxy that drops it is the common case). The scenario, rules and character
screens stay mounted after first visit and are hidden on navigation, so switching routes
preserves live progress, the draft and the completed result. This lasts for the current app
session; a full page reload is not a persisted background task.

A run is identified by an opaque `id` (the cache directory name), never by a filesystem
path: a browser cannot use a server path, and publishing the cache layout leaks
information for no gain. Reopening also accepts a scenario fragment, so a caller that
already knows what it wants can skip the listing.

`POST /api/scenario` and `GET /api/runs/{id}` both return that `id` as `run_id`, and it is
the only handle a client should rate with. Rating by scenario text is ambiguous, because a
run is keyed on the scenario _and_ the character, level and book count — two runs can share
a scenario, and the wrong one gets rated.

#### Browsing the SRD

`GET /api/srd` returns the vendored rulebook as a table of contents — seven files, ~1280
headings, no text — so the Rules tab can draw its tree in one request. `GET
/api/srd/{name}?slug=` returns one section's Markdown, quoted from the file, so a rule read
here cannot be a paraphrase of a bonus. Omitting `slug` returns the whole file.

A section carries `ancestors`: the chain of headings above it, outermost first, excluding
the section itself. That is what the breadcrumb on the rule card is drawn from, and it is
sent rather than left for the client to derive — the client holds the tree and _could_ walk
it, but the server already knows the path, and a second lookup for something already
computed is a way for the two to disagree. Each crumb carries the slug a click needs, so the
trail is also the way to the parent rule.

Every vendored file opens with a single root heading that repeats the document title, so a
section directly under it would breadcrumb as "Rules Glossary / Rules Glossary". The root is
dropped when it is the only ancestor _and_ its text matches the title.

#### Our own class context, and why it is a separate endpoint

`context/classes/**` holds the class-wide rules, the pact and the patron — the files spliced
into a prompt as `=== CHARACTER CONTEXT ===`. They are **not** the SRD: they are our own
summary of a class, written to be read by a model. `GET /api/class-context` lists them and
`GET /api/class-context/{path}` returns one, quoted from the file.

They are a separate endpoint and a separate schema rather than more SRD documents, because
the two are not equally authoritative. The SRD is the 2024 rulebook and is quoted; a class
context file is a summary. Serving one as the other would let a summary wear the quotation
badge, which is the one confusion `SourceBadge` exists to prevent — so the response carries
`source: "class-context"` and the card shows a different badge.

The list is derived from the directory rather than hard-coded, so a class added to
`context/classes/` appears without an edit and a file that does not exist is never offered as
a link. Each entry's `name` is the phrase a reader would recognise — `Warlock`,
`Celestial Patron` — derived from the file's own `#` heading rather than from its filename,
which is a path segment (`celestial`). That name is what the front end searches generated
prose for, so it has to be the phrase the prose actually writes.

The path arrives from a URL, so it is checked rather than trusted: anything resolving outside
`context/classes` is refused, and the front end declines to render a link for a path that
does not match the pattern. A traversal here would read any file on the machine and serve it
as a rule.

#### The optional second rulebook

`context/DnD-Character-Sheet-Helper/` is the only source that fills the SRD's biggest
subclass gap. The 2024 SRD ships exactly **one subclass per class** — for a Warlock the Fiend
Patron, for a Wizard the Evoker — so a question about a Celestial Warlock's _Healing Light_
or a Diviner's _Portent_ has no SRD answer at all. It is a third-party checkout, fetched by
`scripts/fetch-context.sh` and **gitignored**, so it is read in place and never redistributed
by this repository. See `context/DnD-Character-Sheet-Helper.PROVENANCE.md` for the pin, the
licence and the verification of its content against the SRD.

**Optional is the whole design.** `ionas.available()` is one `is_dir` check; when the folder
is absent, `sections()` is empty, `GET /api/ionas` returns `[]` and every caller degrades to
the SRD — a machine without the checkout behaves exactly as it did before this source
existed, and loses no feature. Empty is a normal answer rather than a 404, so a client does
not have to treat an expected absence as a fault.

Its rules are indexed alongside the spells and the SRD, one row per rule, under their own
`doc_type: "ionas-politis"`. That tag is not cosmetic: the two rule sources are **not equally
authoritative** — the SRD is the 2024 authority and is quoted, this is a transcription of the
books — so a filter and a badge can name either, and `GET /api/ionas/{name}` reports
`source: "ionas-politis"` rather than the SRD's badge.

Two properties of the source are worth knowing before trusting an answer from it:

- **It is a scan.** ~30 words arrive broken (`protec-tion`, `w ith`, a stray `O` for `0`) and
  some headings are embedded in the prose they head. `ionas.normalise()` repairs these
  against a dictionary built from the vendored SRD — the authority on how these words are
  spelled — and repairs conservatively, since `a ward` joins to `award` while `a Long Rest`
  must not join at all.
- **Upstream has some wrong names**, deliberately not corrected because that would be this
  project inventing rules text: three invocation keys disagree with the SRD (`repelling-blast`
  holds _Repelling Blade_, where the SRD says _Repelling Blast_), and eight spell files are
  stray copies whose `name` names a different spell than the file does. Where the two sources
  overlap the SRD is the authority, and this source is consulted for what the SRD lacks.

#### The Rules tab's ask box: three readings, in parallel

One typed question is answered three ways at once, each column filling in as it resolves
rather than waiting for the others:

| Lane           | What it reads                            | When it answers      |
| -------------- | ---------------------------------------- | -------------------- |
| Keyword filter | The 1274 SRD headings, client-side       | Synchronously        |
| Index search   | `GET /api/search` over the spell corpus  | After a 400 ms pause |
| The answer     | `GET /api/rules` — the SRD's own matcher | After a 400 ms pause |

None of the three short-circuits the others. A rule can be named under a heading, absent
from the spell index, and answerable by interpretation all at once, and the reader picks
which reading answered their question from the badges.

The keyword lane is deliberately **not** debounced. It is synchronous and cheap, and its
whole value is that it answers while the two requests are still in flight — the tab is
browsable during a model call because of it. The two requests share one debounce, so typing
a sentence costs one ask rather than one per word; nothing already on screen is cleared
while typing, so each column is replaced when its own answer lands.

Filtering matches headings only, because a rule's text is not in the table of contents. Two
measurements shaped it, and both are recorded in `frontend/app/lib/srdFilter.ts`:

- Requiring **every** word of `how does cover work` to appear in a heading's path matched
  **nothing**: "how", "does" and "work" are not rulebook vocabulary, so the word that
  mattered was discarded with them. Hence a stop list, and hence the card saying which words
  were ignored.
- Weighting terms by how few headings contain them scores "work" (1 heading) as nine times
  more informative than "cover" (9 headings) — exactly backwards in a question. The words a
  question can afford to lose are its _function_ words, and only a stop list knows those.

A word no heading contains ("stabilize", "privilege") is reported as **unknown** and dropped
from the requirement rather than counted as a miss, because "the SRD never names this" is a
different finding from "I matched nothing", and only one means the rule is absent. When not
every term can be matched the card says the rows are the closest headings rather than the
answer — a filter that quietly softens its own rule is how a reader concludes a rule is
missing when their phrasing was merely unusual.

The whole path to each match is kept in the tree, and its branches are drawn open, because
the matches are deep: **Cover** is three levels under _Playing the Game_, and **Grappled
[Condition]** four under _Rules Glossary_. A mark on the match alone would be no help if it
were two collapsed levels below the fold.

#### Three columns, and why the best answer was at the bottom

The three readings used to stack, which put the answer — the longest reading, and usually the
one being asked for — below two panels that could each be a screen tall. The reading a reader
most wanted was therefore the one furthest from the box that produced it. They are now three
columns at the same height, side by side.

A column with nothing to show is **dropped**, not rendered empty. That is not only about
width: the lanes resolve independently, so for the first few hundred milliseconds two of them
have nothing in them, and an empty bordered box reads as a failure rather than as a request
still in flight. The three are:

| Column          | Shows                                                              | Hidden when            |
| --------------- | ------------------------------------------------------------------ | ---------------------- |
| Filtered titles | The matched headings, each with the trail that says where it lives | Nothing matched        |
| The spell index | Up to 12 titles, each a link, plus one line of the matched chunk   | No hits and no error   |
| The answer      | The RAG response, its source badge and its citations               | No answer and no error |

The title column lists **matches only**, without their ancestors, which is the opposite of
what the tree does. The two answer different questions: the tree says _where_ a rule lives, so
it keeps the whole path and opens the branches down to the match; the list says _which_
headings name the words, which is the only thing a scan can answer faster than the tree. Each
row carries its trail on a second line, because `Cover` is a different rule in _Rules Glossary_
and in _Playing the Game_ and the trail is what tells them apart without expanding anything.

The index column shows a title rather than the full hit card the Search tab renders. Twelve
expandable cards beside two other columns is not a glance; the Search tab is the surface for
reading a hit in full. Each title is a real link to `/rules?spell=<name>`, so a plain click
opens the drawer and a modified one opens the tab.

One line of context is extracted rather than rendered, because the chunks are markdown and
their own markup is what a reader would otherwise see. The extraction strips headings, bold
and links, repairs the corpus's tight citations (`you[Half Cover](…)against` reads as
`youHalf Coveragainst` otherwise), and **skips stat-block field lines** — every corpus file
opens with `Spell Name: X` and `Casting Time: X`, so a chunk cut at a boundary can be nothing
but those, and a dozen hits would all preview as `Spell Name: Nondetection`.

#### The clear button, and abandoning a request

The box has a clear button (and Escape), and it does more than empty the input. The two
requests are in flight independently, so a reply landing a second after the clear would refill
the panels with an answer to a question no longer on screen — which is worse than a blank
panel, because it looks current.

Each lane therefore keeps a **counter** of the request it is waiting for, bumped on every
request and compared on arrival; a stale reply is discarded rather than rendered. A boolean
loading flag cannot do this: it says "something is loading", not "this reply is the one being
waited for". The counters are **per lane**, not shared — the two requests are fired together
and share no ordering, so one counter between them would make whichever resolved second
invalidate the other's reply and one panel would silently never fill.

#### Searching the index

`GET /api/search` is the diagnostic surface, not the recommender. `retrieval` answers "what
is legal for this character"; this answers "what is in the index, and what does a query
bring back" — which is how a missing recommendation gets explained. It can return a spell
the character could never pick, on purpose. The Search tab drives it.

| Parameter                 | Meaning                                                                                                        |
| ------------------------- | -------------------------------------------------------------------------------------------------------------- |
| `query`                   | Text to search for. May be empty in `text` mode, which then lists everything the filters admit                 |
| `mode`                    | `vector` (similarity), `text` (substring), or `hybrid` (vector, word matches first)                            |
| `doc_type`                | `all`, `spell`, `item` or `srd`. An explicit value wins outright; omit it to leave the choice to `spells_only` |
| `class`                   | Repeatable; matches any of the named classes                                                                   |
| `school`                  | Exact school name                                                                                              |
| `level_min` / `level_max` | Inclusive level bounds, 0–9                                                                                    |
| `ritual`                  | `true` to require a ritual                                                                                     |
| `spells_only`             | Default `true`; `false` includes the 22 magic items the collection also holds                                  |
| `all_terms`               | `text` mode: require every word (default) rather than any one                                                  |
| `limit` / `offset`        | Page size (max 100) and page start                                                                             |

Three modes, because they fail differently. A vector search that returns nothing means the
embedding did not surface it; a text search that returns nothing means the words are not in
the corpus. Telling those apart is most of the work, so the mode is explicit rather than
inferred.

The response carries the Chroma `where` clause it actually sent, because a filter that
silently matches nothing is the commonest failure here and the clause is the fastest way to
see why. `total_matching` counts the distinct documents the _criteria_ admit — filters
always, plus the words in text mode — so it says whether a filter is too narrow. A vector
search has no relevance threshold, so it cannot say how many spells are relevant. `note`
explains a result that needs it: an unsatisfiable filter, an AND that found nothing, or a
candidate cap that truncated the ranking.

`class` is applied as an `$or` over the exact class-list strings the index stores, because
the field is one comma-joined value (`"Bard, Cleric, Wizard"`) and Chroma's `$contains` does
not match inside it — `{"classes": {"$in": ["Wizard"]}}` would miss the 863 chunks whose list
is `"Sorcerer, Wizard"`. A class the index never uses matches nothing rather than being
dropped, because a filter must never widen the search.

#### One collection, three kinds of text

The index holds the spell corpus, the 22 magic items that share its directory, and the
vendored 2024 SRD — 3651 chunks in total, of which 1274 are rulebook sections. They share a
collection because they are searched together: a reader asking "what does cover do" wants
the rule _and_ the spells that grant it.

They are not interchangeable, so every row carries a `doc_type` of `spell`, `item` or `srd`,
and every eligibility filter names the type it wants. Before `doc_type` existed the only
marker was `is_spell`, which cannot distinguish "not a spell" from "not a spell _and_ not a
pick" — an SRD row is `is_spell=False` exactly like a magic item, so a filter that asked only
for "not a spell" would have handed the recommender the rulebook.

`doc_type` and `spells_only` overlap, and the rule is that **an explicit `doc_type` wins
outright**: `all` means the whole collection, and omitting the parameter leaves the choice to
`spells_only`, whose default gives the recommender's view. The two are never combined, and
the reason is not tidiness — `doc_type=all` with the default `spells_only=true` used to
resolve to spells only, so the one value that reads as "search everything" returned the
narrowest possible set. It failed silently: a 200 with plausible hits, and a Rules tab that
could never find a rule.

An SRD row is keyed by its _section_, not its heading text, because the SRD repeats headings:
`classes.md` has six `Level 1: Spellcasting` sections, one per class, and keying on the text
would report five of them as duplicates of the first. Its `level_label` reads `Rule` rather
than `Cantrip` — `level` is 0 as a placeholder, and calling that a cantrip is a lie a client
cannot detect, since the row has no school either.

#### The SRD in the vector store

`context/srd/` is indexed one row per section, chunked by heading rather than by the spell
splitter, because a rule's identity is its heading: `### Cover` is the rule, and a chunk that
began mid-table would be a fragment with no name. Sections longer than the chunk budget are
split further, so a 1,750-line class chapter does not become one embedding that matches
everything weakly. The heading is repeated in the chunk body, so a chunk split away from its
heading still says what it is about.

Tables are converted to Markdown pipe tables, never stripped. The numbers in a table _are_
the rule — `### Cover`'s prose only says "as detailed in the Cover table", so a converter
that dropped the markup would index a confident rule with its bonuses missing.

The SRD is used in three places:

| Where                          | How                                                                             | Labelled          |
| ------------------------------ | ------------------------------------------------------------------------------- | ----------------- |
| `GET /api/search?doc_type=srd` | Similarity or substring over the indexed sections                               | `srd`             |
| `GET /api/rules` (last resort) | `rules.gather_from_index` — similarity, when both heading-anchored paths refuse | `rules-inferred`  |
| `POST /api/scenario`           | `retrieval.gather_srd_context` — the rules the _scenario_ turns on              | retrieved context |

The rules lane is the only retrieval path that is not heading-anchored, and it is reached
only after `rules.gather` and `rules.gather_inferred` have both refused. The anchor is what
stops a passing mention being quoted as the rule, so it is deliberately left strict; the
index lane buys recall for a question phrased in words the SRD does not use in a heading
("how do I stop someone running past me" finds _Your Turn_). It is always labelled
`rules-inferred`, because a similarity hit is not a quotation.

The recommender's lane is separate from its eligibility pool. The pool decides what is
_legal_ and is filtered by `doc_type=spell`; the SRD block is grounding, so the model does
not supply "how does being grappled work" from memory — which is where a 2014 reading of it
comes from. It is omitted entirely when empty, because a heading with nothing under it reads
as "the rules are missing" and invites the model to fill the gap.

### CLI

Framework: Python and langchain
Status: working

Run it with:

```bash
python -m backend                  # loads data/characters/lois.yaml
python -m backend.cli              # same thing, spelled differently
python -m backend --character vax  # loads data/characters/vax.yaml
CHARACTER=vax python -m backend    # same, via environment variable
BOOKS=2 python -m backend          # generate 2 alternatives instead of 3
python -m backend --refresh        # ignore cached books, regenerate everything
```

Run from the repo root: the imports are `backend.*`, so the root is the import root. There
is deliberately no `python backend/app.py` - running a file directly puts _its own_
directory on `sys.path`, so that command can never work, and a launch form that crashes is
worse than one that does not exist.

Character sheets are plain YAML in `data/characters/<name>.yaml`; keys are
rendered as `Key: value` lines for the prompt, and list values are joined with
commas.

While it works, the CLI reports each stage and styles the answer:

```
... Fetching spells from the grimoire... (~2.5s)
    done: Fetching spells from the grimoire (2.5s)
... Crafting the prompt... (~0.2s)
    done: Crafting the prompt (0.2s)
... Scribing the Books of Shadows... (~68.5s)
    done: Scribing the Books of Shadows (1m 08s)
```

Each stage is timed, and once a couple of runs are stored the typical duration of each
is known, so a running stage advertises roughly how long it will take. With no history
no estimate is invented. After each run the timings are logged, both for that run and
across all runs. See [Timings](#timings).

Headings, bold and lists are rendered rather than shown as raw markdown, and the
styling is skipped automatically when output is redirected.

### Layout

```
backend/libs/   rules, retrieval, prompting, caching, index, watcher, lookup, timing
backend/cli/    REPL, arguments, progress, markdown rendering
backend/api/    FastAPI routes and wire schemas
frontend/app/   React UI calling the API
```

The rule that keeps the split honest: **`backend/libs` never imports `backend/cli` or
`backend/api`**. `backend.libs.service.SpellbookService` is the seam — it does the work and
returns `Generation`/`Book`/`Answer` dataclasses, and never prints, prompts or exits.
The REPL renders those objects; the API serialises the same ones. A test asserts the
layering holds, so a rule that leaked into a transport layer would fail the suite rather
than quietly existing in only one front end.

### How a recommendation is built

Two stages, deliberately separated:

```mermaid
flowchart LR
    A[Character sheet] --> C
    B[Scenario] --> D
    C[Eligibility filter<br/>class + pact + subclass] --> E[Legal pool<br/>cantrips + L1 rituals]
    E --> D
    D[Prompt builder] --> F[Model]
    G["context/ rules files"] --> D
    F --> H[3 book loadouts]
    H --> I{Book pick<br/>validation}
    I -->|legal| J[Cheatsheet]
    I -->|illegal| K[Warning to user]
```

**Stage 1 — build a legal pool.** What a character may prepare is a _rules_
question, so the scenario is never allowed to widen it. Books of Shadows take
exactly 3 cantrips and 2 level 1 rituals, so both lanes are fetched
**exhaustively** from indexed metadata rather than by similarity search — a
vector search cannot be trusted to return all 48 cantrips. Levelled spells are
excluded from the pool entirely: a Warlock's prepared list does not change on a
short rest, so offering them only invited the model to mis-file them as picks.

**Stage 2 — let the model rank.** The scenario ranks the shortlist (deciding
which spells get their full text included) and drives the tactical write-up.

**Rules grounding.** `context/` is laid out as `context/[class]/[pact|subclass]/`
and injected by prompt builders, not hard-coded:

| Context file                                    | Applies to                        |
| ----------------------------------------------- | --------------------------------- |
| `context/spells.md`                             | Every character (casting economy) |
| `context/classes/warlock/base.md`               | Any Warlock                       |
| `context/classes/warlock/pact/tome.md`          | Pact of the Tome                  |
| `context/classes/warlock/subclass/celestial.md` | Celestial Patron                  |

Context files hold **rules only** and never a character's name or level; the
sheet holds the character's values. Development learnings live in `AGENTS.md`.

**Book pick validation.** After the model answers, every entry in each book's
cantrip and ritual lists is checked against the eligible pool. Models reliably
mis-file spells that appear in the rules context but not the pool — a Celestial
Warlock's always-prepared `Guiding Bolt` is the recurring example — and a wrong
book is only discovered at the table.

**Spells the character already has.** A sheet spreads them across several fields,
so they are read as a union: Warlock picks, the patron's always-prepared list,
species and feat cantrips, and free casts. The book cannot duplicate anything the
character already has, so all of them are excluded from the pool and listed
explicitly in the prompt. The book's _current_ loadout is deliberately **not**
excluded — the book is conjured fresh each rest, so re-picking remains legal.

### Result cache and ratings

A run is written to `.cache/` before it is printed, and a repeat of the same
scenario is then served straight from disk — no embedding call, no prompt
assembly, no model call:

```
.cache/
└── lois/
    └── 5-barbarian-fighter-druid-3-098f6d563801/
        ├── run.json                      # shared: sheet, context, prompt, response
        ├── 1-illuminated-kill-zone.json  # one book: its markdown, picks, rating
        ├── 2-ambush-breaker.json
        └── 3-bridge-hold-defense.json
```

The directory path _is_ the cache key: character, level, party, database version,
and a hash of the scenario. A rebuilt index (`INDEX_VERSION`) lands in a new
directory, so stale entries can never be mistaken for current ones.

**Shared inputs are stored once.** The prompt, sheet and pool are identical across
the three books, so they live in `run.json` rather than being copied into each book
(~47KB once instead of three times). **Each book gets its own file** because a book
is the unit of rating, so rating one never rewrites its siblings.

A hit requires the _whole_ key plus a fingerprint of the character sheet, so editing
the sheet between runs regenerates instead of replaying advice for a character that
no longer exists. Cached answers are re-validated against the eligibility rules
rather than trusted, since an entry may predate a rules change. A partial directory
(a hand-deleted book) is treated as a miss, so you never see fewer books than the
model produced.

```json
// run.json — written once per run
{ "key": { "character": "lois", "level": 5, "party": "barbarian-fighter-druid",
           "db_version": 3, "scenario": "098f6d563801",
           "scenario_text": "We are ambushed crossing a narrow stone bridge at night.",
           "character_fingerprint": "1f3c…" },
  "prompt": { "prompt": "..." },
  "response": "...",
  "context": { "pool_cantrips": ["..."], "rule_context_files": ["spells.md"] } }

// 1-illuminated-kill-zone.json — one per book, the unit of rating
{ "run": "run.json",
  "output": { "book_index": 1, "book_name": "Illuminated Kill Zone",
              "picks": { "cantrips": ["Mind Sliver"], "rituals": ["Alarm"] } },
  "rating": { "score": null, "rated_at": null, "notes": null, "outcome": null } }
```

```bash
/rate 5                  # rate every book from the latest answer
/rate 4 bridge denial    # rate one book by name fragment
/history                 # list cached runs, newest first, numbered
/read 2                  # open run 2 from that listing and print its books
/read bridge denial      # same, by a fragment of its scenario
python -m backend --refresh # ignore the cache, regenerate every scenario
```

A rating is attached to a book _slot_ and carried across a regeneration, so a
`--refresh` that renames all three books does not discard the scoring you already
did. Because the prompt and response are stored alongside the rating, a rated book
is labelled training data: it records what was asked, what was suggested, and how
well it actually went.

`/history` lists **runs**, not books, because a book is ambiguous on its own — reading
one means reading the scenario it was written for. Each run is numbered so `/read <n>`
reopens it without typing a path, and `/read` restores the current answer, so `/rate`
and the legality warnings work exactly as they do after a fresh generation.

### Ask and chat history

The ask surfaces — `/c` (character), `/?` (rules), the contextual menu and `/ask`
(refine) — store their conversations in `.cache/conversations/`, so an exchange can be
read back rather than asked again:

```
.cache/
└── conversations/
    └── lois/
        ├── rules-how-does-cover-work-3f9a1c2b7d4e.json
        ├── character-why-do-i-have-two-light-spells-8b2e5f0a1c93.json
        └── refine-a-rust-monster-eats-the-fighter-s-plate-4d7c9e1a6b02.json
```

A file is a **thread**, not an answer: the opening question, its kind, and every turn
that followed. A follow-up ("and a grapple?") is only meaningful beside the question it
followed, so the thread is the unit — the same reason `/history` lists runs rather than
books. The thread is keyed on the character and a hash of its opening question, so a
repeat of the same opening question _replays_ rather than re-asks.

```bash
/chats                   # list stored conversations, newest first, numbered
/chat 1                  # read conversation 1, every turn in order
/chat cover              # same, by a fragment of its opening question
```

The same store is served over HTTP: `GET /api/conversations` lists threads,
`GET /api/conversations/{id}` reads one, and every ask endpoint returns a `thread_id`
that a client passes back to continue the conversation. The **Conversations** subtab of
the UI's History screen is that listing: filter by surface, then open a thread to read
every turn with its provenance. It is the read side of the store, so nothing on it costs
a model call.

**A replay is guarded, not blind.** A character answer is only replayed while the sheet
is unchanged — an edited sheet gives a different answer to the same question, so a
fingerprint mismatch is a miss. A refinement is only replayed against the same previous
answer, because refining different books with the same words is a different request. The
rules and selection surfaces keep their own answer cache and replay from that; the thread
is what gives the character and refine surfaces the same behaviour.

### Timings

Each run records how long its three phases took, in `run.json`:

```json
"timings": {
  "phases": { "retrieval": 2.558, "prompt": 0.0, "books": 38.379 },
  "total_seconds": 40.937,
  "unaccounted_seconds": 0.0
}
```

Per phase rather than one number, because they fail independently and want different
fixes: retrieval embeds the scenario locally, prompting is CPU work, and the model call
is network-bound. `unaccounted_seconds` is whatever the phases do not explain — if that
grows, the measurement is missing something rather than the work being free.

Two choices worth knowing when reading the numbers:

- **The estimate is a median over a short recent window** (5 runs), not the last value and
  not the whole history. A single sample is fragile — one rate-limited run skews every
  estimate after it until the next run lands (observed live: an estimate of `~1m 08s` for
  a run that took `43.2s`). A median over the recent window shrugs off one outlier while
  still following a real trend such as a model change. `median_seconds` is also reported
  across all runs for context.
- **A missing phase is kept, not discarded.** A run that died in the model call still
  has a valid retrieval time.

Phase names are shared with `backend/timing.py`; renaming one in the service without
renaming it there yields an empty breakdown rather than an error, which is why
`test_phase_names_match_the_service_and_the_labels` exists.

### Number of books

`BOOKS` sets how many Book of Shadows loadouts to ask for (1–9, default 3). It is not a
rules number — a book holds 3 cantrips and 2 level 1 rituals and is _one_ loadout per
short rest, so this is how many alternatives to compare. Each one lengthens the answer
and the wait.

```bash
BOOKS=2 python -m backend      # two alternatives, roughly two thirds of the output
```

The count is part of the cache key, so asking for two is a different request from asking
for three and will not replay a stored three-book run. An out-of-range or non-numeric
value is clamped with a warning rather than failing the run — a typo in an untracked
`.env` should not cost you a scenario.

Tests:

```bash
pip install -r requirements-dev.txt
pytest
```

657 tests. The suite covers `/slash` command parsing and TAB completion, character
sheet loading, spell parsing and eligibility rules, prompt assembly, the retrieval lanes,
book-pick validation, the result cache, the service layer, sheet and rules lookup, timing
aggregation, every API endpoint and its error mapping, and terminal rendering/progress.
It never builds a vector index, contacts a model, or touches `data/chroma_db`; anything
that writes is redirected to a temp directory.

Three tests guard structure rather than behaviour, because these are the failures that
would otherwise go unnoticed:

- `backend` imports without `cli` or `api`, so the layering stays intact.
- The CLI turns a missing character into an exit code, so the library stays
  exception-based.
- The API's error mappings hold. A wrong status code is a contract bug the front end
  hits, and testing the service directly cannot catch it.

Where a fake would hide the thing under test, the real path is kept. The rules cache test
stubs only the model call: replacing `gather`, or the file reader beneath it, would replace
the cache lookup the test exists to verify. Stubbing the corpus is worse than useless - it
changes the term-frequency model the matcher ranks headings with, so the test asserts
whatever a one-line fake SRD implies rather than what the real one does.

### Choosing the model

The model is chosen on the **Settings** tab and sent with each request; the CLI reads the same
names from its environment. Each model has a **provider** as well as a name, and the provider is
a setting of its own rather than something read off the name — because the name cannot carry it.
Ollama models can be Hugging Face repo ids and so contain slashes too:

```
hf.co/mradermacher/RollMind-v1-gemma3-12b-GGUF:Q4_K_M
```

Reading a slash as "remote" sent that local model to OpenRouter, where it failed with a message
about an API key. The provider is now explicit:

| `LLM_PROVIDER` | `LLM_MODEL`                               | Provider used                                   |
| -------------- | ----------------------------------------- | ----------------------------------------------- |
| unset          | unset, `OPENROUTER_API_KEY` set           | OpenRouter, `deepseek/deepseek-v4.1-flash-1017` |
| unset          | unset, no key                             | Ollama, `qwen3.5:4b`                            |
| `openrouter`   | `deepseek/deepseek-v4.1-flash-1017`       | OpenRouter                                      |
| `claude`       | `claude-sonnet-4-5`                       | Claude                                          |
| `ollama`       | `qwen2.5-coder:7b-instruct`               | Ollama                                          |
| `ollama`       | `hf.co/mradermacher/RollMind-v1-…:Q4_K_M` | Ollama                                          |

With **no provider set** the name is still read the old way — a slash means OpenRouter — so an
existing one-off command keeps working. Naming a provider overrides that entirely, which is what
makes a slashed Ollama name usable.

- **Every remote provider needs its own key.** `ANTHROPIC_API_KEY` for `claude`,
  `OPENROUTER_API_KEY` for `openrouter`. A provider whose key is absent — or whose key cannot
  possibly work, being the masked preview the page shows, too short, or carrying the other
  provider's prefix — cannot run, so it falls back to Ollama **and says so**, rather than
  calling the service and returning its `401`.
- **Ollama needs no key**, which is what makes "can this provider run" one lookup.
- An Ollama provider wins **even when a remote key is present**, so a key can be kept for
  occasional use while local runs stay local and free.

Nothing needs to be set for the app to work — with no model anywhere it falls back to Ollama.
The environment is still read, which is what keeps the CLI usable without a browser:

```bash
LLM_PROVIDER=ollama LLM_MODEL=qwen2.5-coder:7b-instruct python -m backend   # local, one-off
LLM_PROVIDER=openrouter LLM_MODEL=openai/gpt-4o-mini python -m backend      # OpenRouter
LLM_PROVIDER=claude LLM_MODEL=claude-sonnet-4-5 python -m backend           # Claude
```

A variable set this way is **pinned**: it outranks whatever the Settings tab has stored, and
the page marks the field so an edit that has no effect is explained rather than mysterious.

`OLLAMA_MODEL` also overrides the local default (`qwen3.5:4b`) when `LLM_MODEL` is unset.
The embeddings model stays on Ollama regardless — `nomic-embed-text` is local-only.

`LLM_MODEL_FAST` is a second, independent setting for the small model that answers
one-line questions — currently reading a spell's scaling at the character's level when the
spell states it in prose rather than in a table. It has its own `LLM_PROVIDER_FAST`, which
falls back to `LLM_PROVIDER` because one service for both is the common case, and **unset means
the main model is used**, so it is optional:

```bash
LLM_MODEL_FAST=deepseek/deepseek-v4-flash-0731   # follows LLM_PROVIDER
LLM_PROVIDER_FAST=ollama LLM_MODEL_FAST=qwen2.5-coder:1.5b-base
```

Its output is capped (`llm.FAST_MAX_TOKENS`), and the cap has to cover the model's _hidden
reasoning_ as well as the answer — a cap sized to the phrase alone truncates a reasoning
model to an empty reply.

Its answers are cached under `.cache/scaling/<character>/<level>-<spell>-<hash>.json`, keyed
on the character's name and level, so opening the same spell twice costs one call rather than
two. Only the model's answers are cached; the ones read straight out of the spell's text are
free and are recomputed each time.

Note: `qwen3.5:4b` is a _thinking_ model. It can spend its whole token budget on
internal reasoning and return an empty response, so the CLI reports an empty
completion as a failure rather than printing nothing. For local work a slightly
larger non-thinking model gives more reliable structured output
(`LLM_MODEL=qwen2.5-coder:7b-instruct`).

### Settings: the browser holds them, the server honours them

The **Settings** tab edits everything above — each model, its provider, both provider keys and
the local Ollama fallback — without an editor. They are stored in the browser's
`localStorage` and pushed to the API, which holds them **in memory for the life of the
process** and writes nothing to disk.

The same variables can still be set in the environment, and `.env.example` is the documented
template for that — copy it to `.env`, which is gitignored and yours. Nothing in this repo
writes `.env`; a variable set there is a **pin** that outranks the Settings tab, so leave it
commented out unless you mean it.

That split is deliberate, and it is the opposite of the obvious design:

- **The browser is the store of record.** There is no `.settings.json` and no settings table.
  The key is a credential, and a server-side copy of it is a liability nobody asked for — so
  the server keeps it only as long as it needs it to build a model client.
- **The server cannot be the source of truth for a value it must be told.** A running process
  cannot have its environment changed, so the only way a browser's choice can reach the model
  is for the browser to send it. `PUT /api/settings` is that channel.
- **The page re-pushes on load.** Otherwise a reload or a server restart would silently revert
  to the server's environment, and the stored settings would only apply after pressing Save
  again.

The consequence to know about: **clearing site data loses the settings**, and the next run
falls back to the server's environment. "Use the server's defaults" on the page does the same
thing deliberately.

One rule overrides the browser, and it is the only one:

| Layer                  | Wins when | Example                                  |
| ---------------------- | --------- | ---------------------------------------- |
| The launch environment | always    | `LLM_MODEL=qwen3.5:4b python -m backend` |
| The browser            | otherwise | a model set on the Settings tab          |

A process started with an explicit model is a statement about _that process_, so a browser tab
must not be able to second-guess it — a container or a CLI run would otherwise be silently
reconfigured by whatever a page had stored. Because an edit to such a field is accepted and
has no effect, the page marks those fields **set on the server** and says so at the top of the
card, rather than letting the save look ignored.

```bash
curl -s localhost:8000/api/settings                       # the names, and the server's fallbacks
curl -sX PUT localhost:8000/api/settings \
  -H 'Content-Type: application/json' -d '{"reasoning_model":"qwen3.5:4b"}'
```

A push drops the backend's cached model client, so the next request uses the new value. The
response never contains the key — only a mask — so a push is not a way to read it back out.

Nothing here is required for the app to work. A client that never pushes gets the server's own
settings, which is what keeps the CLI and any other caller unchanged; and with no model set
anywhere the server falls back to Ollama.

The **API address** is the same idea taken further: it has to be known before a request can be
made, so it cannot even be pushed. It is stored in `localStorage` and read per request, with
`VITE_API_BASE` as the build-time default. Its card is rendered even when the settings request
fails, because a wrong address is the usual reason it fails and that card is the only place to
repair it.
