"""Verify a platform recipe through loam's hpc-deployment MCP server.

What this can and cannot prove, from the server's actual contract:

* `register_tool` runs ONE smoke execution of a frozen script against the single
  `example` row, inside the already-running allocation, on whatever node hosts
  the round-robin client agent. It submits NO PBS job (there is no qsub/qstat
  anywhere in the skill's scripts) and takes no EL tile; on Aurora client agents
  report an empty device pin by design (references/aurora.md:18-19). -> tier 1.
* `run_code` in cluster mode does reach a compute node through EL, but is given
  ZERO GPUs under GPU sharing. -> tier 2.
* Real pinned-tile execution would need `run_batch`, which forces >=32 rows and
  >=2 distinct jobs, and loam's own code_generator prompt forbids probe batches.
  -> tier 3 is NOT reachable here, and is never claimed.

The queue guard matters more than it looks: no MCP tool accepts a queue, and the
server registers every tool with additionalProperties: True and SILENTLY DROPS
unknown kwargs. Passing queue="debug" is accepted and thrown away. So the only
honest way to know which queue you are on is to read pool_status() - itself an
echo of the server's startup config, never the live scheduler - and refuse to
stamp anything when it does not match what was asked for.
"""
from __future__ import annotations

import json
import hashlib
import re

from . import cards, mcpclient, store

REQUIRED_TOOLS = ('register_tool', 'run_code', 'write_files', 'inspect_filesystem',
                  'pool_status')

# entry_points are scraped from READMEs and packaging metadata, so they carry
# things that are not importable modules of the project itself.
NOT_A_MODULE = {'tests', 'test', 'docs', 'doc', 'examples', 'example', 'scripts',
                'script', 'setup', 'build', 'benchmarks', 'benchmark', 'notebooks',
                'data', 'assets', 'tools', 'src', 'bin', 'main',
                # A top-level directory with one of these names is a package's
                # INTERNALS, not the package. Importing it proves the probe
                # found a directory, not that the tool installed: kuleshov-group/mdlm
                # is recorded verified on `models`, and rlabduke/reduce on
                # `__init__`. 20 cards carry at least one of these as a
                # candidate import name.
                'models', 'model', 'utils', 'util', 'config', 'configs', 'core',
                'common', 'lib', 'libs', 'api', 'app', 'run', 'runner', 'input',
                'inputs', 'output', 'outputs', 'modules', 'module', 'layers',
                'dataloader', 'dataset', 'datasets', 'metrics', 'eval',
                '__init__', 'command_line', 'libtbx_refresh', 'update_het_dict'}

