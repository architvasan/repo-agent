# RepoAgent — settled design

_Design tree settled 2026-12-14 via a grilling session. Nothing built yet. Decisions below are the user's; facts are cited to where they were verified._

## Purpose

A systematic way for a **weaker-than-Claude agent** (Nemotron-class; also named: inkling, musespark) to (1) find the right tool for a task, (2) obtain correct, current docs and invocations for it, and (3) write HPC campaign code on the fly against it — with **full human transparency** over which tools agents used and how.

## The problem, measured

- **0 of 41** skills in `~/.claude/skills/` declare an `upstream:` block; only 3 mention a GitHub URL at all.
- A verified pin list already exists — `_skillaxe/set_upstream.py::PINNED`, 10 skills → `repo@sha`, verified 2026-12-10, plus `INTERNAL` (6) and `UNRESOLVED` (5). **None of the 10 pins ever landed in a skill file.** Its docstring records "only 1 of 21 skills named its upstream repo."
- `phone-a-repo` is **stateless** — a thin `gh` wrapper (`resolve`/`pin`/`search`/`verify`/`readfile`) with no cache, so every `verify` re-burns the code-search rate limit its own docs name as the binding constraint.
- **No docs path exists anywhere.** `readfile` pulls one file at a pinned sha; nothing walks a README or `docs/`, and there is no docs cache on disk.
- **39 third-party clones** (+6 nested) sit in `~/Desktop/Code/` with nothing linking them to the skills that wrap them; verification goes to GitHub HEAD even when a diverged checkout is what actually runs.
- **Task → tool discovery does not exist.** `resolve` needs the tool's name. The Hermes KG's 299 `repo::github.com/*` nodes come from paper full-texts, not capabilities.

## Two tensions, and their resolutions

1. **"Docs that stay current" vs. "a pinned sha."** A pin is frozen; tracking HEAD is its opposite. → **Two fields, never one** (see Freshness).
2. **"Widen the search space" vs. "use the repo I told you to."** Same dial, opposite directions. → **Per-task hard pin with a reported escape hatch** (see Preference).

## Decisions

### Scope
- Curation (a durable corpus) + doc grounding are the spine; **discovery is in scope and is the real value**.
- Consumers are **agent and human equally**. Assume the weakest model.

### Record
- One card per artifact. Polymorphic `kind`: `git | pypi | conda | hf`. Field present from v1; non-git **populated in v2**.
- A kind-agnostic **`platforms{}` map** per card — each entry carries its own fork pointer, module loads, env vars (`ZE_AFFINITY_MASK`, device strings), install command, and its own `verified` date. One card per repo keeps dedup-by-origin working and keeps three `boltz` cards from competing in search, while each platform drifts on its own clock.

### Freshness
- `pinned_sha` — the commit a capability claim was **verified against**, frozen, with its verification date.
- `tracks` — the branch whose docs get re-pulled.
- Nightly sweep compares HEAD to `pinned_sha`; divergence marks the card **`drifted`**, never silently refreshes it.
- On access: re-verify if stale and the network allows; if that fails or the agent is offline, **serve the stale card with the drift warning in the prose the weak agent reads**. Never silent — a weak model will not infer caution from a date field.

### Preference
- Per-task hard pin, with an escape hatch the agent **must report** when used. Immediate use case: 5 personal forks (`chai-lab`, `chroma_pvc`, `boltz_OLD`, `rhea`, `md4_torch`) where the fork is right and upstream is wrong.

### Truth split (local vs. upstream)
- **Local checkout = truth for "how to call it here"** — AST extraction and install recipes read from it.
- **Upstream HEAD = truth for "what the project claims"** — capability verification reads from it.
- Divergence is a **recorded fact, not an error**.
- Duplicate checkouts (3× `ramanathanlab/loam`, 3× `StructBioReasoner`, 2× `Jnana`, 2× `SciFM24-Tutorial`): canonical = the one a skill or `ENVIRONMENTS.md` points at, else most-recently-committed; the rest go in `other_checkouts` with divergence noted. This is also the answer to "what are these 100 directories".
- Classification must distinguish **upstream clone / personal fork / stale name-only dir**: an `origin`-owner check alone mislabels ≥5 dirs, `af2rave` is not a clone at all, and `Desktop/Code` is itself a git repo so a naive `git remote get-url origin` reports the parent's origin for every non-repo subdir.

