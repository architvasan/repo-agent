"""The card schema: one record per software artifact.

Every "two fields, never one" pair in DESIGN.md lives here. They look like
redundant bookkeeping and are not - each one resolves a contradiction that
collapses back the moment someone merges it:

  pinned_sha / tracks        frozen verification point vs. the branch docs follow
  local / upstream           how to call it HERE vs. what the project CLAIMS
  verified_on / unverified   stamped by a real run on that machine vs. not
  platform.install_literal /  the path a recipe was proven at vs. the portable
    platform.install          form emitted into a skill body
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone

KINDS = ('git', 'pypi', 'conda', 'hf')

# Verification tiers. What each ACTUALLY proves, given loam's MCP surface:
#   1  installs and imports somewhere inside the allocation (register_tool's
#      smoke run - no PBS job, no EL tile, client agents report an empty device
#      pin by design, references/aurora.md:18-19).
#   2  the above plus a compute-node probe through run_code (nodename + device
#      enumeration). run_code is given ZERO GPUs under GPU sharing.
#   3  real execution pinned to a tile, via run_batch onto EL with gpus=1 and
#      the registered tool's `expects` contract enforced. Reachable ONLY when the
#      server was started with HPC_MIN_BATCH_ROWS=1: the default floor is 32 rows
#      / 2 distinct jobs (_MIN_BATCH_ROWS, _MIN_BATCH_DISTINCT). Note loam's own
#      code_generator prompt forbids probe batches for ITS agents; this is
#      RepoAgent's own batch, labelled and not exposed to loam.
TIER_MEANING = {
    1: 'installs and imports inside the allocation; no tile, no PBS job',
    2: 'tier 1 plus a compute-node probe (nodename, device enumeration), zero GPUs',
    3: ('real pinned-tile execution via run_batch with the registered tool\'s '
        'output contract enforced'),
}
MAX_REACHABLE_TIER = 3
CHECKOUT_UPSTREAM = 'upstream-clone'
CHECKOUT_FORK = 'personal-fork'
CHECKOUT_STALE = 'stale-name-only'


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def today() -> str:
    return date.today().isoformat()


def norm_origin(url: str) -> str:
    """github.com/owner/name - scheme, auth, .git and trailing junk removed."""
    u = (url or '').strip()
    u = re.sub(r'^[a-z+]+://', '', u)
    u = re.sub(r'^git@([^:]+):', r'\1/', u)
    u = re.sub(r'^[^/@]+@', '', u)
    u = re.sub(r'\.git$', '', u.rstrip('/'))
    u = re.sub(r'[.,;:)\]]+$', '', u)
    return u.lower()


def norm_key(card: dict) -> str:
    """Dedup identity. Stable across sources, which is what lets three seeders
    and the live fallback all write through one chokepoint without collisions."""
    kind = card.get('kind') or 'git'
    origin = norm_origin(card.get('origin') or '')
    if origin:
        return f'{kind}:{origin}'
    name = (card.get('name') or '').strip().lower()
    if not name:
        # A card with neither origin nor name has no identity. Returning
        # "git:name:" for it sent every such write to ONE shared phantom card:
        # a partial update that omitted `name` (legal everywhere else, since
        # _merge fills gaps from the stored card) was silently re-keyed off its
        # own card, upsert reported success, and the annotation was findable
        # only by grepping the JSONL. Fail loudly instead; a caller updating an
        # existing card can always pass the key's own name.
        raise ValueError(
            f'cannot key a card with neither origin nor name: {dict(card, platforms="...")!r}. '
            'A partial update of a name-keyed card must carry its name.')
    return f'{kind}:name:{name}'


def platform_entry(**kw) -> dict:
    """One machine's deployment facts. Drifts on its own clock, which is why it
    carries its own verified_on rather than inheriting the card's."""
    e = {
        # POINTERS ONLY: [{'env': 'CHROMA_API_KEY', 'note': 'Chroma'}]. The value
        # lives in the Obsidian vault and is read at install time; putting one in
        # a card would publish it to every skill, diff and dashboard.
        'secrets': [],
        'fork': None,            # machine-specific fork, e.g. IDP-biologics/boltz-pvc
        'modules': [],           # module load lines
        'env': {},               # ZE_AFFINITY_MASK, device strings, ...
        'install': [],           # PORTABLE form: ${VARS}, emitted into skill bodies
        'install_literal': [],   # the form actually proven, with real paths
        'verified_on': None,     # structured; only a real run may write it
        # An environment the USER already had on this machine, observed read-only.
        # It informs a recipe (these versions demonstrably coexist here) but is
        # NEVER a verification: it carries no sha, so it cannot say WHAT was
        # installed, only that something by that name works. Kept in its own
        # field so the two claims can never be mistaken for each other.
        'reference_env': None,   # {path, python, packages, observed_at, note}
        'blocked': '',           # known-broken here, and why; rendered BEFORE the recipe
        # Whether the tool's OUTPUT can be trusted, which has nothing to do
        # with whether it installs. A generator whose weights are half-trained
        # installs perfectly and returns noise.
        #   ''           -- nobody has judged the science.
        #   'do_not_use' -- someone who knows says the output is not usable.
        'trust': '',
        'trust_why': '',
        # Why it is blocked, which is NOT the same fact as that it is blocked.
        # 'failed'    -- it was run here and it failed; the text says how.
        # 'not_tried' -- it was never run here. Saying 'does not install' about
        #                this is a claim nobody earned.
        'blocked_kind': 'failed',
        'notes': '',
        'source': None,          # where the recipe was harvested from
        'weights': None,         # see weights_spec(); None means NOT YET ASSESSED
        # The directory a command must run FROM, when it resolves its own
        # arguments relative to the CWD. rfd4-generate takes `inputs=X.yaml` and
        # looks for X.yaml in the CWD, so the identical command succeeds from the
        # inputs directory and dies with "Input path X.yaml does not exist"
        # anywhere else. That cost a pinned GPU tile to learn, and it was learned
        # WITH the upstream test script in hand -- an agent reading prose notes
        # will miss it. A structured field is rendered as its own instruction.
        'run_from': '',
        'run_from_why': '',      # what breaks when you run from elsewhere
        # The top-level module(s) an agent actually types after `import`. Keep it
        # here, not inferred: a repository name, a distribution name and an import
        # name are three different strings. RFD4-Proteina installs as
        # rfd4_proteina and imports as `rfproteina`; every obvious guess fails.
        'import_modules': [],
    }
    e.update(kw)
    return e