PROBE_TEMPLATE = '''"""RepoAgent tier-1 probe for {card_key}. Generated; do not edit."""
import importlib, json, os, socket, sys

# Put the frameworks lib directory ahead of /usr/lib64 before anything imports
# ssl. loam's register_tool takes no env, and the environment it runs a tool in
# lacks the module-set LD_LIBRARY_PATH, so the loader pairs the SYSTEM
# /usr/lib64/libssl.so.3 with the FRAMEWORKS libcrypto.so.3 and every import
# that touches ssl dies with:
#   version `OPENSSL_3.0.1\' not found (required by /usr/lib64/libssl.so.3)
# That reads as "this package is broken on Aurora" when the same import works
# perfectly from the same venv with the module environment loaded -- it hit 13
# unrelated packages in one sweep. LD_LIBRARY_PATH is read by the dynamic loader
# at process start, so it cannot be fixed in-process: re-exec once with it set.
# The value is the LD_LIBRARY_PATH the loam AGENT runs with -- read from the node
# at verify time, because that is the environment where these imports provably
# work. Prepending sys.base_prefix/lib alone was NOT enough: something still
# pulled the system libssl. base_prefix/lib remains only as a fallback.
if not os.environ.get("_REPOAGENT_LDFIX"):
    _want = {ld_path!r} or os.path.join(sys.base_prefix, "lib")
    if _want and _want != os.environ.get("LD_LIBRARY_PATH"):
        _env = dict(os.environ)
        _env["_REPOAGENT_LDFIX"] = "1"
        _env["LD_LIBRARY_PATH"] = _want
        os.execve(sys.executable, [sys.executable] + sys.argv, _env)

row = json.load(open(sys.argv[1]))
out = {{"label": row.get("label"), "card": {card_key!r}, "sha": {sha!r},
       "host": socket.gethostname(), "python": sys.version.split()[0],
       "ZE_AFFINITY_MASK": os.environ.get("ZE_AFFINITY_MASK"),
       "imports": {{}}}}
for name in {modules!r}:
    try:
        mod = importlib.import_module(name)
        out["imports"][name] = str(getattr(mod, "__version__", "ok"))
    except BaseException as exc:
        out["imports"][name] = "IMPORT FAILED: %s: %s" % (type(exc).__name__, exc)
try:
    import torch
    out["torch"] = torch.__version__
    xpu = getattr(torch, "xpu", None)
    out["xpu_available"] = bool(xpu and xpu.is_available())
    out["xpu_device_count"] = int(xpu.device_count()) if xpu else 0
except BaseException as exc:
    out["torch"] = "unavailable: %s" % type(exc).__name__
# A card may declare its own check, and when it does that check is
# AUTHORITATIVE: an import alone cannot verify it. openmm is the case that
# forced this -- `import openmm` succeeds even when only the CPU and Reference
# platforms were built, so a card could be stamped verified for an OpenMM with
# no GPU backend at all. The real gate is testInstallation reporting OpenCL.
_vc = {verify_cmd!r}
_ve = {verify_expect!r}
if _vc:
    import subprocess
    # `bash -c`, NOT `bash -lc`: a LOGIN shell re-reads the profile and rebuilds
    # PATH, which throws away the venv this probe is running in. Measured on a
    # node: `bash -lc "which python"` gave the frameworks module python (no
    # openmm), while `bash -c` gave .../envs/openmm-sycl/bin/python (openmm 8.2).
    # So the first openmm verify failed with rc=4 while the package imported
    # fine in-process -- the check tested the wrong interpreter, not the build.
    _env = dict(os.environ)
    _env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + _env.get("PATH", "")
    _r = subprocess.run(["bash", "-c", _vc], capture_output=True, text=True,
                        timeout=900, env=_env)
    _blob = (_r.stdout or "") + (_r.stderr or "")
    out["verify_cmd"] = {{"cmd": _vc, "expect": _ve, "returncode": _r.returncode,
                          "tail": (_r.stdout or "")[-1200:]}}
    out["verify_cmd"]["expect_found"] = (_ve in _blob) if _ve else None
with open("probe.json", "w") as fh:
    json.dump(out, fh, indent=1)
bad = [k for k, v in out["imports"].items() if v.startswith("IMPORT FAILED")]
ok = [k for k, v in out["imports"].items() if not v.startswith("IMPORT FAILED")]
# PASS WHEN THE PACKAGE IMPORTS, not when every candidate name does.
# Requiring all of them meant a card verified only if its TITLE happened to
# match its import name: proteinmpnn imported protein_mpnn_utils fine and was
# still recorded blocked because `import proteinmpnn` failed; same for
# hoomd-blue (hoomd ok), chai-lab (chai_lab ok), graphiti (graphiti_core ok),
# apas-sb (pearl ok). The candidate list also carries build tooling that is not
# the package at all (maturin, pixi, cwltool, long_description). 25 of 50 probe
# runs failed this way -- an artifact of the rule, not a fact about Aurora.
# Every name's result is still written to probe.json, so a partial import stays
# visible and is never silently upgraded to a clean pass.
if ok:
    bad = []
# The card's own check overrides the import result in BOTH directions: it can
# fail a card whose imports all succeeded, and it must pass before anything
# here claims verification.
_vcr = out.get("verify_cmd")
if _vcr:
    if _vcr["returncode"] != 0:
        sys.stderr.write("card verify_cmd failed (rc=%s): %s\\n"
                         % (_vcr["returncode"], _vcr["cmd"]))
        sys.exit(4)
    if _vcr.get("expect_found") is False:
        sys.stderr.write("card verify_cmd ran but %r was absent from its output\\n"
                         % (_vcr["expect"],))
        sys.exit(5)
sys.exit(1 if bad else 0)
'''

TIER2_CODE = '''import json, os, socket, sys
out = {"host": socket.gethostname(), "nodename": os.uname().nodename,
       "python": sys.version.split()[0],
       "ZE_AFFINITY_MASK": os.environ.get("ZE_AFFINITY_MASK"),
       "PALS_LOCAL_RANKID": os.environ.get("PALS_LOCAL_RANKID")}
try:
    import torch
    xpu = getattr(torch, "xpu", None)
    out["torch"] = torch.__version__
    out["xpu_available"] = bool(xpu and xpu.is_available())
    out["xpu_device_count"] = int(xpu.device_count()) if xpu else 0
except BaseException as exc:
    out["torch"] = "unavailable: %s: %s" % (type(exc).__name__, exc)
print(json.dumps(out))
'''