### Docs depth
- Tiered. **All cards:** README + `docs/` tree walk. **In-use cards only:** AST-extracted entry-point signatures (v2) — needs a clone or tarball, and most cards are never invoked.
- Rationale: `run_inference(constraint_path=...)` extracted from an AST is copyable by a weak model; the same claim in prose gets paraphrased wrong.

### Capability representation
- Free-text "what this does for you" **+ concrete task phrasings**. **No controlled vocabulary** — a taxonomy would need maintaining forever and would lag every new method.
- Embedded `text` = `capability summary + task phrasings + entry-point names + platform tags`. **Not the raw README** — license boilerplate and CI badges dilute the vector.
- Every verified capability keeps its `gh` permalink at the pinned sha, so claims stay auditable.

### Platform recipes (Aurora / Polaris / other)
- Upstream READMEs will never document Aurora; that knowledge is the user's and currently scattered across `ENVIRONMENTS.md` (5 rows), `aurora-jobs` / `aurora-multinode-fold` (tile binding), `plm-seed-diversification` (XPU device gotcha), and `code::/flare/FRAME-IDP/.../RFD4-Proteina-Aurora/docs/` in the KG.
- **Seed by harvesting those; accrete by capture-on-success** — the agent records what actually worked.
- `verified_on: <machine> @ <date>` is stamped **only by a job that actually ran there** (`aurora-jobs` already holds a persistent SSH that can stamp it). Otherwise the entry is explicitly `unverified`, surfaced loudly in the generated instructions. An unverified recipe that looks verified burns a queue slot and node-hours.
- Machine-specific forks are real, not hypothetical: `IDP-biologics/boltz-pvc`, `architvasan/chroma_pvc`, `code::chai-lab-xpu`.

### Interfaces
- **Ground contract: a stdlib CLI, JSON in / JSON out** — the shape of `literature_dive.py`, which the PaperAgent map called "the best reusable seam in the system".
- Adapters over it: a **skill emitter** (Claude Code *and* loam, which also consumes skills), an **MCP server** (loam/Hermes), and the **localhost HTTP API** (dashboard). One engine, three faces.
- **Per-target emitter, not an intersection format** — divergence between harnesses stays one function. MCP deliberately optional: `loam-hpc` was failing `ECONNREFUSED` during this very session, and a corpus reachable only via MCP inherits that fragility.
- **One emitter target suffices today** (verified against loam@develop `976e365`, 2026-11-23). loam's skill format is a strict superset of Claude Code's: same `SKILL.md` filename (`skills.py:17`), same YAML frontmatter (`skills.py:131-138`), body as markdown; `name`/`description` are optional with a dir-name fallback. Emit **flat** `<root>/<skill-name>/SKILL.md` and both harnesses accept it. loam tolerates arbitrary nesting via `rglob`; Claude Code expects one level — flat satisfies both at no cost.
- **Point loam at the corpus directly**: `skills_dirs` is a configurable *list* resolved relative to the campaign YAML (`config.py:418,514`), with no hardcoded default; symlink the same root into `~/.claude/skills/` for the Claude side, as loam's own `skills/README.md:70-71` already instructs.
- **`systems:` is the native emission target for `platforms{}`** — values `aurora | polaris | jupiter | all` (`loam/systems.py`, `skills.py:43`), with per-system `references/<system>.md` files that loam resolves automatically (`agents.py:61-64`). Claude Code ignores the key as inert.
- **Bodies are delivered verbatim and uncapped** (`skills.py:36`), unlike `read_file`/`fetch_url` which cap at 20,000 chars — so full install recipes fit. Disclosure is two-stage: `name + description` only in the catalog (`skills.py:23-25`), body on demand via `read_skill`. **`description` is therefore the only text that drives selection**, which makes it the same string capability-search must match on.
- loam already treats skills as authoritative: `prompts/code_generator.md:5` — "A skill is authoritative over your memory and over invocation details in the instruction."
- **Not the surface to plug into:** loam's `register_tool`/`list_tools` MCP registry (`skills/hpc-deployment/scripts/mcp_server.py:388-423`) holds *frozen, versioned, smoke-tested executable stages with output contracts*, generated downstream by the agent itself. The division is explicit — skills carry *how to invoke*; the registry carries *proven code*. A repo corpus belongs on the skill side.

