"""Emit a card as SKILL.md - the one format that serves BOTH harnesses.

Verified against loam@develop 976e365: loam's loader is a strict superset of
Claude Code's. Same filename, same YAML frontmatter, body verbatim and UNCAPPED
(skills.py:36, unlike read_file/fetch_url which cap at 20k). `name` and
`description` are optional there with a dir-name fallback; `systems:` is inert in
Claude Code. So: flat <root>/<skill-name>/SKILL.md satisfies both.

Two rules the body must obey, for different reasons:

* Literal paths and allocation accounts are PARAMETERIZED. loam's
  layout_problems() forbids /Users/, /flare/, /lus/, /e/project, /opt/aurora and
  `-A NAME`, but compliance is the lesser reason - a concrete /flare path copied
  verbatim by a weak agent on another allocation simply fails. The literal form
  stays in the card as provenance.
* Warnings are PROSE, at the top. A Nemotron-class model will not infer caution
  from `drifted: true`.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import hpcverify, cards

# The configured install root, parameterized first so the generic /flare rule
# below cannot shred it into ${LOAM_SOFTWARE_ROOT}/avasan/Software/...
def _root_rules(cfg):
    """On Aurora `/flare/<PROJ>` and `/lus/flare/projects/<PROJ>` are the SAME
    filesystem spelled two ways - the site profile uses the second, campaigns and
    skills usually the first. Both must map to the same variable, or one spelling
    silently becomes ${PROJECT_ROOT} while the other becomes the install root."""
    if not cfg:
        return []
    # Both CONFIGURED roots need this, not just the install root. project_root
    # was spelled only one way here, so a card naming the other spelling fell
    # through to the generic /flare/<proj> rule and shipped as an undefined
    # ${LOAM_SOFTWARE_ROOT} with its real path withheld -- 13 packed cards, each
    # one unfollowable. A drilled agent hit this live: the chai-lab card pointed
    # at ${PROJECT_ROOT}/agentic_campaign_09_26/.../models/chai, the variable was
    # empty, and the agent spent three steps guessing paths and running `find`
    # over a Lustre tree for weights the card already knew the location of.
    # Verified by comparing inodes on the machine itself: the short and long
    # spellings of a project directory resolve to ONE directory, so a card using
    # either must reach the same variable.
    pairs = [
        (cfg.get('software_root'),
         cfg.get('software_root_var') or 'REPOAGENT_SOFTWARE_ROOT'),
        (cfg.get('project_root'),
         cfg.get('project_root_var') or 'PROJECT_ROOT'),
    ]
    rules = []
    for raw, var in pairs:
        root = (raw or '').rstrip('/')
        if not root:
            continue
        spellings = {root}
        m = re.match(r'^/flare/(.+)$', root)
        if m:
            spellings.add(f'/lus/flare/projects/{m.group(1)}')
        m = re.match(r'^/lus/flare/projects/(.+)$', root)
        if m:
            spellings.add(f'/flare/{m.group(1)}')
        for sp in spellings:
            rules.append((sp, var))
    # Longest first ACROSS BOTH roots: software_root usually sits inside
    # project_root, so sorting per-root would let the shorter project spelling
    # claim a path that belongs to the install root.
    rules.sort(key=lambda r: len(r[0]), reverse=True)
    return [(re.compile(re.escape(sp)), '${' + var + '}') for sp, var in rules]


# (pattern, replacement) - replacement is an env var the campaign already sets.
PARAMETERIZE = [
    # /lus BEFORE /flare, and /flare anchored to a path boundary: otherwise the
    # generic rule matches the `flare/projects` substring inside a /lus path and
    # yields `/lus${LOAM_SOFTWARE_ROOT}/...`.
    (re.compile(r'/lus/[A-Za-z0-9_\-]+/projects/[A-Za-z0-9_\-]+'), '${PROJECT_ROOT}'),
    (re.compile(r'(?<![\w/])/flare/[A-Za-z0-9_\-]+'), '${LOAM_SOFTWARE_ROOT}'),
    (re.compile(r'/e/project/[A-Za-z0-9_\-]+'), '${PROJECT_ROOT}'),
    (re.compile(r'/opt/aurora/[0-9.]+'), '${AURORA_RELEASE}'),
    (re.compile(r'/Users/[A-Za-z0-9_\-.]+'), '${HOME}'),
    (re.compile(r'/home/[A-Za-z0-9_\-.]+'), '${HOME}'),
    (re.compile(r'(?<![\w-])-A\s+[A-Za-z0-9_\-]+'), '-A ${PBS_ACCOUNT}'),
    (re.compile(r'--account=[A-Za-z0-9_\-]+'), '--account=${PBS_ACCOUNT}'),
    (re.compile(r'^(\s*account:\s*)\S+', re.M), r'\1${PBS_ACCOUNT}'),
]

FORBIDDEN = re.compile(r'/flare/|/lus/|/e/project|/opt/aurora|/Users/'
                       r'|(?<![\w-])-A\s+(?!\$\{)[A-Za-z0-9_\-]+'
                       r'|--account=(?!\$\{)')


def parameterize(text: str, cfg=None) -> str:
    for pat, rep in _root_rules(cfg) + PARAMETERIZE:
        text = pat.sub(rep, text)
    return text


def _secret_leak(text: str) -> list[str]:
    """A rendered skill is published to agents; a live credential in one is the
    worst thing this corpus could emit. Cards hold pointers, so any value here
    means something bypassed that rule."""
    bad = []
    for pat, why in (
            (r'\bhf_[A-Za-z0-9]{20,}', 'huggingface token'),
            (r'\bgh[pousr]_[A-Za-z0-9]{20,}', 'github token'),
            (r'\bsk-[A-Za-z0-9]{20,}', 'openai-style key'),
            (r'(?i)\b(api[_ -]?key|token|secret|password)\s*[:=]\s*[A-Za-z0-9_\-]{16,}',
             'inline credential')):
        if re.search(pat, text):
            bad.append(f'SECRET LEAK: looks like a {why} in the rendered skill')
    return bad


def lint(body: str) -> list[str]:
    """Mirror of loam skills.py:41-54,93-99 so emission fails loudly, not in CI."""
    problems = []
    for m in FORBIDDEN.finditer(body):
        problems.append(f'forbidden literal at offset {m.start()}: {m.group(0)!r}')
    problems.extend(_secret_leak(body))
    return problems


def _slug(s: str) -> str:
    return re.sub(r'[^a-z0-9\-]+', '-', (s or '').lower()).strip('-')


def skill_name(card: dict, corpus: list[dict] | None = None) -> str:
    """The output directory name.

    Qualified with the owner ONLY when another card in the corpus wants the same
    name. Three cards called chai-lab (upstream, the Aurora fork, a personal
    fork) all wrote <root>/chai-lab/SKILL.md and silently overwrote each other,
    so the file on disk was whichever card emitted last -- in practice the
    unpinned one, clobbering the fork actually used on Aurora. An agent reading
    that skill got a real file describing the wrong repo, which is worse than a
    missing one.
    """
    base = _slug((card.get('name') or card.get('origin') or 'unknown').rsplit('/', 1)[-1])
    base = base or 'unknown'
    if corpus:
        same = [c for c in corpus
                if _slug((c.get('name') or c.get('origin') or '').rsplit('/', 1)[-1]) == base]
        if len(same) > 1:
            origin = card.get('origin') or ''
            parts = origin.split('/')
            owner = parts[-2] if len(parts) >= 2 else ''
            if owner:
                return f'{_slug(owner)}-{base}'
    return base


def _yaml_scalar(v: str) -> str:
    v = str(v).replace('\n', ' ').strip()
    if not v:
        return "''"
    if re.search(r'[:#\[\]{}&*!|>\'"%@`]', v) or v[0] in '-?,':
        return "'" + v.replace("'", "''") + "'"
    return v


def _yaml_list(vals: list[str]) -> str:
    return '[' + ', '.join(_yaml_scalar(v) for v in vals) + ']'


def frontmatter(card: dict, cfg=None, corpus: list[dict] | None = None) -> str:
    plats = sorted(card.get('platforms') or {})
    systems = [p for p in plats if p != 'local'] or ['all']
    desc = (card.get('capability') or '').strip().replace('\n', ' ')
    if not desc:
        desc = f"Software artifact {card.get('origin') or card.get('name')}."
    # description is the ONLY text in loam's catalog (skills.py:23-25) and so the
    # only thing driving selection - keep it a capability sentence, not a title.
    lines = [
        '---',
        f'name: {skill_name(card, corpus)}',
        f'description: {_yaml_scalar(desc[:300])}',
        f'systems: {_yaml_list(systems)}',
    ]
    if card.get('consumes'):
        lines.append(f"consumes: {_yaml_list(card['consumes'])}")
    if card.get('produces'):
        lines.append(f"produces: {_yaml_list(card['produces'])}")
    lines.append('---')
    return '\n'.join(lines)


def _superseded_warning(card: dict, corpus: list[dict] | None) -> str:
    """Warn, AT THE TOP, that this card is not the version in use.

    The verdict was already on the card -- but only as prose in `notes`, which
    rendered at line 142 of chai-lab's SKILL.md, long after the install block an
    agent copies. The pack's INDEX.md marks it, yet nothing stops an agent from
    opening a skill directory straight off the filesystem and never seeing the
    index at all.

    Returns '' unless some platform says definitive is False, so a card nobody
    has adjudicated stays silent rather than implying a verdict exists.
    """
    pref = card.get('preference') or {}
    losing = [k[len('definitive_on_'):] for k, v in pref.items()
              if k.startswith('definitive_on_') and v is False]
    if not losing:
        return ''
    winners = []
    for m in losing:
        for other in (corpus or []):
            if other.get('key') == card.get('key'):
                continue
            if (other.get('preference') or {}).get(f'definitive_on_{m}') is True:
                # Same tool, different fork: match on the repository's last path
                # segment, which is what survives a fork.
                a = (card.get('origin') or card.get('name') or '').rstrip('/').split('/')[-1]
                b = (other.get('origin') or other.get('name') or '').rstrip('/').split('/')[-1]
                if a.lower() == b.lower() or a.lower() in b.lower() or b.lower() in a.lower():
                    # Name it the way the pack does. Both chai cards are NAMED
                    # 'chai-lab', so a display name identifies nothing; skill_name
                    # qualifies duplicates with the owner, which is also the
                    # directory the agent must open.
                    winners.append((m, skill_name(other, corpus)))
    if winners:
        # One clause per machine, listing every card judged definitive there.
        # 'bindcraft' matches both BindCraft2-Aurora and FreeBindCraft-Aurora, and
        # repeating the machine once per match read as a stutter.
        by_machine: dict[str, list[str]] = {}
        for m, w in winners:
            if w not in by_machine.setdefault(m, []):
                by_machine[m].append(w)
        parts = []
        for m, ws in by_machine.items():
            which = ws[0] if len(ws) == 1 else ' or '.join(f'`{x}`' for x in ws)
            parts.append(f'on {m} install ' +
                         (f'`{which}`' if len(ws) == 1 else which) + ' instead')
        return ('NOT THE VERSION IN USE: ' + '; '.join(parts) +
                '. This card is kept for provenance.')
    return ('NOT THE VERSION IN USE on ' + ', '.join(losing) +
            ': another card was judged definitive there. Check the pack INDEX.md '
            'or the corpus before installing this one.')



def _root_exports(block, cfg) -> list[str]:
    """The export lines a command block needs before it will run.

    The recipes are stored in a PORTABLE form, spelled ${REPOAGENT_SOFTWARE_ROOT}
    so a card is not welded to one machine. Nothing ever told the reader to define
    it. 41 of the pack's skills referenced the variable and ZERO defined it, so a
    copied block died on `REPOAGENT_SOFTWARE_ROOT: unbound variable` -- which is
    exactly what happened when a model was finally given a shell and asked to
    follow a card: it failed on its first command and spent the rest of its budget
    guessing at the filesystem.
    """
    if not cfg:
        return []
    text = '\n'.join(block if isinstance(block, list) else [str(block)])
    out = []
    for var, key in (('software_root_var', 'software_root'),
                     ('project_root_var', 'project_root')):
        name = cfg.get(var) or ('REPOAGENT_SOFTWARE_ROOT' if var == 'software_root_var'
                                else 'PROJECT_ROOT')
        val = (cfg.get(key) or '').rstrip('/')
        # Trigger on the LITERAL root as well as the variable. Blocks reach this
        # helper in two different states: `install` is stored in portable form and
        # already spells ${REPOAGENT_SOFTWARE_ROOT}, but an `env` mapping holds the
        # real path and is only rewritten into ${PROJECT_ROOT} later, when body()
        # parameterizes the finished document. Testing for the variable alone saw
        # nothing to do on those blocks, so the export was omitted and the reader
        # was left with a variable that the same pass had just introduced.
        if val and (('${' + name + '}') in text or val in text):
            # A sentinel: body() parameterizes the whole document at the end,
            # which would rewrite this literal path straight back into
            # ${NAME} and leave `export NAME=${NAME}`, assigning nothing.
            out.append(f'export {name}=@@ROOTVAL:{name}@@')
    return out


# Machine-level accelerator facts. A card describes a TOOL; which accelerator the
# machine has is the same for every card on it, so no card said it -- and a drilled
# agent on an Intel machine reached for `nvidia-smi` at step 14 and learnt nothing.
# 28 of 33 tier-3 packed cards named nothing about the accelerator. The failure is
# quiet and expensive: torch.cuda.is_available() returns False on this hardware, so
# a tool "works" on CPU at a fraction of the speed and nothing reports an error.
ACCELERATOR = {
    'aurora': (
        'Intel Data Center GPU Max (Ponte Vecchio). **There is no CUDA here.**\n\n'
        '- 6 GPUs x 2 tiles = **12 tiles per node** under '
        '`ZE_FLAT_DEVICE_HIERARCHY=FLAT`; pin one rank per tile with '
        '`ZE_AFFINITY_MASK`.\n'
        '- In PyTorch use **`torch.xpu`**, not `torch.cuda`: `torch.xpu.device_count()`\n'
        '- To inspect devices use **`xpu-smi`** or **`sycl-ls`**. `nvidia-smi` is not '
        'installed and its absence says nothing about the GPUs.\n'
        '- `torch.cuda.is_available()` returns False on working hardware. Code that '
        'branches on it falls back to CPU silently -- no error, just a tool that '
        'appears to run and takes orders of magnitude longer.\n'
    ),
}


def _accelerator_note(machine: str, cfg=None) -> str:
    """One short block of machine truth, so a card does not have to repeat it and
    a reader does not have to discover it by running the wrong tool."""
    text = ((cfg or {}).get('accelerator_notes') or {}).get(machine) \
        or ACCELERATOR.get(machine)
    if not text:
        return ''
    return f'**Accelerator on {machine}:** {text}\n'

def body(card: dict, cfg=None, corpus: list[dict] | None = None) -> str:
    ttl = (cfg.get('drift_ttl_days') if cfg else 7) or 7
    warn = cards.serve_warnings(card, ttl)
    sup = _superseded_warning(card, corpus)
    if sup:
        # FIRST in the list: it decides whether to read the rest at all.
        warn = [sup] + list(warn)
    out: list[str] = []

    if warn:
        out.append('## Read this first\n')
        for w in warn:
            out.append(f'- **{w}**')
        out.append('')

    revs = [r for r in (card.get('reviews') or []) if r.get('author')]
    if revs:
        out.append('## What users report\n')
        out.append('These are REPORTS FROM PEOPLE, not measurements by this system. '
                   'They are not averaged: one credible "this returns garbage" is not '
                   'cancelled by four "it installed fine".\n')
        ICON = {'worked': 'WORKED', 'caveat': 'WORKED, WITH A CAVEAT',
                'do_not_use': 'DO NOT USE'}
        for r in sorted(revs, key=lambda x: x.get('at') or ''):
            bits = [f"**{ICON.get(r.get('verdict'), r.get('verdict'))}** -- "
                    f"{r['author']}"]
            if r.get('at'):
                bits.append(f" ({r['at'][:10]})")
            if r.get('machine'):
                bits.append(f" on {r['machine']}")
            if r.get('used_for'):
                bits.append(f", used for {r['used_for']}")
            out.append(''.join(bits))
            if r.get('text'):
                out.append(f"  > {r['text']}")
            out.append('')

    origin = card.get('origin') or ''
    out.append('## What this is\n')
    out.append((card.get('capability') or 'No capability recorded.').strip())
    out.append('')
    if origin:
        out.append(f'- Upstream: `{origin}`' + (f' ({card["url"]})' if card.get('url') else ''))
    if card.get('pinned_sha'):
        out.append(f"- Claims verified against commit `{card['pinned_sha']}` "
                   f"on {card.get('pinned_verified') or 'an unrecorded date'}.")
    if card.get('tracks'):
        out.append(f"- Docs track branch `{card['tracks']}`"
                   + (f"; upstream HEAD was `{card['head_sha']}` when last checked "
                      f"({card.get('head_checked')})." if card.get('head_sha') else '.'))
    lcl = card.get('local') or {}
    if lcl.get('canonical_path'):
        out.append(f"- A checkout exists on this machine at `{lcl['canonical_path']}`"
                   + (f" (branch `{lcl['canonical_branch']}`)" if lcl.get('canonical_branch') else '')
                   + '. **This is what actually runs here** - prefer it over upstream '
                     'for invocation details.')
        if lcl.get('other_checkouts'):
            out.append(f"- {len(lcl['other_checkouts'])} other checkout(s) of the same "
                       'upstream exist on this machine and are NOT canonical. Do not use them.')
    out.append('')

    api = card.get('api') or {}
    if api and not api.get('error'):
        sha = (api.get('sha') or '')[:12]
        out.append('## What you can call\n')
        out.append(f"Read from the source tree at `{sha}`. This is the package's "
                   'actual surface at that commit; it says nothing about whether '
                   'the install recipe below works on any machine.\n')
        if api.get('cli'):
            out.append('**Command line:**\n')
            for c in api['cli']:
                out.append(f'- `{c}`')
            out.append('')
        for m in api.get('modules') or []:
            funcs = m.get('functions') or []
            classes = m.get('classes') or []
            if not (funcs or classes):
                continue
            mod = m['path'].replace('/', '.').removesuffix('.py').removesuffix('.__init__')
            out.append(f'**`{mod}`**\n')
            for f in funcs:
                out.append(f"- `{f['signature']}`")
                if f.get('doc'):
                    out.append(f"  - {f['doc']}")
            for cl in classes:
                doc = f" - {cl['doc']}" if cl.get('doc') else ''
                out.append(f"- class `{cl['name']}`{doc}")
                for meth in (cl.get('methods') or [])[:6]:
                    out.append(f"  - `{meth}`")
            out.append('')
        if api.get('examples'):
            out.append("**Usage, from the project's own README:**\n")
            for ex in api['examples']:
                out.append('```')
                out.append(ex)
                out.append('```')
                out.append('')
    elif card.get('origin', '').startswith('github.com/'):
        out.append('## What you can call\n')
        out.append('**Not extracted yet.** No function signatures have been read '
                   'from this package\'s source, so this skill cannot tell you how '
                   'to call it. Run `repoagent api '
                   f"{card.get('key')}` to read them from the pinned commit.\n")

    if card.get('entry_points'):
        out.append('## Entry points\n')
        out.append('Names only - signatures are not yet extracted, so confirm an '
                   'argument before relying on it.\n')
        for e in card['entry_points']:
            out.append(f'- `{e}`')
        out.append('')

    verified = [v for v in (card.get('capabilities_verified') or []) if v.get('present')]
    if verified:
        out.append('## Verified capabilities\n')
        for v in verified:
            out.append(f"- `{v['claim']}` - present at "
                       f"[{v.get('path') or 'source'}]({v.get('permalink')})")
        out.append('')
    denied = [v for v in (card.get('capabilities_verified') or [])
              if v.get('present') is False]
    if denied:
        out.append('## Checked and NOT present\n')
        out.append('These terms were searched for in the pinned source and not found. '
                   'Do not use them.\n')
        for v in denied:
            out.append(f"- `{v['claim']}`")
        out.append('')

    plats = card.get('platforms') or {}
    if plats:
        out.append('## Running it per machine\n')
        for name in sorted(plats):
            p = plats[name]
            out.append(f'### {name}\n')
            v = p.get('verified_on')
            if v:
                out.append(f'Verified by a real run: {cards.verified_summary(v)}.\n')
                if isinstance(v, dict):
                    if int(v.get('tier') or 0) < 3:
                        out.append(
                            f"**Scope of that check:** {v.get('tier_meaning')}. "
                            f"Execution pinned to a GPU tile has NOT been confirmed, "
                            f"so a device or affinity error can still surface on "
                            f"first real use.\n")
                    if v.get('queue_is_config_echo'):
                        out.append(
                            f"The queue above ({v.get('queue')}) is what the MCP "
                            f"server was configured with at startup, not a reading "
                            f"from the live scheduler.\n")
                    cnp = v.get('compute_node_probe')
                    if cnp:
                        out.append('Compute-node probe:\n')
                        out.append('```json\n' + json.dumps(cnp, indent=1) + '\n```\n')
            else:
                out.append('**Not verified on this machine.** No job has confirmed this '
                           'recipe; it may waste a queue slot and allocation.\n')
            if p.get('fork'):
                out.append(f"Use the machine-specific fork `{p['fork']}`, not upstream.\n")
            if p.get('modules'):
                out.append('```bash\n' + '\n'.join(p['modules']) + '\n```\n')
            acc = _accelerator_note(name, cfg)
            if acc:
                out.append(acc)
            if p.get('env'):
                # Root exports belong HERE too, not only on the install block.
                # _root_exports was called at exactly one site -- install -- so a
                # card spelling ${PROJECT_ROOT} in its env (chai-lab's
                # CHAI_DOWNLOADS_DIR is the live example) shipped the variable
                # undefined, and the reader got a "Values withheld" note instead
                # of the path. On 2026-12-16 two campaigns each burned about
                # twenty of their forty steps hunting the filesystem for weights
                # that were on disk the whole time, because the one line naming
                # where they are expanded to nothing.
                env_lines = [f'export {k}={v}' for k, v in p['env'].items()]
                out.append('```bash\n' + '\n'.join(
                    _root_exports(env_lines, cfg) + env_lines) + '\n```\n')
            if p.get('blocked'):
                # Before the commands, not after: an agent that reads top-down
                # must learn the recipe is known-broken BEFORE it starts copying
                # steps out of the code block below.
                # 'does not install' is a MEASUREMENT. Asserting it over a recipe
                # nobody ran is the same species of false claim this corpus exists
                # to stop, and it contradicted the card's own text, which said
                # NOT RUN HERE one sentence later.
                if (p.get('blocked_kind') or 'failed') == 'not_tried':
                    head, tail = ('> **NOT TRIED ON THIS MACHINE.** ',
                                  '\n>\n> The commands below are the method as the project '
                                  'states it. Nobody has run them here, so they are '
                                  'UNVERIFIED -- not known-broken, and not known-good.\n')
                else:
                    head, tail = ('> **DOES NOT INSTALL ON THIS MACHINE.** ',
                                  '\n>\n> The commands below are kept so the failure is '
                                  'reproducible and so any later fix starts from them. Do not '
                                  'spend a queue slot on them expecting them to work.\n')
                out.append(head + p['blocked'].strip().replace('\n', '\n> ') + tail)
            # Filter through the stoplist BEFORE rendering. Making this field
            # visible turned dormant junk into an instruction: `reduce` carried
            # ['command_line', 'libtbx_refresh', 'update_het_dict', '__init__']
            # and would now have told an agent to `import command_line` -- for a
            # C++ program with no Python module at all.
            mods = [m for m in (p.get('import_modules') or [])
                    if m and m.lower() not in hpcverify.NOT_A_MODULE]
            if mods:
                # First line of any Python that uses this tool. Measured need:
                # asked for the import name, a model given a skill WITHOUT this
                # line answers "not stated" (correct) or guesses the repository
                # title (wrong, and fails on line 1).
                one = ', '.join(f'`{m}`' for m in mods)
                out.append(f"**Import as:** {one}"
                           + ('  — note this differs from the repository name.\n'
                              if any(m.lower().replace('_', '-')
                                     not in (card.get('name') or '').lower()
                                     .replace('_', '-') for m in mods)
                              else '\n'))
            # BEFORE the commands, not after: a reader who copies the block and
            # stops has already lost if the cd came later.
            if p.get('run_from'):
                out.append(f"**Run these from `{p['run_from']}`.** "
                           + (p.get('run_from_why') or
                              'This tool resolves arguments relative to the working '
                              'directory, so the same command fails elsewhere.')
                           + '\n')
            if p.get('install'):
                # HAND-OFF BLOCK: everything another person's agent needs to run
                # this without reading RepoAgent's source. The steps alone are
                # not enough -- they reference ${REPOAGENT_SOFTWARE_ROOT}, which
                # nothing else defines, and they only work in ONE shell because
                # of `source .../activate`. Both were learned the hard way here
                # and were previously known only to build_script().
                out.append('**To run this yourself:**\n')
                out.append('1. Pick a writable directory with room for source '
                           'trees and virtualenvs. The `export` at the top of the '
                           'block below is where it goes -- edit that one line.\n')
                out.append('2. Run the steps below as **one bash script**, not line by '
                           'line: a `source .../activate` in one shell does not '
                           'reach the next. Keep `set -u` OFF across the `module` '
                           "lines -- Lmod's bash init reads `ZSH_EVAL_CONTEXT` "
                           'without a default and dies under `nounset`.\n')
                if p.get('import_modules'):
                    mods = ', '.join(f'`{m}`' for m in p['import_modules'])
                    out.append(f'3. Confirm it worked by importing {mods} -- these '
                               'names were READ FROM THE SOURCE TREE, not guessed '
                               "from the package's title, so they are what actually "
                               'exists:\n')
                    first = p['import_modules'][0]
                    out.append(f'```bash\npython -c "import {first}; print({first})"\n```\n')
                else:
                    out.append('3. This card records no import name, so there is no '
                               'generic success check: read the steps and decide '
                               'what proves it for you.\n')
                # Prepend the export, or the first line of this block fails.
                ex = _root_exports(p['install'], cfg)
                out.append('```bash\n' + '\n'.join(ex + list(p['install'])) + '\n```\n')
                if ex:
                    out.append('The `export` line above is part of the recipe, not '
                               'decoration: the commands spell their paths with '
                               '`${...}` so this card is not welded to one machine, '
                               'and without it the very first command fails with '
                               '`unbound variable`.\n')
                if p.get('install_literal') and p['install_literal'] != p['install']:
                    out.append('The form above is portable. The form actually proven '
                               'on this machine used real absolute paths; ask the '
                               'curator for `install_literal` if you need to '
                               'reproduce the exact run.\n')
                if p.get('reference_env'):
                    r = p['reference_env']
                    out.append(f"A working build of this already existed on the "
                               f"curator's machine at `{(r.get('paths') or ['?'])[0]}`. "
                               'That is evidence the software runs there; it carries '
                               'no commit, so it cannot tell you WHAT was installed.\n')
            out.extend(_weights_block(p.get('weights'), cfg))
            if p.get('notes'):
                out.append(p['notes'] + '\n')
        out.append('')

    if card.get('unresolved'):
        out.append('## Unresolved\n')
        out.append(card['unresolved'] + '\n')

    if card.get('skill_addendum'):
        out.append('## Notes from the curator\n')
        out.append(str(card['skill_addendum']).strip() + '\n')

    rev = card.get('review') or {}
    if rev.get('verdict') and rev['verdict'] != 'undecided':
        out.append('## Curator verdict\n')
        word = {'use': 'USE THIS', 'avoid': 'DO NOT USE',
                'trial': 'TRIAL ONLY - not yet trusted'}.get(rev['verdict'],
                                                             rev['verdict'].upper())
        out.append(f"**{word}.** {rev.get('reason') or ''}".strip())
        out.append(f"\n- Reviewed {rev.get('at', 'at an unrecorded time')} by a human, "
                   'not by a tool. This is a judgement, not a verification.\n')

    out.append('## Provenance\n')
    out.append(f"- Card key: `{card.get('key')}`")
    out.append(f"- Seeded from: {card.get('source')}")
    docs = card.get('docs') or {}
    if docs.get('origin_of_docs'):
        out.append(f"- Docs read from: {docs['origin_of_docs']}"
                   + (f" ({docs.get('fetched')})" if docs.get('fetched') else ''))
    prov = card.get('provenance') or {}
    if prov.get('paper_count'):
        out.append(f"- Found via {prov['paper_count']} paper(s) in the knowledge graph; "
                   f"first evidence: {prov.get('evidence')}")
    out.append('')
    text = parameterize('\n'.join(out), cfg)
    # A root the CONFIG KNOWS is not a redaction. The parameterizer rewrites real
    # paths into ${PROJECT_ROOT} etc. for sharing, and until now every such name
    # fell through to "Values withheld" -- even when config carried the value and
    # could simply have stated it. That is how 33 cards came to name a path and
    # then decline to resolve it: an agent on the very machine the card describes
    # read `export CHAI_DOWNLOADS_DIR=${PROJECT_ROOT}/...`, expanded it to
    # nothing, and went hunting for weights already on disk.
    #
    # Only roots the config defines are emitted. Anything else still falls through
    # to the withheld note below, so a shared card still publishes no layout: what
    # a reader gets is governed by the config they render with.
    root_exports = []
    for _var, _key in (('software_root_var', 'software_root'),
                       ('project_root_var', 'project_root')):
        _name = (cfg or {}).get(_var) or ('REPOAGENT_SOFTWARE_ROOT'
                                          if _var == 'software_root_var'
                                          else 'PROJECT_ROOT')
        _val = ((cfg or {}).get(_key) or '').rstrip('/')
        if _val and ('${' + _name + '}') in text and f'export {_name}=' not in text:
            # The sentinel again: a literal written here would be rewritten back
            # into ${NAME} by nothing now, but the replacement pass below is the
            # one place that resolves these, so go through it.
            root_exports.append(f'export {_name}=@@ROOTVAL:{_name}@@')
    if root_exports:
        text += ('\n## Roots this card spells\n\nThe commands above write paths as '
                 '`${...}` so this card is not welded to one machine. These are the '
                 'values for the machine it was rendered for -- export them first or '
                 'the commands fail with `unbound variable`:\n\n```bash\n'
                 + '\n'.join(root_exports) + '\n```\n')
    # ${PROJECT_ROOT} and friends are REDACTIONS, not variables with values: the
    # parameterizer rewrites project paths so a shared skill does not publish
    # somebody's directory layout. There is nothing to export -- but a reader who
    # is not told that sees `export HF_HOME=${PROJECT_ROOT}/...` and gets an
    # unbound variable, so say plainly that the value was withheld on purpose and
    # what to put there.
    redacted = sorted({v for v in re.findall(r'\$\{([A-Z_]+)\}', text)
                       if f'export {v}=' not in text
                       and v not in ('HOME', 'USER', 'PATH', 'PWD', 'TMPDIR',
                                     'PYTHONPATH', 'LD_LIBRARY_PATH', 'SHELL',
                                     'HOSTNAME', 'CUDA_VISIBLE_DEVICES')})
    if redacted:
        names = ', '.join(f'`${{{v}}}`' for v in redacted)
        one = len(redacted) == 1
        text += ('\n## Values withheld from this card\n\n'
                 f'{names} {"is NOT a variable" if one else "are NOT variables"} you '
                 f'can export -- no value for {"it" if one else "them"} is recorded '
                 f'here. {"It stands" if one else "They stand"} where a real path or '
                 'account name was removed, so this card can be shared without '
                 'publishing somebody\'s directory layout or allocation. Substitute '
                 f'your own before running anything that uses {"it" if one else "them"}'
                 '; a command containing one fails with `unbound variable` if you '
                 'paste it as-is.\n')
    # Now put the real paths into the export lines, after parameterize can no
    # longer undo them.
    for var, key in (('software_root_var', 'software_root'),
                     ('project_root_var', 'project_root')):
        name = (cfg or {}).get(var) or ('REPOAGENT_SOFTWARE_ROOT'
                                        if var == 'software_root_var' else 'PROJECT_ROOT')
        val = ((cfg or {}).get(key) or '').rstrip('/')
        text = text.replace(f'@@ROOTVAL:{name}@@', val)
    return text




def _human_bytes(n: int) -> str:
    """A 26 MiB weight set printed as "0.0 GiB" reads as "no weights", which is
    the opposite of what the field is for."""
    for unit, size in (('TiB', 2**40), ('GiB', 2**30), ('MiB', 2**20), ('KiB', 2**10)):
        if n >= size:
            return f'{n / size:.1f} {unit}'
    return f'{n} B'

def _weights_block(w: dict | None, cfg=None) -> list[str]:
    """Render what the tool needs BESIDES its code.

    An install that imports is not an install that runs. This block exists so an
    agent reading the skill learns, before it queues anything, whether the
    checkpoints are already on disk, must be fetched, or were never assessed --
    and in the last case that silence is NOT a guarantee that none are needed.
    """
    if not w or not any(w.get(k) for k in ('required', 'source', 'download', 'observed', 'why')):
        return []
    out = ['**Model weights**\n']
    obs = w.get('observed') or {}
    req = w.get('required')

    if req is False:
        out.append('None needed. ' + (w.get('why') or '').strip() + '\n')
        return out
    if req is None:
        out.append('> NOT ASSESSED: nobody has checked whether this tool needs weights. '
                   'Treat that as unknown, not as "none required", and check before you '
                   'queue a run.\n')

    if obs:
        out.append(f"Already on disk{f" ({_human_bytes(obs['bytes'])})" if obs.get('bytes') else ''}"
                   f": `{obs['path']}`\n")
        out.append(f"> Measured with `{obs.get('tool_used') or 'du'}` on "
                   f"{obs.get('host')} at {obs.get('checked_on')}. Weights get deleted; "
                   f"if that path is gone, fetch them with the command below rather than "
                   f"assuming this line is still true.\n")
    if w.get('env'):
        out.append('Point the tool at them:\n')
        # "Point the tool at them" is the single most load-bearing line in a
        # weights section, and it was the one that expanded to nothing: this block
        # spells the staged path with ${PROJECT_ROOT} and never defined it, so an
        # agent read `export CHAI_DOWNLOADS_DIR=${PROJECT_ROOT}/...`, got an empty
        # prefix, and went hunting. Root exports go first here, as on the install
        # block.
        wenv_lines = [f'export {k}={v}' for k, v in w['env'].items()]
        out.append('```bash\n' + '\n'.join(
            _root_exports(wenv_lines, cfg) + wenv_lines) + '\n```\n')
    if w.get('download'):
        out.append(('Fetch them yourself' if not obs else 'If they are missing, fetch them')
                   + (f" (~{w['approx_size']})" if w.get('approx_size') else '') + ':\n')
        out.append('```bash\n' + w['download'].strip() + '\n```\n')
        if not w.get('download_literal'):
            out.append('> This download command comes from the project\'s own docs and has '
                       'NOT been run by the curator. Expect to adjust paths.\n')
    if w.get('source') and not w.get('download'):
        out.append(f"Source: {w['source']}\n")
    if w.get('gated'):
        out.append('> Gated: needs a token or a licence acceptance before it will download.\n')
    if w.get('why') and req is not False:
        out.append(f"Without them: {w['why']}\n")
    return out

def render(card: dict, cfg=None, corpus: list[dict] | None = None) -> str:
    return frontmatter(card, cfg, corpus) + '\n\n' + body(card, cfg, corpus)


def write(cfg, card: dict, out_dir: Path | None = None,
          corpus: list[dict] | None = None) -> dict:
    root = Path(out_dir or cfg.skills_out_dir)
    d = root / skill_name(card, corpus)
    d.mkdir(parents=True, exist_ok=True)
    text = render(card, cfg, corpus)
    problems = lint(text)
    (d / 'SKILL.md').write_text(text)
    return {'path': str(d / 'SKILL.md'), 'skill': skill_name(card, corpus),
            'lint_problems': problems, 'bytes': len(text)}