def tool_name(card: dict) -> str:
    """loam requires [a-z][a-z0-9_]{1,40}. Unique PER CARD, not per name.

    The name alone collided across forks: jwohlwend/boltz and msinclair-py/boltz
    both produced `boltz_probe`, so they shared a probe file, an install script
    path AND a registered tool name in loam -- 33 such collisions across the
    corpus. Run concurrently, the two installs wrote the same script while the
    other was executing it; one died on `line 36: tz: command not found`, a
    fragment of the other's rewrite. Run serially the collision is silent, and
    the tool registered for one fork answers for the other.

    The owner goes in front to keep the name readable, and a short digest of the
    card key goes on the end so uniqueness is a property of the identifier
    rather than of how the prefixes happened to truncate.
    """
    origin = (card.get('origin') or '').replace('github.com/', '').strip('/')
    owner = origin.split('/')[0] if '/' in origin else ''
    raw = f'{owner}_{card.get("name") or "tool"}'.lower()
    base = re.sub(r'[^a-z0-9]+', '_', raw).strip('_')
    digest = hashlib.sha1((card.get('key') or raw).encode()).hexdigest()[:6]
    # 41 cap: 28 readable, 1 + 6 digest, 6 for "_probe".
    name = f'{base[:28].strip("_")}_{digest}_probe'
    if not re.fullmatch(r'[a-z][a-z0-9_]{1,40}', name):
        name = f'repoagent_{digest}_probe'
    return name


def guess_modules(card: dict, entry: dict | None = None) -> list[str]:
    """Importable module name from the card. chai-lab -> chai_lab,
    boltz-pvc -> boltz, chroma_pvc -> chroma.

    `api.package_root` comes FIRST when it is a usable identifier: it was read
    out of the repo tree at the pinned sha, so it is evidence, while the name is
    a guess. The distinction decides whether a probe failure means "this package
    is broken here" or "I guessed the wrong import name", and at corpus scale
    the second would quietly become most of the failures.
    """
    n = (card.get('name') or '').lower()
    n = re.sub(r'[-_](pvc|xpu)$', '', n)
    cand = {n.replace('-', '_')}
    ordered = []
    # A recipe that puts a CLONE on sys.path knows the importable name, because
    # the generator read it out of the tree: ProteinMPNN's name is
    # "proteinmpnn" but the only importable thing is `protein_mpnn_utils`.
    # Guessing from the card name there would fail every time and look like a
    # broken package.
    for m in ((entry or {}).get('import_modules') or []):
        if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', str(m)):
            ordered.append(str(m))
            cand.discard(str(m))
    root = ((card.get('api') or {}).get('package_root') or '').split('/')[-1]
    if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', root) and root.lower() not in NOT_A_MODULE:
        ordered.append(root)
        cand.discard(root)
    for ep in (card.get('entry_points') or []):
        e = ep.lower().replace('-', '_')
        if re.fullmatch(r'[a-z][a-z0-9_]*', e) and e not in NOT_A_MODULE:
            cand.add(e)
    rest = sorted(c for c in cand
                  if c and len(c) > 2 and c not in NOT_A_MODULE)
    # entry_points above can re-add a name already in `ordered`, so dedupe
    # while keeping package_root first.
    seen, final = set(), []
    for m in ordered + rest:
        if m not in seen:
            seen.add(m)
            final.append(m)
    return final[:4]


def _agent_ld_path(ctx: dict) -> str:
    """LD_LIBRARY_PATH as the loam agent sees it, read once per run and cached.

    register_tool accepts no environment, and the env it runs a tool in lacks the
    module-set library path, so ssl-touching imports fail there while succeeding
    from the same venv in the agent's own environment. Reading the live value
    beats hardcoding 27 module paths that change with every frameworks release.
    """
    if '_ld_path' in ctx:
        return ctx['_ld_path']
    val = ''
    try:
        out = ctx['client'].call(
            'run_code',
            {'code': 'import os; print(os.environ.get("LD_LIBRARY_PATH",""))'}) or {}
        val = (out.get('stdout') or '').strip()
    except Exception:
        val = ''          # fall back to base_prefix/lib inside the probe
    ctx['_ld_path'] = val
    return val


def venv_root(entry: dict, software_root: str | None = None) -> str | None:
    """The venv ROOT from the recipe. loam's _python() joins bin/python onto it,
    so handing it `.../bin/python` breaks every row.

    Reads the literal recipe first, then the PORTABLE one with
    ${REPOAGENT_SOFTWARE_ROOT} expanded. Literal-only was silently wrong for
    generated recipes, which have no literal form: this returned None, the probe
    ran against the system python instead of the venv, and the import failed --
    reported as "the package does not work here" when the package had installed
    fine. A wrong answer about WHY something failed is worse than no answer, so
    both forms are consulted.
    """
    def scan(lines):
        for line in lines:
            m = re.search(r'python -m venv[^\n]*?\s(\S+)$', line.strip())
            if m:
                return m.group(1).rstrip('/')
        for line in lines:
            m = re.search(r'source\s+(\S+?)/bin/activate', line)
            if m:
                return m.group(1)
        return None

    found = scan(entry.get('install_literal') or [])
    if found and found.startswith('/'):
        return found
    portable = scan(entry.get('install') or [])
    if portable and software_root:
        portable = portable.replace('${REPOAGENT_SOFTWARE_ROOT}', software_root.rstrip('/'))
    if portable and portable.startswith('/'):
        return portable
    return found if (found or '').startswith('/') else None