### Human surface (four views, in priority order)
1. **Usage log** — which card served which agent, when, at which sha, and whether it was `drifted` or `unverified` at serve time. Nearly free, since every serve passes one chokepoint; it is what makes the system trustworthy.
2. **Drift board** — pins whose HEAD moved, platform recipes past TTL, cards never verified on Aurora.
3. **Pin manager** — where per-task preferences get set.
4. **Browse shelves** — a walkable library: README / agent-derived summaries per repo, with outbound links to GitHub.

### Build strategy
- **Fresh build in `repo_agent/`, lifting as we go.** Not a fork of `science_library_agent`: it has no fetcher interface (`fetch_subject` is a hardcoded `if/elif`, so a GitHub source cannot be added without editing core), no record-field schema in config (only paths and counts), a 934-line god-module, and 899 lines of inline HTML/JS with paper field names baked in.
- **First move: the source registry** `fetch_subject` never had.
- **Lift verbatim:** `playlists.py`, `desktop_app.py`, `scripts/build_mac_app.py`, `_safe`/`_bounded`, the lineage/state code, the shelves / card-modal / `share_export.py` pattern — and above all the **single-write-chokepoint discipline** of `append_records`.
- **Store:** FAISS + Arrow per `experiments-index` — MiniLM-384, `IndexFlatIP`, row-aligned, `fcntl` lock, and the `save_to_disk`-over-mmap trap already solved. Not PaperAgent's index-free whole-corpus re-read, which will not survive capability-level semantic search.
- **Corpus lives outside `repo_agent/` and is not git-committed**: it holds derived third-party README text, the nightly sweep would diff it every day and ruin the code history, and the code should be publishable without it. Cards stay JSONL so the corpus can earn its own repo later.
- **Config-driven from the first commit** (`config.json` + a `config_env.py`-style single source of truth), so the public split later is a near-free extraction.

### Scheduling and safety
- **Unattended: deterministic paths only** — `gh` pin/verify, drift sweep, clone-origin inventory, docs pull.
- **Reviewed: any LLM-authored instruction text.**
- Explicitly **not** PaperAgent's pattern (`daily_run.sh:73`, `claude -p --permission-mode bypassPermissions --add-dir <library> <vault>` on a 07:30 launchd job). For papers, worst case is a bad JSONL row. Here, auto-ingest-on-miss means fetching **attacker-controlled README text** and turning it into instructions a weak agent follows to write HPC job scripts. That path stays out of unattended, permission-bypassed execution.
- Also noted from PaperAgent and not inherited: **no file locking at all** (`fcntl`/`flock` absent) and `state.json` rewritten whole on every change — fine for one daily run, not for parallel Aurora fan-out.

## Platform verification via loam's hpc-deployment MCP (settled)

Verified against loam@develop `976e365`. The contract is narrower than it sounds, so these facts are load-bearing:

- **`register_tool`'s smoke run submits no PBS job.** There is no `qsub`/`qstat`/`sbatch`/`ssh` anywhere in `skills/hpc-deployment/scripts/` or `loam/launcher.py`. It runs one frozen script against the single `example` row, inside the already-running allocation, on whatever node hosts the round-robin client agent, within `HPC_TOOL_SMOKE_TIMEOUT` (120 s default). It takes no EL tile — on Aurora "EL owns tile placement and sets `ZE_AFFINITY_MASK` per task, so client agents report an empty device pin by design" (`references/aurora.md:18-19`).
- **No MCP tool accepts a queue, walltime, node count or account.** All of it is fixed at server start from `execution.hpc.allocation.*`. Worse, `_add_tolerant` (`mcp_server.py:42-63`) registers every tool with `additionalProperties: True` and **silently drops unknown kwargs** — `queue="debug"` is accepted and thrown away with no error.
- **`list_tools` drops the `smoke` dict**, so the host a tool was proven on is only in `<base>/tools/<name>/v<N>/tool.json`, read via `inspect_filesystem(cat)`.
- **`register_tool` is idempotent** on `sha + params + defaults + call + expects`, returning `existing: true` without bumping a version — which is what makes a nightly re-verify free.
- **`venv_path` is the venv ROOT**, not an interpreter: `_python()` joins `bin/python` onto it.
- **`call: "json"`** means argv is literally `["input.json"]` — a params file in the attempt dir, not stdin.
- **`expects` globs relative to the attempt dir**, before promotion. Exit 0 without a declared output counts as failed and quarantines the artifacts.

