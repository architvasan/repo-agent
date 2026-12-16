"""Run a card's Aurora install recipe on a worker, through run_code.

Three things the recipes get wrong if handed straight to a shell, all found by
reading them rather than by running them:

1. `source .../activate` is one list item and `pip install` the next. Run each as
   its own subprocess and the activate is a no-op, so pip installs into the
   system python. They have to run as ONE script in ONE shell.
2. The commands assume the frameworks module is loaded - `python -m venv
   --system-site-packages` only inherits torch+xpu if the base python IS the
   frameworks python. The card's `modules` list has those lines; it must be
   prepended, not left to whatever the worker's login shell happens to do.
3. A recipe can carry a PLACEHOLDER SECRET, e.g.
   `api.register_key('<CHROMA_API_KEY>')`. Running that registers the literal
   text as a key. Such a line is skipped and reported as a manual step; a real
   key belongs in the environment, never in a card.

Installing is NOT verifying. Nothing here writes `verified_on`.
"""

from __future__ import annotations

import json
import re

from . import cards, mcpclient, store, tokens
from .hpcverify import check_server, probe_path

# A line carrying one of these is not run: it needs a real secret.
PLACEHOLDER = re.compile(r'<[A-Z][A-Z0-9_]{3,}>|YOUR_[A-Z_]+|\bREPLACE_ME\b')

DEFAULT_MODULES = ['module use /soft/modulefiles', 'module load frameworks/2026.1.0']


# Where the resolved secrets live ON THE REMOTE MACHINE. 0600, outside the
# corpus and outside base_dir, so it is never swept into a card or a skill.
SECRETS_REMOTE = '$HOME/.repoagent/secrets.env'


def _cmd_shape(step: str) -> str:
    """A step reduced to what it DOES, with paths collapsed.

    install_literal holds real paths and install holds ${REPOAGENT_SOFTWARE_ROOT}
    ones, and build_script gets no config to expand either, so the two can never
    be compared literally. Flags and commands are what matter here: an absent
    --no-build-isolation is a real divergence, a different root is not. Every
    absolute or variable-rooted path therefore collapses to its last two
    component. Two components would be asymmetric -- a literal
    /flare/.../RepoAgent_Suggestions/software keeps a parent the variable form
    ${REPOAGENT_SOFTWARE_ROOT}/software does not have -- and one component still
    keeps software/chai-lab distinct from software/boltz, which is what matters.
    """
    out = []
    for tok in step.split():
        if tok.startswith('/') or tok.startswith('${') or '${' in tok:
            parts = [x for x in re.split(r'[/]', tok) if x and not x.startswith('${')]
            out.append(parts[-1] if parts else '<path>')
        else:
            out.append(tok)
    return ' '.join(out)


def _shadow_warning(entry: dict) -> dict | None:
    """`install_literal` silently wins over `install`; say so when they disagree.

    Both fields are deliberate -- the card-literal path versus the emitted
    parameterized one -- but build_script prefers install_literal, so editing
    only `install` (which is what the SKILL renders and what the GUI edits)
    changes the docs and NOT the script that runs. That failure mode is
    invisible and cost a real debugging cycle: the skill showed a corrected pip
    command while the node kept running the old one.
    """
    lit, par = entry.get('install_literal'), entry.get('install')
    if not lit or not par:
        return None
    a = [_cmd_shape(s) for s in lit]
    b = [_cmd_shape(s) for s in par]
    if a == b:
        return None
    return {'field_used': 'install_literal',
            'why': 'install_literal shadows install, so the script above is the '
                   'literal one. Edit BOTH or the change never reaches the node.',
            'only_in_install_literal': [s for s in a if s not in b],
            'only_in_install': [s for s in b if s not in a]}


# Trees the user already populated. RepoAgent reads them as evidence and must
# never write to or remove from them: an install that quietly replaced a working
# environment would destroy the very thing it was consulting.
REFERENCE_ROOTS = ('/flare/FRAME-IDP/avasan/Software',
                   '/flare/FRAME-IDP/avasan/software',
                   '/lus/flare/projects/FRAME-IDP/avasan/Software',
                   '/lus/flare/projects/FRAME-IDP/avasan/software')
DESTRUCTIVE = re.compile(r'\brm\s+-|\brmdir\b|pip\s+uninstall|conda\s+remove|'
                         r'git\s+clean|git\s+reset\s+--hard|--force-reinstall|\bmv\s+')