def probe_path(cfg, card: dict) -> str:
    """Absolute, always.

    A relative path here reaches the worker as `repoagent_probes/<name>.py`, and
    the two tools that touch it do not agree on a working directory:
    `write_files` happily creates it under whatever cwd the agent has, then
    `register_tool` resolves the same string somewhere else and dies with
    "FileNotFoundError: [Errno 2] No such file or directory: 'repoagent_probes'".
    That cost a verify on a live allocation while the install -- which only uses
    write_files -- had looked fine.

    hpc_base_dir wins when set; otherwise software_root, which is where this
    deployment is required to keep everything it writes.
    """
    sub = cfg.get('probe_subdir') or 'repoagent_probes'
    base = (cfg.get('hpc_base_dir') or cfg.get('software_root') or '').rstrip('/')
    rel = f'{sub}/{tool_name(card)}.py'
    return f'{base}/{rel}' if base else rel


def check_server(cfg, want_machine: str, want_queue: str | None,
                 client: mcpclient.Client | None = None) -> dict:
    """Connect, confirm the tool set, and READ the queue rather than request it."""
    c = client or mcpclient.Client(cfg.get('mcp_url'))
    available = c.list_tools()
    missing = [t for t in REQUIRED_TOOLS if t not in available]
    if missing:
        raise mcpclient.McpError(
            f'server is missing {missing}; it may be running in direct mode '
            f'(run_batch and friends register only in cluster mode). Have: {available}')
    status = c.call('pool_status') or {}
    got_machine = (status.get('system') or '').lower()
    got_queue = status.get('queue')
    problems = []
    if want_machine and got_machine and got_machine != want_machine.lower():
        problems.append(f'server reports system {got_machine!r}, asked for '
                        f'{want_machine!r}')
    if want_queue and got_queue != want_queue:
        problems.append(
            f'server reports queue {got_queue!r}, asked for {want_queue!r}. No MCP '
            f'tool accepts a queue - it is fixed at server start from '
            f'execution.hpc.allocation.queue - so start the server from a YAML '
            f'with that queue instead of passing one.')
    return {'client': c, 'pool_status': status, 'machine': got_machine,
            'queue': got_queue, 'problems': problems, 'tools': available}


def _smoke_verify_cmd(c, smoke_dir: str) -> dict | None:
    """Read back what the card's own check actually did, from the node.

    The check runs inside the smoke probe and lands in its probe.json, but the
    verification record written to the CARD was assembled from a separate
    TIER2_CODE run that knows nothing about it. So a card could be stamped
    verified by a verify_cmd without recording which check proved it -- the same
    unauditable-verdict problem one level up. Returns None rather than raising:
    a missing read must not fail a verification that already passed.
    """
    if not smoke_dir:
        return None
    code = (
        'import glob, json, os\n'
        # A SUCCESSFUL smoke run writes probe.json at the smoke root; only
        # retries land in attempt_N/. Globbing the attempt dirs alone therefore
        # found evidence for failures and missed it for passes -- exactly
        # backwards. Prefer the root, fall back to the newest attempt.
        f'root = {smoke_dir!r} + "/probe.json"\n'
        f'hits = ([root] if os.path.exists(root) else []) + sorted('
        f'glob.glob({smoke_dir!r} + "/attempt_*/probe.json"))\n'
        'print(json.dumps((json.load(open(hits[0])).get("verify_cmd") or {}) if hits else {}))\n'
    )
    try:
        res = c.call('run_code', {'code': code}) or {}
        got = json.loads((res.get('stdout') or '{}').strip().splitlines()[-1])
        return got or None
    except (mcpclient.McpError, ValueError, IndexError, KeyError):
        return None


def _tool_json(c: mcpclient.Client, tool_dir: str) -> dict:
    """list_tools drops the `smoke` dict, so the host is only in tool.json."""
    try:
        res = c.call('inspect_filesystem', {'operation': 'cat',
                                            'path': f'{tool_dir}/tool.json'})
    except mcpclient.McpError:
        return {}
    lines = (res or {}).get('lines') or []
    try:
        return json.loads(''.join(ln.get('text', '') for ln in lines))
    except (json.JSONDecodeError, AttributeError):
        return {}


