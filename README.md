# RepoAgent (v1)

A corpus of verified software-artifact cards, so a **weaker-than-Claude agent**
(Nemotron-class, argo-proxy GPT) can find the right tool for a task and get
invocation details that are actually true — with a human able to see exactly
which tools agents used and how.

Design of record: [`DESIGN.md`](DESIGN.md). Read it before changing the schema;
every "two fields, never one" pair in it resolves a contradiction that collapses
the moment someone merges it back.

## Install

Nothing to install. The core is **stdlib-only** — no `yaml`, no `faiss`, no
`requests` — because the ground contract has to run on a login node with no venv.

```bash
cp config.example.json config.json   # then edit paths
python3 -m repoagent config          # check what resolved
```

Vector search (`faiss` + `datasets` + `sentence-transformers`) is an optional
lazy import. Without it every path falls back to deterministic IDF-weighted
keyword ranking; `python3 -m repoagent index status` says which is live.

## Quickstart

```bash
python3 -m repoagent seed --source all        # pinned + clones + kg + platforms + skilldesc
python3 -m repoagent docs --local-only        # README + docs/ from checkouts on disk (free)
python3 -m repoagent drift --only-pinned      # HEAD vs the commit claims were verified against
python3 -m repoagent find "rank binders by residence time"
python3 -m repoagent emit --only-pinned       # write SKILL.md files
python3 -m repoagent web                      # browse shelves + the three views
```

Point loam at the emitted root with `skills_dirs: [<skills_out_dir>]`, and
symlink the same root into `~/.claude/skills/` for Claude Code — one flat layout
serves both (verified against loam@develop `976e365`).

## Commands

| Command | What it does |
|---|---|
| `config [--env]` | resolved config; `--env` emits shell exports |
| `sources` | registered sources (adding one touches no core file) |
| `seed --source <name\|all>` | seed/refresh the corpus |
| `pin [target]` | upstream truth: canonical name, HEAD, archived, rename |
| `verify <target> --terms a,b,c` | check capability claims against the pinned source |
| `docs [target] [--local-only]` | README + `docs/` ingestion, local preferred |
| `find <task>` | corpus-first → live fallback → auto-ingest |
| `serve <key> [--raw]` | hand one card to an agent **and log the serve** |
| `emit [target]` | write `SKILL.md` (flat, both harnesses) |
| `drift [--only-pinned]` | nightly sweep; deterministic, safe unattended |
| `board [--counts]` | drift board |
| `pref <target> <pattern>` | per-task hard pin, with a reported escape hatch |
| `platform <target> <machine>` | record a per-machine recipe |
| `servers [--scan-ports] [--validate]` | which HPC MCP servers are defined, which are up, with what allocation |
| `servers-new <name> --queue --nodes --walltime --account --base-dir` | define a new server with its own allocation |
| `install-platform [keys] [--dry-run] [--with-secrets]` | run a card's install recipe on a worker (**not** verification) |
| `api [KEY] [--limit N] [--force]` | read real signatures from source at the card's sha |
| `subjects [--classify] [--new KEY]` | library shelves by subject; classify cards into them |
| `subject <key> <subject>` | set one card's shelf by hand (sticky) |
| `tokens [--check]` | Obsidian token notes, and whether each card pointer resolves |
| `batch-probe <key> --rows 5` | tier 3: a small real `run_batch` onto tiles |
| `verify-platform [keys] --machine aurora --queue debug [--tier 2]` | smoke-test recipes through loam's hpc MCP server and stamp `verified_on` |
| `stats` / `usage` / `index` / `web` | corpus stats, serve log, index state, dashboard |

## What is safe to run unattended

**Yes** — `pin`, `verify`, `drift`, `docs`, `seed --source clones`. All
deterministic; no model writes anything.