OWN_ROOT = 'RepoAgent_Suggestions'


def unsafe_steps(steps: list[str]) -> list[dict]:
    """Steps that could remove or overwrite something outside our own root.

    Checked at BUILD time, before anything reaches a machine, because the
    reference trees are the user's working software: consulting them is the
    point, and damaging them is not recoverable from a card.
    """
    bad = []
    for st in steps:
        if DESTRUCTIVE.search(st):
            bad.append({'step': st[:160], 'why': 'removes or force-replaces software'})
            continue
        for root in REFERENCE_ROOTS:
            # A path under a reference root that is NOT under our own subdir.
            for m in re.finditer(re.escape(root) + r'/\S*', st):
                if OWN_ROOT not in m.group(0):
                    bad.append({'step': st[:160],
                                'why': f'writes under the reference tree {root}'})
                    break
    return bad


def build_script(card: dict, machine: str = 'aurora',
                 secret_envs: list[str] | None = None,
                 software_root: str | None = None) -> dict:
    """The one bash script to run, plus what was held back and why.

    `secret_envs` are env var names that will EXIST on the worker (because
    `install_card` wrote them to SECRETS_REMOTE first). A placeholder naming one
    of them becomes a `${VAR}` reference, so the value is never written into the
    script - only dereferenced by the shell at run time.
    """
    entry = (card.get('platforms') or {}).get(machine) or {}
    steps = entry.get('install_literal') or entry.get('install') or []
    if isinstance(steps, str):
        steps = [steps]
    modules = entry.get('modules') or DEFAULT_MODULES

    have = set(secret_envs or [])
    run, held, wired = [], [], []
    for step in steps:
        hits = PLACEHOLDER.findall(step)
        if not hits:
            run.append(step)
            continue
        names = {h.strip('<>') for h in hits}
        if names and names <= have:
            # Dereference, do not substitute: `${VAR}` keeps the value out of the
            # script file, which lands on a shared filesystem.
            for n in names:
                step = step.replace(f'<{n}>', '${' + n + '}')
            run.append(step)
            wired.append({'command_env': sorted(names)})
        else:
            held.append({'command': step,
                         'why': 'needs a secret that is not available: '
                                + ', '.join(sorted(names - have)),
                         'fix': 'declare a pointer on the card (secrets: [{env, note}]) '
                                'naming an Obsidian note, then pass --with-secrets'})

    secret_lines = []
    if have:
        secret_lines = [
            '# Secrets come from a 0600 file on this machine, never from this',
            '# script and never from the card.',
            f'if [ -r "{SECRETS_REMOTE}" ]; then',
            f'  set -a; . "{SECRETS_REMOTE}"; set +a',
            'else',
            f'  echo "missing {SECRETS_REMOTE}" >&2; exit 4',
            'fi',
            '',
        ]
    # `install` is the PORTABLE form and spells paths as ${REPOAGENT_SOFTWARE_ROOT}.
    # Nothing defined it, so under `set -u` the first such step aborted with
    # "REPOAGENT_SOFTWARE_ROOT: unbound variable" -- the three hand-written cards
    # never hit it only because their install_literal carries real paths. A
    # generated recipe has no literal form, so the script must define the root
    # itself. Exported, because a step may start a subshell.
    root_lines = []
    if software_root:
        root_lines = [f'export REPOAGENT_SOFTWARE_ROOT="{software_root}"', '']

    sha = card.get('pinned_sha') or card.get('head_sha') or ''
    origin = card.get('origin') or ''
    rewritten, unpinned = [], []
    for st in run:
        new, why = _idempotent(st, sha=sha, origin=origin)
        rewritten.append(new)
        if why:
            unpinned.append(why)

    body = '\n'.join([
        '#!/bin/bash',
        '# Generated by RepoAgent. One shell, so `source activate` reaches pip.',
        'set -euo pipefail',
        '',
        *root_lines,
        *secret_lines,
        '# modules first: the venv inherits site-packages from whatever python',
        '# is active when it is created.',
        '#',
        "# `set -u` must be OFF across module commands. Lmod's bash init reads",
        '# ZSH_EVAL_CONTEXT without a default, so under nounset the very first',
        '# `module use` dies with:',
        '#   /usr/share/lmod/lmod/init/bash: line 217: ZSH_EVAL_CONTEXT: unbound variable',
        '# which killed the install before a single real step ran. Unset vars are',
        '# re-armed immediately afterwards so the recipe itself still runs strict.',
        'set +u',
        *modules,
        'set -u',
        '',
        # Stop pip replacing the platform's own torch stack. megablocks pulled
        # torch 2.7.0 + nvidia-nccl-cu12 + nvidia-cublas-cu12 into its venv on a
        # machine with no NVIDIA GPU and still reported success -- a false
        # "installed": the card would claim to work while the one component the
        # whole platform rests on had been swapped for a CUDA build. pip even
        # printed the contradiction ("torchcomms requires torch==2.13.0a0, but
        # you have torch 2.7.0") and exited 0 anyway.
        #
        # The pins are READ FROM THE MODULE at run time, never hardcoded, so this
        # stays true when the module is upgraded. Only the packages whose
        # replacement is both silent and fatal are pinned: torch, triton and IPEX
        # have no generic wheels, so a substitute is always the wrong build.
        # fsspec and numpy are deliberately NOT pinned -- those conflicts are
        # visible and recoverable, and pinning them would turn working installs
        # into failures.
        'export PIP_CONSTRAINT="$(mktemp "${TMPDIR:-/tmp}/repoagent-constraints-XXXXXX")"',
        "python - <<'RA_CONSTRAINT_EOF' > \"$PIP_CONSTRAINT\"",
        'import importlib.metadata as md',
        "for _n in ('torch', 'triton', 'intel-extension-for-pytorch'):",
        '    try:',
        "        print(f'{_n}=={md.version(_n)}')",
        '    except md.PackageNotFoundError:',
        '        pass',
        'RA_CONSTRAINT_EOF',
        'echo "--- pip constraints (from the module, not hardcoded) ---"',
        'cat "$PIP_CONSTRAINT"',
        '',
        'python -V',
        'echo "--- install starts ---"',
        *rewritten,
        'echo "--- install done ---"',
    ])
    out = {'script': body, 'steps_run': len(run), 'held_back': held,
           'modules': modules, 'secrets_wired': wired, 'pinned_sha': sha or None}
    unsafe = unsafe_steps(rewritten)
    if unsafe:
        out['unsafe'] = unsafe
    if unpinned:
        out['unpinned_clones'] = unpinned
    shadow = _shadow_warning(entry)
    if shadow:
        out['shadowed_fields'] = shadow
    return out