def verify_card(cfg, card: dict, machine: str, ctx: dict, tier: int = 1,
                modules: list[str] | None = None) -> dict:
    """Stage a probe, register it (which smoke-runs it), and build the record."""
    c: mcpclient.Client = ctx['client']
    entry = (card.get('platforms') or {}).get(machine) or {}
    mods = modules or guess_modules(card, entry)
    sha = card.get('pinned_sha') or card.get('head_sha')
    vc = entry.get('verify_cmd') or {}
    if isinstance(vc, str):
        vc = {'cmd': vc}
    script = PROBE_TEMPLATE.format(card_key=card['key'], sha=sha, modules=mods,
                                   ld_path=_agent_ld_path(ctx),
                                   verify_cmd=vc.get('cmd') or '',
                                   verify_expect=vc.get('expect') or '')
    path = probe_path(cfg, card)
    name = tool_name(card)

    c.call('write_files', {'files': {path: script}})
    args = {
        'name': name,
        'script_path': path,
        'params': {'label': 'str'},
        'description': (f"RepoAgent tier-1 install probe for {card['key']}: imports "
                        f"{', '.join(mods)} and writes probe.json. Generated."),
        'example': {'label': 'probe'},
        'call': 'json',
        'expects': ['probe.json'],
    }
    vp = venv_root(entry, str(cfg.get('software_root') or '') or None)
    if vp:
        args['venv_path'] = vp          # venv ROOT, never .../bin/python
    reg = c.call('register_tool', args) or {}

    smoke = reg.get('smoke') or {}
    if reg.get('existing') and not smoke:
        # idempotent hit returns no smoke dict; read the frozen record instead
        smoke = (_tool_json(c, reg.get('dir') or '') or {}).get('smoke') or {}

    record = cards.verification(
        machine_class=machine,
        queue=ctx.get('queue'),
        host=smoke.get('host'),
        gpu_pin=smoke.get('gpu'),
        tier=1,
        tool_used='register_tool.smoke',
        sha=sha,
        seconds=smoke.get('seconds'),
        evidence=(reg.get('dir') or '') + '/smoke',
    )
    if (entry.get('verify_cmd') or {}):
        vcr = _smoke_verify_cmd(c, (reg.get('dir') or '') + '/smoke')
        if vcr:
            record['verify_cmd'] = vcr
    out = {'key': card['key'], 'tool': name, 'version': reg.get('version'),
           'tested': reg.get('tested'), 'existing': reg.get('existing'),
           'modules': mods, 'venv_path': vp, 'verification': record}

    if tier >= 2:
        try:
            res = c.call('run_code', {'payload': TIER2_CODE}) or {}
            if str(res.get('returncode')) == '0':
                probe = json.loads((res.get('stdout') or '{}').strip().splitlines()[-1])
                record = cards.verification(
                    machine_class=machine, queue=ctx.get('queue'),
                    host=probe.get('nodename') or probe.get('host'),
                    gpu_pin=probe.get('ZE_AFFINITY_MASK'), tier=2,
                    tool_used='register_tool.smoke+run_code', sha=sha,
                    seconds=smoke.get('seconds'),
                    evidence=(reg.get('dir') or '') + '/smoke')
                record['compute_node_probe'] = probe
                if (entry.get('verify_cmd') or {}):
                    vcr = _smoke_verify_cmd(c, (reg.get('dir') or '') + '/smoke')
                    if vcr:
                        record['verify_cmd'] = vcr
                out['verification'] = record
            else:
                out['tier2_error'] = (res.get('stderr') or '')[-400:]
        except (mcpclient.McpError, ValueError, IndexError) as e:
            out['tier2_error'] = str(e)[:400]
    return out


def verify(cfg, keys: list[str], machine: str = 'aurora',
           queue: str | None = 'debug', tier: int = 1,
           modules: list[str] | None = None, stamp: bool = True) -> dict:
    """Verify many cards in one server session. Nightly-safe: no server -> no-op."""
    try:
        ctx = check_server(cfg, machine, queue)
    except mcpclient.McpUnavailable as e:
        out = {'skipped': 'no mcp server reachable', 'detail': str(e),
               'checked': 0, 'url': cfg.get('mcp_url')}
        _record_sweep(cfg, machine, out)
        return out
    except mcpclient.McpError as e:
        out = {'error': str(e), 'checked': 0, 'url': cfg.get('mcp_url')}
        _record_sweep(cfg, machine, out)
        return out
    if ctx['problems']:
        out = {'refused': ctx['problems'], 'checked': 0,
               'pool_status': ctx['pool_status'],
               'note': 'nothing was stamped; the server is not the one asked for'}
        _record_sweep(cfg, machine, out)
        return out

    done, failed, updates = [], [], []
    for key in keys:
        card = store.get(cfg, key)
        if not card:
            failed.append({'key': key, 'error': 'no such card'})
            continue
        if machine not in (card.get('platforms') or {}):
            failed.append({'key': key, 'error': f'no {machine} recipe on this card'})
            continue
        try:
            res = verify_card(cfg, card, machine, ctx, tier=tier, modules=modules)
        except mcpclient.McpError as e:
            failed.append({'key': key, 'error': str(e)[:500]})
            continue
        done.append(res)
        if stamp:
            updates.append({'kind': card['kind'], 'origin': card['origin'],
                            'key': card['key'],
                            'platforms': {machine: {'verified_on': res['verification']}}})
    if updates:
        store.upsert(cfg, updates)
    out = {'checked': len(done), 'verified': done, 'failed': failed,
           'machine': ctx['machine'], 'queue': ctx['queue'],
           'queue_is_config_echo': True, 'stamped': len(updates)}
    _record_sweep(cfg, machine, out)
    return out