### Decisions

- **Tiers, and what each may claim.** `1` = installs and imports inside the allocation (`register_tool` smoke; no tile, no PBS job). `2` = tier 1 plus a compute-node probe via `run_code` (which gets zero GPUs under GPU sharing). **`3` = real pinned-tile execution, NOT reachable over this MCP surface** — `run_batch` forces ≥32 rows and ≥2 distinct jobs, and `loam/prompts/code_generator.md:22` forbids probe batches. Tier 3 is never claimed, and every emitted skill states the ceiling in prose.
- **Runner first, registry later.** RepoAgent registers a generated *probe* per card to borrow the smoke run; it does not register cards as pipeline tools. Tool names live in a flat global namespace keyed on `HPC_BASE_DIR`, shared across campaigns, and nothing is ever deleted — so filling it with 379 install-checks would be wrong. A real per-item runner, once written, belongs there.
- **Queue is a guard, not a request.** `verify-platform --queue debug` refuses to stamp unless `pool_status()` reports that queue. Because unknown kwargs vanish silently, reading the server's own config echo is the only honest check — and the record marks it `queue_is_config_echo: true`, since `pool_status` never reads the live scheduler.
- **Nightly is allowed**, reversing this document's earlier "never unattended" for this path. That rule was premised on PBS submission, which does not happen: the smoke runs inside an allocation already up, takes no tile, and is idempotent on repeat. A sweep with no server reachable **no-ops cleanly** (`McpUnavailable`, exit 0) and records the skip in `state['verification'][<machine>]`, so a permanently-skipped nightly is visible on the board rather than silent.
- **`verified_on` is structured**: `{machine_class, queue, queue_is_config_echo, host, gpu_pin, tier, tier_meaning, tool_used, sha, date, seconds, evidence}` plus `compute_node_probe` at tier 2. The `sha` makes a verification **invalidate on drift** — a recipe proven at `chai-lab@990ba49` stops counting once the pin moves, and `serve_warnings` says so.


### Installing is not verifying

`install-platform` runs a card's recipe; `verify-platform` proves it imports on a
node. They are separate commands writing separate fields (`install_attempt` vs
`verified_on`) because a successful install says nothing about whether the thing
runs, and conflating them is how a corpus ends up with confident green marks on
software that has never executed.

Reading the three hand-entered Aurora recipes before running them found three
defects that a naive runner would have hit:

1. `source .../activate` and `pip install` are separate list items. Run each as its
   own subprocess and the activate is a no-op, so pip installs into the system
   python. They must run as ONE script in ONE shell.
2. The commands assume the frameworks module is loaded: `python -m venv
   --system-site-packages` only inherits torch+xpu if the base python IS the
   frameworks python. The card's `modules` list is now prepended rather than left
   to the worker's login shell.
3. `chroma_pvc` carries `api.register_key('<CHROMA_API_KEY>')`. Running it
   registers the literal placeholder as a key. Lines matching a placeholder-secret
   pattern are held back and reported as manual steps; a real key belongs in the
   environment, never in a card.

### Servers as first-class records

`servers` / `servers-new`. DEFINED (the YAML) and ACTIVE (`pool_status()`) are
reported separately and drift between them is flagged, for the same reason the
corpus splits `pinned_sha` from local checkouts: one is a claim, the other is what
is actually running, and silently preferring either loses the contradiction.


## Staging

**v1 → verify → v2 → verify → v3.**

### v1 — the seeded corpus that serves
Card schema with `platforms{}`; source registry; seed from the three existing sources (10 `PINNED` shas + 39 clone origins + 299 KG `repo::` nodes, deduped); README/`docs` ingestion; `gh` verify + nightly drift sweep; generated `SKILL.md` into its own namespace; corpus-first retrieval with live fallback and auto-ingest; **minimal browse** (server, shelves, card modal, GitHub outlink, hook = README first paragraph, no LLM) — because the v1 gate cannot be judged without walking the corpus behind it.