**Yes, with a caveat** — `verify-platform`. It submits no PBS job (`register_tool`'s smoke runs inside an allocation that is already up, takes no EL tile) and is idempotent on repeat, so a nightly sweep is cheap. It needs a live loam MCP server; with none reachable it no-ops at exit 0 and records the skip. Always pass `--queue debug`: no MCP tool accepts a queue and unknown kwargs are **silently dropped**, so the flag is a guard that reads `pool_status()` and refuses to stamp a mismatch, not a request.

**No** — anything that turns a fetched README into agent-executable instructions.
`find` with live fallback ingests repos neither you nor the agent has read, and
`emit` renders text a weak agent will follow to write HPC job scripts. A README
is attacker-controlled. This is deliberately **not** PaperAgent's pattern
(`daily_run.sh:73` runs `claude -p --permission-mode bypassPermissions` on a
07:30 launchd job); for papers the worst case is a bad JSONL row, here it is a
job script.

## Where things live

Code here; **corpus outside and not committed** (derived third-party README text,
a diff every night from the drift sweep, and the code should be publishable
without it). Default `~/Desktop/RepoLibrary`:

```
<corpus>/git/metadata.jsonl     one JSONL per kind; cards sorted by key
<corpus>/_state/state.json      seen-index, drift state, settings
<corpus>/_state/usage.jsonl     append-only serve log
<corpus>/_state/.corpus.lock    flock; every mutation holds it
<corpus>/_skills/<name>/SKILL.md  emitted, flat
<corpus>/_index/                faiss.index + dataset/ (optional)
```

## Invariants worth not breaking

1. **One write chokepoint.** Everything goes through `store.upsert()`. Dedup by
   `norm_key` happens there and nowhere else.
2. **Booleans need an owner.** A freshly built card carries `drifted: False` as a
   schema default, not a finding. `_merge` accepts a boolean only from a partial
   update (no `added_at`) — re-seeding once silently cleared four real drift
   flags before this rule existed.
3. **Harvest cannot stamp `verified_on`.** Only a job that really ran on that
   machine may. An unverified recipe that looks verified wastes allocation.
4. **Warnings are prose, at the top of the body.** A weak model will not infer
   caution from `drifted: true`.
5. **Matching is precision-first.** Derived name stems put Aurora recipes on
   `cmzmasek/python` and 24 skills on `binder_design_fastapis`. Aliases are
   declared (from the verified PINNED map), never derived.

## Dashboard

`python3 -m repoagent web` (port 8788). Six views:

| view | shows |
|---|---|
| Library | the shelves — every card, grouped, with a platform pill per machine carrying its verification state (`✓t3`, `◔t2`, `stale`, `✗`) |
| Verification | every machine recipe, worst state first: stale, then unverified, then partial, then verified. Tier, host, queue, the sha proven against, and which tool proved it |
| Machines | the MCP fleet — DEFINED (the YAML) beside ACTIVE (`pool_status()`), with any disagreement flagged in red |
| Usage log | what was served to which agent, with the warnings that were attached at serve time |
| Drift board | pins that have moved, and recipes never verified |
| Pins | the hard per-task preferences, and the escape-hatch rule |

A `local` recipe reports `declared`, not `unverified`: it was harvested from
`ENVIRONMENTS.md` and was never in scope for a tier, so marking it unverified
would cry wolf on something the verification path cannot reach.

The page is rendered per request, so a reload picks up edits — deliberately not
PaperAgent's trap of building the page once at import.

## Servers

A server is a loam campaign YAML under `deploy/`, launched with `deploy/serve_only.py`
— **never** `python -m loam`, which runs a whole campaign rather than just the server.

`servers` reports DEFINED (what the YAML says, readable with the server down) and
ACTIVE (what a running server's `pool_status()` echoes) side by side, and flags
drift between them: editing a YAML after launch changes the definition and not the
running allocation, and that disagreement is the thing worth seeing.

`servers-new` derives a new config from a known-good one rather than generating it,
because a loam config carries fields (`endpoint_id`, `worker_code_dir`, agent wiring)
that are not ours to invent — and then runs it through loam's own loader, since a
config that merely parses can still be wrong about the site.

## What a skill actually tells an agent

A card's `capability` is one sentence. That tells an agent what a package is FOR
and nothing about how to call it, which leaves it to go read the repo — the exact
work this corpus exists to remove. So `api` reads the real callable surface out of
the source tree at the card's sha:

```bash
python3 -m repoagent api                      # cards with a sha, not yet read
python3 -m repoagent api <key> --max-files 8  # one card, deeper
python3 -m repoagent api <key> --show         # what is stored
```

It records public functions with full signatures and their first docstring line,
classes with methods, `[project.scripts]` CLI entry points, and usage examples
lifted from the project's own README. `emit` renders this as **What you can call**,
stamped with the commit it was read at.

Two properties matter:

- **An API claim is NOT a platform verification.** Knowing `run_inference(fasta_file,
  ..., num_diffn_timesteps=200, ...)` exists in the source says nothing about
  whether the Aurora recipe runs. They are separate sections and must never merge.
- **Callable count measures what was READ, not what is worth calling.** A large or
  incidental repo scores high. That judgement is the use/trial/avoid verdict's job,
  and it stays human.

Where a commit was read but nothing public was found, the skill says so. Where
nothing was read, it names the command instead of omitting the section — a silent
gap reads as "this package has no API".

Cost is about 7 GitHub API calls per card, and runs are resumable: a card already
read is skipped unless you pass `--force`.

## Subjects

The library is organised into shelves by subject, mirroring PaperAgent's
one-folder-per-subject layout. Thirteen ship in `subjects.example.json`
(copied to `subjects.json`, which is yours to edit):

`structure_prediction`, `molecular_simulation`, `protein_design`,
`protein_language_models`, `free_energy_kinetics`, `cheminformatics`,
`ml_frameworks`, `workflow_hpc`, `agents_llm`, `knowledge_literature`,
`data_storage`, `bioinformatics`, `structure_analysis`.

Add your own:

```bash
python3 -m repoagent subjects --new kinetics_md --label "Kinetics & MD" \
    --terms "residence time,k_off,milestoning" --origins "westpa/westpa"
python3 -m repoagent subjects --classify
```

Three properties worth knowing:

- **A subject is a browsing axis, never a retrieval key.** The design settled on
  free-text capability and task phrasings so an agent never has to map a task into
  a controlled vocabulary. `find` *reports* a card's subject and never matches on
  it; changing the taxonomy cannot change what gets found.
- **A subject you set by hand is sticky.** `subjects --classify` leaves it alone
  unless you pass `--force`. (The same ownership rule the drift flags needed: a
  re-seed's schema default once silently cleared four real findings.)
- **`unsorted` is an honest answer.** 278 of 379 cards carry nothing but a name —
  they came from the knowledge graph as bare `repo::` nodes — so there is nothing
  to classify on until their docs are ingested. Guessing them onto the nearest
  shelf would be worse than saying so. Assignments resting on a single keyword are
  marked `weak` and flagged in the Library for review, because one term put
  `fpocket` (a pocket finder) under molecular simulation.

## Secrets

A card never holds a credential. It holds a **pointer**:

```json
"secrets": [{"env": "CHROMA_API_KEY", "note": "Chroma"}]
```

The value lives in the Obsidian vault (`Tokens for login/`) and is read only at
install time. This is not fussiness: the corpus is diffed nightly, rendered into
`SKILL.md` files, handed to agents and shown in a dashboard, so a value in a card
is a value published four ways.

Three guards, because the rule is only as good as its enforcement:

- `install-platform` writes `${VAR}` into the generated script, never the value,
  and the script sources a 0600 file placed out of band. The script itself lands
  on a shared filesystem, so it must stay clean.
- Everything returned or written to a card goes through `tokens.redact()` first —
  a failing install echoes its own command line.
- `emit.lint` fails a rendered skill that looks like it carries a live token.

`tokens --check` reports whether each pointer resolves and never prints a value.
Resolution refuses anything under 12 characters: token notes commonly pair the
value with a fenced usage snippet, and an earlier parser returned the closing
``` fence as a 3-character "credential" and called it found.

## Verification tiers

`verified_on` records which tier was reached, and emitted skills state the ceiling in prose:

| tier | proves | via |
|---|---|---|
| 1 | installs and imports inside the allocation; no tile, no PBS job | `register_tool` smoke |
| 2 | tier 1 plus a compute-node probe (nodename, device enumeration), zero GPUs | `+ run_code` |
| 3 | real pinned-tile execution | **not reachable over this MCP surface — never claimed** |

A verification carries the `sha` it was proven against, so the drift sweep invalidates it rather than leaving a green mark on a recipe whose upstream has moved.

## Not in v1

AST-extracted signatures; capture-on-success recipe capture; agent-derived
summaries; the `.app` shell; non-git kinds (`pypi`/`conda`/`hf` — the field and
the platform map are kind-agnostic already, nothing populates them); the
approved-diff path into the 41 existing skills; the public MIT counterpart.