def weights_spec(**kw) -> dict:
    """What a tool needs BESIDES its code, and whether it is already on disk.

    A verified card proves the code imports. It says nothing about the 109 GB of
    ESM checkpoints or the 9.1 GB RFD4 snapshot the tool cannot run without, so
    an agent handed a verified card could still burn a queue slot discovering
    there are no weights. This records the data as explicitly as the code.

    `required` is THREE-STATE and defaults to None = NOT ASSESSED. Absence of
    evidence is not evidence a tool needs nothing: only 121 of 399 cards carry
    README text, so a detector that wrote False on silence would assert for 278
    cards a fact it never checked. False means someone established there are no
    weights; None means nobody has looked.

    `observed` follows the verified_on rule -- only a real filesystem check on a
    named host may write it, because "the weights are there" is exactly the kind
    of claim that rots when someone clears a scratch directory.
    """
    w = {
        'required': None,        # True / False / None = NOT ASSESSED
        'why': '',               # what fails without them
        'source': '',            # HF repo id, URL, Zenodo DOI, or a script path
        'source_kind': '',       # hf | url | zenodo | script | gated | bundled
        'gated': None,           # needs a token or a licence click
        'download': '',          # PORTABLE command, for an agent to run LATER
        'download_literal': '',  # the form actually proven, with real paths
        'approx_size': '',       # as CLAIMED by the docs, until observed says otherwise
        'dest': '',              # where the recipe would put them
        'env': {},               # vars that point at them, e.g. HF_HOME
        'observed': None,        # MEASURED only: see weights_observed()
    }
    w.update(kw)
    return w