def _write_secrets_payload(env_body: str) -> str:
    """Write the env file with 0600 BEFORE its contents, so the secret is never
    briefly world-readable on a shared filesystem."""
    return (
        'import os, pathlib\n'
        f'p = pathlib.Path(os.path.expandvars({SECRETS_REMOTE!r})).expanduser()\n'
        'p.parent.mkdir(parents=True, exist_ok=True)\n'
        'fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)\n'
        'os.close(fd)\n'
        'os.chmod(str(p), 0o600)\n'
        f'p.write_text({env_body!r})\n'
        'print("secrets file written with mode %o" % (p.stat().st_mode & 0o777))\n'
    )


PINNED_RE = re.compile(r'^pinned\s+(?P<dest>\S+)\s+->\s+(?P<sha>[0-9a-f]{7,40})\s*$',
                       re.M)


def _observed_shas(stdout: str) -> dict[str, str]:
    """What sha the tree ACTUALLY ended up at, read back from the machine.

    The install script echoes `pinned <dest> -> $(git rev-parse HEAD)` after the
    checkout, so this is a measurement rather than a restatement of what the
    card claims. Keeping the two apart is the point: a card that says sha X and
    a tree that is at sha Y must not be able to look like agreement.
    """
    return {m.group('dest'): m.group('sha') for m in PINNED_RE.finditer(stdout or '')}


CLONE_RE = re.compile(r'^\s*git\s+clone\s+(?P<flags>(?:-{1,2}\S+(?:\s+\S+)?\s+)*)'
                      r'(?P<url>\S+)\s+(?P<dest>\S+)\s*$')