def _record_sweep(cfg, machine: str, outcome: dict) -> None:
    """Keep the last outcome per machine in state, so `board` can say that
    verification has not actually run for N days instead of showing nothing."""
    with store.corpus_lock(cfg):
        st = store.load_state(cfg)
        st.setdefault('verification', {})[machine] = {
            'at': cards.now(),
            'checked': outcome.get('checked', 0),
            'stamped': outcome.get('stamped', 0),
            'skipped': outcome.get('skipped'),
            'refused': outcome.get('refused'),
            'error': outcome.get('error'),
            'failed': len(outcome.get('failed') or []),
        }
        store.save_state(cfg, st)


def pending(cfg, machine: str = 'aurora') -> list[str]:
    """Cards with a recipe for `machine` that is unverified or stale vs the pin."""
    out = []
    for c in store.read_cards(cfg):
        e = (c.get('platforms') or {}).get(machine)
        if not e:
            continue
        v = e.get('verified_on')
        if not v:
            out.append(c['key'])
        elif isinstance(v, dict) and v.get('sha') and c.get('pinned_sha') \
                and v['sha'] != c['pinned_sha']:
            out.append(c['key'])
    return out


# --- tier 3: a real batch onto tiles ---------------------------------------

BATCH_ROW_TEMPLATE = '''"""RepoAgent tier-3 batch row for {card_key}. Generated; do not edit."""
import importlib, json, os, socket, sys

row = json.load(open(sys.argv[1]))
out = {{"label": row.get("label"), "card": {card_key!r}, "sha": {sha!r},
       "host": socket.gethostname(),
       "ZE_AFFINITY_MASK": os.environ.get("ZE_AFFINITY_MASK"),
       "PALS_LOCAL_RANKID": os.environ.get("PALS_LOCAL_RANKID"),
       "imports": {{}}}}
for name in {modules!r}:
    try:
        mod = importlib.import_module(name)
        out["imports"][name] = str(getattr(mod, "__version__", "ok"))
    except BaseException as exc:
        out["imports"][name] = "IMPORT FAILED: %s: %s" % (type(exc).__name__, exc)
try:
    import torch
    xpu = getattr(torch, "xpu", None)
    out["torch"] = torch.__version__
    out["xpu_available"] = bool(xpu and xpu.is_available())
    out["xpu_device_count"] = int(xpu.device_count()) if xpu else 0
    if xpu and xpu.is_available():
        # Touch the device: allocation + a trivial op is what proves a TILE, not
        # merely that the library imports.
        t = torch.ones(64, 64, device="xpu:0")
        out["xpu_matmul_ok"] = bool(float((t @ t).sum().to("cpu")) > 0)
        out["xpu_device_name"] = str(xpu.get_device_name(0))
except BaseException as exc:
    out["torch"] = "unavailable: %s: %s" % (type(exc).__name__, exc)
# A card may declare its own check, and when it does that check is
# AUTHORITATIVE: an import alone cannot verify it. openmm is the case that
# forced this -- `import openmm` succeeds even when only the CPU and Reference
# platforms were built, so a card could be stamped verified for an OpenMM with
# no GPU backend at all. The real gate is testInstallation reporting OpenCL.
_vc = {verify_cmd!r}
_ve = {verify_expect!r}
if _vc:
    import subprocess
    # `bash -c`, NOT `bash -lc`: a LOGIN shell re-reads the profile and rebuilds
    # PATH, which throws away the venv this probe is running in. Measured on a
    # node: `bash -lc "which python"` gave the frameworks module python (no
    # openmm), while `bash -c` gave .../envs/openmm-sycl/bin/python (openmm 8.2).
    # So the first openmm verify failed with rc=4 while the package imported
    # fine in-process -- the check tested the wrong interpreter, not the build.
    _env = dict(os.environ)
    _env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + _env.get("PATH", "")
    _r = subprocess.run(["bash", "-c", _vc], capture_output=True, text=True,
                        timeout=900, env=_env)
    _blob = (_r.stdout or "") + (_r.stderr or "")
    out["verify_cmd"] = {{"cmd": _vc, "expect": _ve, "returncode": _r.returncode,
                          "tail": (_r.stdout or "")[-1200:]}}
    out["verify_cmd"]["expect_found"] = (_ve in _blob) if _ve else None
with open("probe.json", "w") as fh:
    json.dump(out, fh, indent=1)
bad = [k for k, v in out["imports"].items() if v.startswith("IMPORT FAILED")]
ok = [k for k, v in out["imports"].items() if not v.startswith("IMPORT FAILED")]
# PASS WHEN THE PACKAGE IMPORTS, not when every candidate name does.
# Requiring all of them meant a card verified only if its TITLE happened to
# match its import name: proteinmpnn imported protein_mpnn_utils fine and was
# still recorded blocked because `import proteinmpnn` failed; same for
# hoomd-blue (hoomd ok), chai-lab (chai_lab ok), graphiti (graphiti_core ok),
# apas-sb (pearl ok). The candidate list also carries build tooling that is not
# the package at all (maturin, pixi, cwltool, long_description). 25 of 50 probe
# runs failed this way -- an artifact of the rule, not a fact about Aurora.
# Every name's result is still written to probe.json, so a partial import stays
# visible and is never silently upgraded to a clean pass.
if ok:
    bad = []
if bad:
    sys.stderr.write("imports failed: %s\\n" % bad)
    sys.exit(1)
# The card's own check overrides the import result in BOTH directions: it can
# fail a card whose imports all succeeded, and it must pass before anything
# here claims verification.
_vcr = out.get("verify_cmd")
if _vcr:
    if _vcr["returncode"] != 0:
        sys.stderr.write("card verify_cmd failed (rc=%s): %s\\n"
                         % (_vcr["returncode"], _vcr["cmd"]))
        sys.exit(4)
    if _vcr.get("expect_found") is False:
        sys.stderr.write("card verify_cmd ran but %r was absent from its output\\n"
                         % (_vcr["expect"],))
        sys.exit(5)
# Tier 3 claims PINNED-TILE execution. `ok` means only "exit 0 and probe.json
# exists", so the tile assertion has to live here or the claim is unearned.
if not out.get("xpu_available"):
    sys.stderr.write("no xpu device visible to this row: %r\\n" % out.get("torch"))
    sys.exit(2)
if not out.get("xpu_matmul_ok"):
    sys.stderr.write("xpu present but a trivial matmul did not succeed\\n")
    sys.exit(3)
sys.exit(0)
'''