def weights_observed(*, path: str, bytes_: int | None, host: str,
                     checked_on: str, tool_used: str = 'du -sh') -> dict:
    """Proof that weights are on disk RIGHT NOW, on a named host."""
    return {'path': path, 'bytes': bytes_, 'host': host,
            'checked_on': checked_on, 'tool_used': tool_used}


def verification(*, machine_class: str, queue: str | None, host: str | None,
                 gpu_pin: str | None, tier: int, tool_used: str, sha: str | None,
                 seconds: float | None = None, evidence: str | None = None,
                 queue_is_config_echo: bool = True) -> dict:
    """The only shape `verified_on` may take.

    A bare date cannot say WHAT was proven or AGAINST WHICH COMMIT - and a recipe
    proven at chai-lab@990ba49 is not proven once upstream moves, which is the
    whole reason the pin/drift machinery exists. `queue_is_config_echo` is true
    because pool_status() echoes the server's startup config, never the live
    scheduler, so the queue is a claim about how the server was started.
    """
    return {
        'machine_class': machine_class,
        'queue': queue,
        'queue_is_config_echo': queue_is_config_echo,
        'host': host,
        'gpu_pin': gpu_pin,
        'tier': int(tier),
        'tier_meaning': TIER_MEANING.get(int(tier), 'unknown'),
        'tool_used': tool_used,
        'sha': sha,
        'date': today(),
        'seconds': seconds,
        'evidence': evidence,
    }


def verified_summary(v) -> str:
    """One line for prose. Accepts the legacy string form too."""
    if not v:
        return ''
    if isinstance(v, str):
        return v
    return (f"{v.get('machine_class') or '?'} (host {v.get('host') or '?'}, "
            f"queue {v.get('queue') or '?'}) on {v.get('date')} at tier "
            f"{v.get('tier')} via {v.get('tool_used')}, against sha "
            f"{(v.get('sha') or '?')[:12]}")