def _repo_of(url: str) -> str:
    """owner/name from a clone URL, however it is spelled."""
    u = re.sub(r'^(https://|git@|ssh://git@)', '', (url or '').strip())
    u = u.replace('github.com:', 'github.com/')
    u = re.sub(r'\.git$', '', u)
    parts = [x for x in u.split('/') if x]
    return '/'.join(parts[-2:]).lower() if len(parts) >= 2 else ''


def _idempotent(step: str, sha: str | None = None, origin: str | None = None) -> tuple[str, str | None]:
    """Make `git clone URL DEST` safe to re-run, and PIN it to the card's sha.

    A failed install leaves DEST on disk, and the next attempt dies with
    "fatal: destination path ... already exists and is not an empty directory"
    (exit 128) before reaching the step that actually failed. Since the whole
    point is to retry a recipe until it works -- and to re-verify it later -- an
    install script that can only ever run once on a clean filesystem is useless,
    and it forces a manual rm on a shared machine between attempts.

    Existing checkouts are fetched, not reset: discarding local state under
    someone's software directory is not this tool's call to make.

    The checkout is pinned because a bare `git clone URL DEST` builds whatever
    the default branch happens to be TODAY, while the card -- and the
    `verified_on` record written afterwards -- both name a sha. Without this the
    evidence says "verified at sha X" about a tree that was never at sha X,
    which is the exact claim this corpus exists to be able to make honestly.
    Only a clone of the card's OWN origin is pinned: a recipe that clones a
    third-party dependency must not be forced onto this card's sha.

    Returns the rewritten step and, when a clone could not be pinned, the
    reason -- the caller surfaces it rather than letting it pass silently.
    """
    m = CLONE_RE.match(step)
    if not m:
        return step, None
    url, dest, flags = m.group('url'), m.group('dest'), m.group('flags').strip()
    clone = f'git clone {flags + " " if flags else ""}{url} {dest}'
    body = (f'if [ -d {dest}/.git ]; then\n'
            f'  echo "already cloned: {dest} (fetching)"\n'
            f'  git -C {dest} fetch --all --quiet || true\n'
            f'else\n'
            f'  {clone}\n'
            f'fi')
    same_repo = bool(origin) and _repo_of(url) == _repo_of(origin)
    if not sha:
        return body, f'{url}: card has no sha, so the clone builds whatever HEAD is'
    if not same_repo:
        return body, (f'{url}: not this card\'s origin ({origin}), left at HEAD '
                      'rather than forced to this card\'s sha')
    # --detach, not a branch: the sha is the subject of the claim, and a branch
    # name would drift out from under it on the next fetch.
    pin = (f'git -C {dest} fetch --quiet origin {sha} 2>/dev/null '
           f'|| git -C {dest} fetch --all --quiet || true\n'
           f'git -C {dest} checkout --detach --quiet {sha}\n'
           f'echo "pinned {dest} -> $(git -C {dest} rev-parse HEAD)"')
    return body + '\n' + pin, None


def _payload(script_path: str, script: str, timeout: int) -> str:
    """Python for run_code: write the script, run it in ONE bash, report."""
    return (
        'import json, os, subprocess\n'
        f'p = {script_path!r}\n'
        'os.makedirs(os.path.dirname(p), exist_ok=True)\n'
        f'open(p, "w").write({script!r})\n'
        'os.chmod(p, 0o755)\n'
        'r = subprocess.run(["bash", "-l", p], capture_output=True, text=True,\n'
        f'                  timeout={timeout})\n'
        'print(json.dumps({"returncode": r.returncode,\n'
        '                  "stdout_tail": r.stdout[-4000:],\n'
        '                  "stderr_tail": r.stderr[-4000:]}))\n'
    )