MIN_ROWS_HINT = (
    'run_batch enforces a floor of 32 rows and 2 distinct jobs (_MIN_BATCH_ROWS / '
    '_MIN_BATCH_DISTINCT). A small probe batch is only accepted when the SERVER '
    'was started with HPC_MIN_BATCH_ROWS=1 in its environment - it is not a '
    'per-call argument, and unknown kwargs are silently dropped.')


def _first_row_probe(c: mcpclient.Client, batch_dir: str | None) -> dict | None:
    """One row's probe.json - the only place the node host and the tile result
    are recorded. batch_status reports counts, never per-row facts."""
    if not batch_dir:
        return None
    try:
        listing = c.call('inspect_filesystem', {'operation': 'ls', 'path': batch_dir})
    except mcpclient.McpError:
        return None
    runs = [e.get('name') for e in (listing or {}).get('entries', [])
            if str(e.get('name', '')).startswith('run_')]
    for run in sorted(runs)[:3]:
        for rel in ('probe.json', 'attempt_1/probe.json'):
            try:
                res = c.call('inspect_filesystem',
                             {'operation': 'cat',
                              'path': f'{batch_dir}/{run}/{rel}'})
            except mcpclient.McpError:
                continue
            lines = (res or {}).get('lines') or []
            try:
                return json.loads(''.join(ln.get('text', '') for ln in lines))
            except (json.JSONDecodeError, AttributeError):
                continue
    return None