def new_card(kind: str, origin: str, name: str = '', **kw) -> dict:
    if kind not in KINDS:
        raise ValueError(f'kind must be one of {KINDS}, got {kind!r}')
    origin = norm_origin(origin)
    card = {
        'kind': kind,
        'origin': origin,
        'name': name or origin.rsplit('/', 1)[-1],
        'url': f'https://{origin}' if origin.startswith('github.com') else '',

        # --- what it does (capability representation; no controlled vocabulary) ---
        # Browsing axis only - retrieval never consults it. 'unsorted' is an
        # honest answer, not a failure: 278 of 379 cards carry nothing but a
        # name, and guessing them onto a shelf would be worse than saying so.
        'subject': None,
        'subject_source': None,   # 'auto' | 'manual'; manual is sticky
        'subject_why': None,
        'subject_confidence': None,  # origin | firm | weak | none
        # Callable surface read from source at a sha. Checkable, and SEPARATE
        # from platform verification: knowing run_inference() exists says
        # nothing about whether the Aurora recipe runs.
        'api': None,
        # Your verdict on whether this package should be used at all. Set from the
        # dashboard; never inferred, because "nobody has judged it" and "judged
        # and rejected" must stay distinguishable.
        'review': None,          # {'verdict': use|avoid|trial|undecided, 'reason', 'at'}
        # Reports from PEOPLE WHO RAN IT, many, each attributed. A different kind
        # of claim from everything else on this card: `verified_on` is a
        # measurement, `review` is the curator's verdict, and this is somebody's
        # experience. Experience catches what neither of the others can -- that a
        # model installs perfectly and returns garbage, that a flag is needed
        # nobody documented, that it works but takes 40x longer than you expect.
        # APPENDS on merge: a second reviewer must never overwrite the first.
        'reviews': [],
        # Free text appended to the emitted SKILL.md. Lives on the CARD, not in
        # the .md: the file is regenerated on every emit, so an edit made to it
        # directly would be silently discarded at the next drift run.
        'skill_addendum': None,
        'capability': '',          # free text: what this does for you
        'task_phrasings': [],      # concrete phrasings it answers
        'entry_points': [],        # names in v1; AST-extracted signatures in v2
        'consumes': [],            # speculative skill_graph keys - inert today
        'produces': [],

        # --- upstream truth: what the project CLAIMS ---
        'pinned_sha': None,
        'pinned_verified': None,
        'tracks': None,
        'head_sha': None,
        'head_checked': None,
        'drifted': False,
        'archived': False,
        'renamed_from': None,
        'capabilities_verified': [],   # [{claim, present, permalink, sha, verified}]

        # --- local truth: how to call it HERE ---
        'local': {
            'canonical_path': None,
            'canonical_sha': None,
            'checkout_class': None,
            'diverges_from_upstream': None,
            'other_checkouts': [],
        },

        # --- per machine ---
        'platforms': {},

        # --- human authority ---
        'preference': {},   # task -> True; a hard pin with a reported escape hatch

        # --- docs ---
        'docs': {'readme': None, 'doc_paths': [], 'fetched': None, 'readme_sha': None},

        'source': None,
        'added_at': now(),
        'unresolved': None,   # honest state: why this could not be confirmed
    }
    card.update(kw)
    card['key'] = norm_key(card)
    return card


def hook(card: dict) -> str:
    """One line for a shelf card. README first real paragraph, no LLM (v1).

    Rejects what a naive first-paragraph grab actually returns: badge rows
    (protenix opened with an emoji nav bar) and status banners (argo_bridge
    opened with "!IMPORTANT This project is now archived").
    """
    if card.get('capability'):
        return card['capability'].strip().split('\n')[0][:240]
    readme = (card.get('docs') or {}).get('readme') or ''
    readme = re.sub(r'!\[[^\]]*\]\([^)]*\)|\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)',
                    ' ', readme)
    for para in readme.split('\n\n'):
        # Reject nav/badge rows BEFORE entity-stripping: protenix opens with
        # "Protenix Web Server &bull; Protenix-v1 &bull; ..." which survives
        # stripping as clean prose and became its catalog description.
        if para.count('&bull;') + para.count('|') + para.count('ullet') > 1:
            continue
        if sum(ord(ch) > 0x2000 for ch in para) > 1:      # emoji / symbol row
            continue
        stripped_links = re.sub(r'https?://\S+', '', para)
        if len(stripped_links.strip()) < 0.5 * len(para.strip() or ' '):
            continue                                       # mostly a bare URL
        t = re.sub(r'[#>*`_\[\]()]|<[^>]+>|https?://\S+', ' ', para)
        t = re.sub(r'&[a-z]+;|&#\d+;', ' ', t)
        t = re.sub(r'\s+', ' ', t).strip()
        if len(t) < 40:
            continue
        low = t.lower()
        if low.startswith(('http', 'license', 'build status', '!important',
                           'important', 'note:', 'warning:', 'deprecated')):
            continue
        letters = sum(ch.isalpha() or ch.isspace() for ch in t)
        if letters / max(len(t), 1) < 0.80:      # emoji / symbol wall
            continue
        if t.count('|') > 2 or t.count('•') > 1:
            continue
        return t[:240]
    return ''