def install_card(cfg, key: str, machine: str = 'aurora', queue: str | None = None,
                 timeout: int = 3600, dry_run: bool = False,
                 with_secrets: bool = False) -> dict:
    card = store.get(cfg, key)
    if not card:
        return {'error': f'no card {key!r}'}

    # Resolve declared pointers LOCALLY. Values stay in these two variables and
    # are redacted out of everything that is returned or stored.
    wants = tokens.requirements(card, machine)
    resolved, values, secret_report = [], [], []
    for ptr in wants:
        r = tokens.resolve(cfg, ptr) if with_secrets else {
            **{k: ptr.get(k) for k in ('env', 'note')}, 'found': None,
            'why': 'not resolved: pass --with-secrets to read the vault'}
        secret_report.append({k: v for k, v in r.items() if k != 'value'})
        if r.get('found'):
            resolved.append(r)
            values.append(r['value'])
    built = build_script(card, machine,
                         secret_envs=[r['env'] for r in resolved],
                         software_root=str(cfg.get('software_root') or '') or None)
    if not built['steps_run']:
        return {'error': f'no runnable install steps for {machine}',
                'held_back': built['held_back']}
    if built.get('unsafe'):
        # Refuse, do not warn. The reference trees hold the user's working
        # software; a recipe that writes there is a bug in the recipe, and the
        # cost of being wrong is unrecoverable.
        return {'refused': 'recipe would modify software outside RepoAgent\'s own root',
                'unsafe': built['unsafe'],
                'fix': 'keep every path under ${REPOAGENT_SOFTWARE_ROOT} '
                       '(.../Software/RepoAgent_Suggestions) and drop any uninstall/rm step'}

    # Reuse probe_path's naming: it uses the sanitized tool slug, and falls back
    # to a path RELATIVE to the worker's base_dir when hpc_base_dir is unset,
    # instead of rooting the script at '/'.
    script_path = probe_path(cfg, card).replace('.py', '_install.sh')

    if dry_run:
        return {'dry_run': True, 'key': key, 'machine': machine,
                'script_path': script_path,
                'script': tokens.redact(built['script'], values),
                'held_back': built['held_back'],
                'secrets': secret_report, 'secrets_wired': built['secrets_wired'],
                'timeout': timeout}

    try:
        ctx = check_server(cfg, machine, queue)
    except mcpclient.McpUnavailable as e:
        return {'skipped': 'no mcp server reachable', 'detail': str(e)}
    except mcpclient.McpError as e:
        return {'error': str(e)}
    if ctx['problems']:
        return {'refused': ctx['problems']}

    c = ctx['client']

    if resolved:
        # One transport, explicitly asked for: the values cross the MCP wire
        # once to land in a 0600 file, and every later install only sources it.
        env_body = '\n'.join(f'{r["env"]}={r["value"]}' for r in resolved) + '\n'
        try:
            c.call('run_code', {'payload': _write_secrets_payload(env_body),
                                'timeout': 120.0})
        except mcpclient.McpError as e:
            return {'error': tokens.redact(f'could not place secrets: {e}', values),
                    'secrets': secret_report}

    try:
        res = c.call('run_code', {'payload': _payload(script_path, built['script'],
                                                      timeout - 60),
                                  'timeout': float(timeout)}) or {}
    except mcpclient.McpError as e:
        return {'error': f'run_code failed: {e}', 'script_path': script_path}

    try:
        report = json.loads((res.get('stdout') or '').strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        report = {'raw_stdout_tail': (res.get('stdout') or '')[-2000:],
                  'raw_stderr_tail': (res.get('stderr') or '')[-2000:]}

    ok = report.get('returncode') == 0
    # A failing install echoes its command line; redact before this is returned
    # OR written to the card.
    report = json.loads(tokens.redact(json.dumps(report), values))
    out = {'key': key, 'machine': machine, 'installed': ok, 'report': report,
           'script_path': script_path, 'held_back': built['held_back'],
           'secrets': secret_report,
           'note': ('install only - this does NOT set verified_on. Run '
                    '`verify-platform` next to prove it imports on a node.')}

    claimed = built.get('pinned_sha') or ''
    observed = _observed_shas(report.get('stdout_tail') or '')
    # One tree per card in practice, but report them all rather than pick one.
    agree = bool(observed) and all(
        claimed.startswith(v) or v.startswith(claimed) for v in observed.values())
    pin = {'claimed_sha': claimed or None,
           'observed_sha': observed or None,
           'agrees': agree if observed else None,
           'unpinned_clones': built.get('unpinned_clones') or None}
    out['pin'] = pin

    # Record the ATTEMPT on the card, separately from verification.
    store.upsert(cfg, [{'kind': card['kind'], 'origin': card['origin'],
                        'key': card['key'],
                        'platforms': {machine: {'install_attempt': {
                            'at': cards.now(), 'ok': ok,
                            'returncode': report.get('returncode'),
                            'script_path': script_path,
                            'pin': pin,
                            'held_back': [h['command'] for h in built['held_back']],
                        }}}}])
    return out