**Gate:** a Nemotron-class model, handed one task and nothing else, emits a **correct Aurora invocation** — right fork, right module loads, right tile binding — for a seeded repo, with no human in the loop, and the usage log shows which card and sha it read.

### v2 — the loop
AST extraction; capture-on-success recipe loop; agent-derived summaries; `.app` shell; non-git kinds (seeded from `ENVIRONMENTS.md`, whose 5 rows are already library + conda/pip command + weights to pre-cache). `pyrosetta` is the proof case: licensed wheels, not on GitHub, so a git-only corpus answers nothing.

**Gate:** a cold repo, end to end, twice — not in the seed → discovered via live fallback → ingested as a card → installed on Aurora → the recipe that actually worked captured back → and on a different day a **second** agent runs it from the card alone, no human. Plus: an AST-extracted signature matches what actually executes.

### v3 — public counterpart and retrofit
Public MIT config-driven repo; approved-diff path into the existing skills.

**Gate:** the **10 verified pins** land in `~/.claude/skills/` via approved diffs, so `set_upstream.py`'s "only 1 of 21" measurement stops being true; and the public repo passes the **config-swap test** — someone clones it, points `config.json` at their own library, and gets a working corpus with **zero code differing**. A required code fork means the config discipline failed and `science_library_agent`'s duplication tax is back (that fork runs ~4.7k lines twice: `paperlib` 934 vs 952, `serve_dashboard` 1676 vs 1678, near-identical line-for-line).

## Verified: consumer backends

Non-Claude, as stated. loam's deployed path is argo-proxy (`argo:gpt-5.6-luna`, `examples/loam.yaml:28-33`) and self-hosted `nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-BF16` on vLLM (`loam/nemotron.py`, `examples/nemotron/serving-profile.json`), both through an OpenAI-compatible surface (`config.py:49-86`). Anthropic is available only as a bare pydantic-ai model string. The codebase already compensates for weak instruction-following: `mcp_server.py:42-46`'s `_add_tolerant` exists because "Weak models hallucinate extra kwargs." **Write emitted bodies explicit and literal; assume no Claude-grade inference.**

Only `validator` and `code_generator` see the skill catalog (`agents.py:117,120`); `reviewer` has `read_skill` but no catalog; `reasoner` has neither.

## Emission contract (settled)

- **Flat layout**: `<corpus-root>/<skill-name>/SKILL.md`, bundled files under `references/` and `scripts/`.
- **Frontmatter**: `name`, `description`, `systems` (from the card's `platforms{}`), plus `consumes:`/`produces:` artifact types derived from the capability field — e.g. `chai` consumes `sequence`, produces `structure`. The last two are **speculative, not part of either harness's current contract**: both loaders ignore unknown keys, so they cost two lines and make the corpus composable on day one if `skill_graph.py` ever lands on develop. Nobody should read them as load-bearing.
- **Paths and accounts are parameterized in the body** — `${LOAM_SOFTWARE_ROOT}`-style env vars and `${PBS_ACCOUNT}`, never a literal `/flare/...` or `-A <account>`. This satisfies loam's lint (`skills.py:41-54,93-99`) but the real reason is correctness: a concrete path copied verbatim by a weak agent on a different allocation fails. **The literal verified path stays in the card** as provenance for where the recipe was proven — card records the fact, emitted skill carries the portable form.
- **Write bodies explicit and literal.** The consumers are argo-proxy GPT and Nemotron-on-vLLM; assume no Claude-grade inference.

## Local loam checkouts (the skew we designed for)

Verified read-only against live develop `976e365`:

| Directory | Branch | vs. develop |
|---|---|---|
| `loam-develop` | detached HEAD | **identical**, clean tree — authoritative mirror |
| `loam` | `feat/validation-checking` | 2 ahead, 0 behind; 14 modified + ~25 untracked |
| `loam_developing/loam` | `kg-construction-viz` | 5 ahead, 0 behind |
| `loam-hpc-reclaim` | `fix/hpc-batch-reclaim-orphaned-rows` | **truly diverged** — 26 behind / 59 ahead; pre-port layout with no `loam/` package at all, a different framework ("Hermes") |

`loam/skills.py` is byte-identical to develop in the first three, so the contract above holds for all current checkouts. `loam-hpc-reclaim` is the textbook `other_checkouts` case: same origin, unusable as a truth source.