def embed_text(card: dict) -> str:
    """What the vector matches on. Composed, NOT the raw README - license
    boilerplate and CI badges dilute the vector and lose to a one-line match."""
    parts = [
        card.get('name') or '',
        card.get('capability') or '',
        ' '.join(card.get('task_phrasings') or []),
        ' '.join(card.get('entry_points') or []),
        ' '.join(sorted(card.get('platforms') or {})),
        ' '.join(card.get('produces') or []),
        (card.get('docs') or {}).get('digest') or '',
    ]
    return '\n'.join(p for p in parts if p.strip())


def same_commit(a: str | None, b: str | None) -> bool:
    """True when two sha strings name the same commit.

    A verification may record an ABBREVIATED sha while the card pins the full
    40-character one. Comparing those with `!=` reported a fresh verification as
    stale, and because the warning then truncated BOTH to 12 characters for
    display it read:

        "proven against sha aaccdd2ad072, but this card is now pinned at
         aaccdd2ad072. Treat it as unverified."

    -- telling an agent to distrust a tool that had just been proven on a real
    run, with two identical shas as the evidence. Inverting a true verification
    is the worst failure this corpus can have, so a prefix counts as a match.

    Below 7 characters an abbreviation is not specific enough to identify a
    commit, so it is treated as a MISMATCH rather than a match: a false stale
    warning is recoverable, a false "verified" is not.
    """
    a = (a or '').strip().lower()
    b = (b or '').strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 7 and long_.startswith(short)


def _distinguishing_len(a: str, b: str, floor: int = 12) -> int:
    """How many characters of two shas must be shown for them to look different.

    Truncating both to a fixed 12 can print two DIFFERENT shas identically,
    which is how the stale warning came to contradict itself on screen.
    """
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return max(floor, i + 1)
    return max(floor, min(len(a), len(b)))