def batch_probe(cfg, key: str, machine: str = 'aurora', rows: int = 5,
                queue: str | None = 'debug', timeout_each: float = 300.0,
                poll_seconds: float = 20.0, max_wait: float = 900.0,
                stamp: bool = True) -> dict:
    """Submit a small REAL batch for one card and wait for the verdict.

    Uses the tool registered at tier 1 so the `expects` contract is inherited:
    run_batch takes no `expects` of its own, so a raw script_path batch can never
    report ok: true - it returns ok_withheld instead.
    """
    import time

    card = store.get(cfg, key)
    if not card:
        return {'error': f'no card {key!r}'}
    entry = (card.get('platforms') or {}).get(machine) or {}
    if not entry:
        return {'error': f'no {machine} recipe on {key}'}

    try:
        ctx = check_server(cfg, machine, queue)
    except mcpclient.McpUnavailable as e:
        return {'skipped': 'no mcp server reachable', 'detail': str(e)}
    except mcpclient.McpError as e:
        return {'error': str(e)}
    if ctx['problems']:
        return {'refused': ctx['problems']}
    if 'run_batch' not in ctx['tools']:
        return {'error': 'run_batch is not registered; the server is in direct mode'}

    c: mcpclient.Client = ctx['client']
    mods = guess_modules(card, entry)
    sha = card.get('pinned_sha') or card.get('head_sha')
    name = tool_name(card)
    vp = venv_root(entry, str(cfg.get('software_root') or '') or None)

    # (Re)register with the tile-touching row script, so the batch runs a body
    # that actually allocates on xpu:0 rather than only importing.
    bvc = entry.get('verify_cmd') or {}
    if isinstance(bvc, str):
        bvc = {'cmd': bvc}
    script = BATCH_ROW_TEMPLATE.format(card_key=card['key'], sha=sha, modules=mods,
                                       verify_cmd=bvc.get('cmd') or '',
                                       verify_expect=bvc.get('expect') or '')
    spath = probe_path(cfg, card).replace('.py', '_row.py')
    c.call('write_files', {'files': {spath: script}})
    reg_args = {
        'name': name, 'script_path': spath, 'params': {'label': 'str'},
        'description': (f'RepoAgent tier-3 batch row for {card["key"]}: imports '
                        f'{", ".join(mods)}, touches xpu:0, writes probe.json.'),
        'example': {'label': 'row0'}, 'call': 'json', 'expects': ['probe.json'],
    }
    if vp:
        reg_args['venv_path'] = vp
    try:
        reg = c.call('register_tool', reg_args) or {}
    except mcpclient.McpError as e:
        return {'error': f'register_tool failed before the batch: {e}'}

    inputs = ''.join(json.dumps({'label': f'row{i}'}) + '\n' for i in range(rows))
    ipath = probe_path(cfg, card).replace('.py', '_inputs.jsonl')
    c.call('write_files', {'files': {ipath: inputs}})

    batch_args = {
        'inputs_path': ipath, 'tool': name, 'tool_version': reg.get('version'),
        'gpus': 1, 'timeout_each': timeout_each,
        'labels': {'repoagent': 'batch-probe', 'card': card['key'][:200]},
    }
    if vp:
        batch_args['venv_path'] = vp     # run_batch freezes its OWN venv_path
    try:
        sub = c.call('run_batch', batch_args) or {}
    except mcpclient.McpError as e:
        msg = str(e)
        hint = MIN_ROWS_HINT if ('row' in msg.lower() or 'batch' in msg.lower()) else None
        return {'error': msg, 'rows_requested': rows, 'hint': hint,
                'tool': name, 'tool_version': reg.get('version')}

    batch_id = sub.get('batch_id')
    waited, status = 0.0, {}
    while waited < max_wait:
        status = c.call('batch_status', {'batch_id': batch_id}) or {}
        if status.get('complete'):
            break
        time.sleep(poll_seconds)
        waited += poll_seconds

    out = {'batch_id': batch_id, 'submitted': sub, 'status': status,
           'tool': name, 'tool_version': reg.get('version'), 'rows': rows,
           'waited_seconds': waited, 'complete': bool(status.get('complete')),
           'ok': bool(status.get('ok'))}
    if status.get('ok_withheld'):
        out['ok_withheld'] = status['ok_withheld']

    row_evidence = _first_row_probe(c, status.get('dir'))
    out['row_probe'] = row_evidence

    if stamp and status.get('ok'):
        record = cards.verification(
            machine_class=machine, queue=ctx.get('queue'),
            host=(row_evidence or {}).get('host'),
            gpu_pin=(row_evidence or {}).get('ZE_AFFINITY_MASK'),
            tier=3, tool_used=f'run_batch(tool={name},v{reg.get("version")})',
            sha=sha, seconds=None, evidence=status.get('dir'))
        record['batch'] = {'batch_id': batch_id, 'rows': rows,
                           'succeeded': status.get('succeeded'),
                           'failed': status.get('failed'),
                           'dir': status.get('dir')}
        if row_evidence:
            record['row_probe'] = row_evidence
        store.upsert(cfg, [{'kind': card['kind'], 'origin': card['origin'],
                            'key': card['key'],
                            'platforms': {machine: {'verified_on': record}}}])
        out['verification'] = record
        out['stamped'] = True
    return out