def serve_warnings(card: dict, ttl_days: int = 7) -> list[str]:
    """Warnings that MUST reach the weak agent as prose. It will not infer
    caution from `drifted: true` (DESIGN.md -> Freshness)."""
    w = []
    # First, and ahead of every machine check below, because all of those ask
    # whether the tool RUNS and these two ask whether its answers mean anything.
    # Kept HERE rather than in emit so the dashboard and the emitted skill cannot
    # disagree: the skill used to hoist a do_not_use report that the dashboard
    # never showed at all.
    for r in (card.get('reviews') or []):
        if r.get('verdict') == 'do_not_use' and r.get('author'):
            txt = (r.get('text') or '').strip()
            w.append(f"A USER REPORTS THIS DOES NOT WORK USABLY -- {r['author']}"
                     + (f': "{txt}"' if txt else '')
                     + '. See "What users report" below.')
    for mach, pl in sorted((card.get('platforms') or {}).items()):
        if (pl or {}).get('trust') == 'do_not_use':
            why = (pl.get('trust_why') or '').strip()
            w.append(f'DO NOT USE THE OUTPUT: on {mach} this tool installs and runs, '
                     f'but its results are not usable.' + (f' {why}' if why else ''))
    if card.get('drifted'):
        w.append(
            f"DRIFT: upstream HEAD ({(card.get('head_sha') or '?')[:12]}) has moved past the "
            f"commit these claims were verified against ({(card.get('pinned_sha') or '?')[:12]}, "
            f"verified {card.get('pinned_verified')}). Invocation details below may be stale - "
            f"check against the repo before trusting a flag name.")
    if card.get('archived'):
        w.append('ARCHIVED: upstream repository is archived and will not be updated.')
    if card.get('unresolved'):
        w.append(f"UNRESOLVED: {card['unresolved']}")
    if not card.get('pinned_sha'):
        # Two different facts used to share one sentence. No pinned_sha means no
        # claim was checked against upstream SOURCE -- that is true and worth
        # saying. "Treat every invocation detail as unconfirmed" is a different
        # claim, and it is FALSE for a card whose commands were proven by a real
        # run on a real machine.
        #
        # 19 of 33 packed cards that had RUN on an Aurora compute node were
        # headlined UNVERIFIED under "Read this first". A drilled agent read it,
        # distrusted working instructions, and said so: "The card is marked
        # UNVERIFIED and says signatures are not extracted; in practice `fpocket
        # -f` and `mdpocket -h` both work as documented." Telling a weak agent not
        # to trust the one thing that IS proven is the opposite of this corpus's
        # job, and it is the same class of error as claiming false success --
        # only inverted, and so easier to miss.
        ran = []
        for _m, _p in (card.get('platforms') or {}).items():
            _v = _p.get('verified_on')
            if isinstance(_v, dict) and (_v.get('tier') or 0) >= 2:
                ran.append(f"{_m} (tier {_v['tier']})")
            elif isinstance(_v, str) and _v.strip():
                ran.append(_m)
        if ran:
            w.append('NOT PINNED TO A COMMIT: no capability claim here was checked '
                     'against upstream source, so a FLAG NAME or SIGNATURE may be '
                     'stale. The commands themselves are not guesswork: this tool '
                     'was run on ' + ', '.join(sorted(ran)) + ' and the recipe '
                     'below is what ran. Trust the recipe; verify flags against '
                     'the repo.')
        else:
            w.append('UNVERIFIED: no capability claim in this card has been checked '
                     'against upstream source, and no run is recorded on any '
                     'machine. Treat every invocation detail as unconfirmed.')
    stale, partial = [], []
    for name, p in (card.get('platforms') or {}).items():
        v = p.get('verified_on')
        if not v:
            stale.append(name)
            continue
        if isinstance(v, dict):
            if v.get('sha') and card.get('pinned_sha') and \
                    not same_commit(v['sha'], card['pinned_sha']):
                # Show enough of each sha to actually tell them apart.
                n = _distinguishing_len(v['sha'], card['pinned_sha'])
                w.append(
                    f"STALE VERIFICATION: the {name} recipe was proven against "
                    f"sha {v['sha'][:n]}, but this card is now pinned at "
                    f"{card['pinned_sha'][:n]}. Treat it as unverified.")
            if int(v.get('tier') or 0) < MAX_REACHABLE_TIER:
                partial.append((name, v))
    if stale:
        w.append('UNVERIFIED PLATFORMS: the install recipe for '
                 + ', '.join(sorted(stale))
                 + ' has never been confirmed by a job that actually ran there. '
                   'It may waste a queue slot and allocation.')
    for name, v in partial:
        w.append(
            f"PARTIALLY VERIFIED ({name}): proven only to tier {v.get('tier')} - "
            f"{v.get('tier_meaning')}. Real execution pinned to a GPU tile has "
            f"NOT been confirmed, so a device or affinity error can still appear "
            f"on first real use.")
    div = (card.get('local') or {}).get('diverges_from_upstream')
    if div:
        w.append(f'LOCAL DIVERGENCE: the checkout on disk differs from upstream ({div}). '
                 'Signatures here describe the local checkout, which is what runs.')
    return w


def user_review(author: str, verdict: str, text: str = '', used_for: str = '',
                machine: str = '', at: str = '') -> dict:
    """One person's report of actually using the tool.

    `verdict` is deliberately coarse -- worked / caveat / do_not_use -- because a
    5-star scale invites an average, and averaging these is wrong: one credible
    "this returns garbage" is not cancelled by four "installed fine".
    """
    VERDICTS = ('worked', 'caveat', 'do_not_use')
    if verdict not in VERDICTS:
        raise ValueError(f'verdict must be one of {VERDICTS}, got {verdict!r}')
    if not (author or '').strip():
        raise ValueError('a review needs an author: an unattributed report is a rumour')
    return {
        'author': author.strip(),
        'verdict': verdict,
        'text': (text or '').strip(),
        'used_for': (used_for or '').strip(),   # what they ran it FOR
        'machine': (machine or '').strip(),
        'at': at or now(),
    }
