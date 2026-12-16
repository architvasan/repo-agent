"""Which loam MCP servers exist, which are actually up, and how to define more.

Two sources, deliberately kept apart:

  DEFINED  - what a deploy/*.yaml says, readable with the server down.
  ACTIVE   - what a running server reports from pool_status(), which echoes the
             allocation it was STARTED with.

They can disagree: editing a YAML after launch changes the definition and not
the running allocation, and that disagreement is the thing worth seeing, so
nothing here silently prefers one.
"""

from __future__ import annotations

import json
import pathlib
import os
import signal
import subprocess
import time
import re

from . import mcpclient

DEPLOY_DIR = pathlib.Path(__file__).resolve().parent.parent / 'deploy'
PORT_RANGE = range(8040, 8100)

# Read out of the YAML with a line scanner rather than a YAML parser: loam's own
# loader is the authority on validity (`validate` below calls it), and this has
# to work in the stdlib python3 the CLI promises, where PyYAML is absent.
_FIELDS = {
    'account': r'^\s+account:\s*(\S+)',
    'queue': r'^\s+queue:\s*(\S+)',
    'walltime': r'^\s+walltime:\s*"?([0-9:]+)"?',
    'nodes': r'^\s+nodes:\s*(\d+)',
    'port': r'^\s+port:\s*(\d+)',
    'host': r'^\s+host:\s*(\S+)',
    'base_dir': r'^\s+base_dir:\s*(\S+)',
    'workdir': r'^\s+workdir:\s*(\S+)',
    'endpoint_id': r'^\s+endpoint_id:\s*(\S+)',
    'launch_mode': r'^\s+launch_mode:\s*(\S+)',
    'site_profile': r'^site_profile:\s*(\S+)',
}


def _scan(path: pathlib.Path) -> dict:
    text = path.read_text()
    out = {'config': str(path), 'name': path.stem}
    for field, pattern in _FIELDS.items():
        m = re.search(pattern, text, re.M)
        if m:
            out[field] = m.group(1)
    for k in ('nodes', 'port'):
        if k in out:
            out[k] = int(out[k])
    return out


def defined(deploy_dir: pathlib.Path | None = None) -> list[dict]:
    """Every server config on disk, with its allocation, whether it runs or not."""
    d = pathlib.Path(deploy_dir or DEPLOY_DIR)
    if not d.is_dir():
        return []
    return [_scan(p) for p in sorted(d.glob('*.yaml'))]


def probe(url: str, timeout: float = 3.0) -> dict:
    """Ask one URL what it is. Never raises: unreachable is an answer."""
    try:
        c = mcpclient.Client(url, timeout=timeout)
        info = c.connect()
        tools = sorted(c.list_tools())
        status = {}
        if 'pool_status' in tools:
            try:
                status = c.call('pool_status', {}) or {}
            except mcpclient.McpError as e:
                status = {'pool_status_error': str(e)}
        return {'url': url, 'reachable': True,
                'server': (info.get('serverInfo') or {}).get('name'),
                'tool_count': len(tools), 'tools': tools, 'active': status}
    except mcpclient.McpUnavailable as e:
        return {'url': url, 'reachable': False, 'detail': str(e)}
    except mcpclient.McpError as e:
        return {'url': url, 'reachable': False, 'error': str(e)}


def survey(cfg, scan_ports: bool = False, deploy_dir=None) -> dict:
    """The fleet: each defined server, whether it is up, and any drift between
    the YAML's allocation and the allocation the live server reports."""
    rows, seen = [], set()
    for d in defined(deploy_dir):
        host = d.get('host') or '127.0.0.1'
        host = '127.0.0.1' if host in {'0.0.0.0', '::'} else host
        port = d.get('port')
        url = f'http://{host}:{port}/mcp' if port else None
        row = {'name': d['name'], 'defined': d, 'url': url}
        if url:
            seen.add(port)
            row['probe'] = probe(url)
            row['up'] = row['probe']['reachable']
            act = (row['probe'].get('active') or {})
            if act:
                # Only compare fields the YAML actually declares at this level
                # and the server actually reports. `nodes` is None in direct
                # mode (it is a cluster-only concept) and `pool_size` is nested
                # in the YAML, so a naive comparison reported an allocation
                # mismatch for a server that matched perfectly -- the same
                # crying-wolf the `local` recipes needed fixing for.
                drift = {}
                for k in ('account', 'queue', 'walltime', 'nodes', 'pool_size'):
                    if k not in act:
                        continue
                    want, have = d.get(k), act.get(k)
                    if want is None or have is None:
                        continue          # not declared here, or not applicable
                    if str(want) != str(have):
                        drift[k] = {'defined': want, 'active': have}
                if drift:
                    row['drift'] = drift
                    row['note'] = ('the running server was started with a '
                                   'different allocation than this YAML now says')
        else:
            row['up'] = False
            row['note'] = 'no port in the config; not a server config?'
        rows.append(row)

    extra = []
    if scan_ports:
        for port in PORT_RANGE:
            if port in seen:
                continue
            p = probe(f'http://127.0.0.1:{port}/mcp', timeout=0.4)
            if p['reachable']:
                extra.append(p)

    configured = cfg.get('mcp_url') if cfg else None
    return {'servers': rows, 'unconfigured_servers': extra,
            'repoagent_targets': configured,
            'targets_a_defined_server': any(r['url'] == configured for r in rows),
            'up': [r['name'] for r in rows if r.get('up')]}


def next_port(deploy_dir=None) -> int:
    used = {d['port'] for d in defined(deploy_dir) if d.get('port')}
    for port in PORT_RANGE:
        if port not in used:
            return port
    raise RuntimeError(f'no free port in {PORT_RANGE.start}..{PORT_RANGE.stop - 1}')


def define_server(name: str, *, template: str | None = None, queue: str | None = None,
                  nodes: int | None = None, walltime: str | None = None,
                  account: str | None = None, base_dir: str | None = None,
                  port: int | None = None, deploy_dir=None) -> dict:
    """Write a new server config by editing a known-good one.

    Derived from a template rather than generated: a loam config carries fields
    (endpoint_id, worker_code_dir, agent wiring) that are not ours to invent, and
    a config that merely parses can still be wrong about the site.
    """
    d = pathlib.Path(deploy_dir or DEPLOY_DIR)
    src = pathlib.Path(template) if template else (d / 'verify-server.yaml')
    if not src.is_file():
        return {'error': f'template {src} not found'}
    dest = d / f'{name}.yaml'
    if dest.exists():
        return {'error': f'{dest} already exists; pick another name'}

    text = src.read_text()
    port = port or next_port(deploy_dir)
    edits = {}

    def sub(pattern, value, label, applied):
        """`value` is a regex REPLACEMENT (it carries \\g<1>), so the thing to
        report is `applied` - the value asked for, not the substitution string."""
        nonlocal text
        new, n = re.subn(pattern, value, text, count=1, flags=re.M)
        if n:
            text = new
            edits[label] = applied
        else:
            edits[label] = f'NOT APPLIED (no {label} line in the template)'

    if queue:
        sub(r'^(\s+queue:).*$', rf'\g<1> {queue}', 'queue', queue)
    if nodes is not None:
        sub(r'^(\s+nodes:).*$', rf'\g<1> {nodes}', 'nodes', nodes)
    if walltime:
        sub(r'^(\s+walltime:).*$', rf'\g<1> "{walltime}"', 'walltime', walltime)
    if account:
        sub(r'^(\s+account:).*$', rf'\g<1> {account}', 'account', account)
    sub(r'^(\s+port:).*$', rf'\g<1> {port}', 'port', port)
    if base_dir:
        bd = base_dir.rstrip('/')
        sub(r'^(\s+base_dir:).*$', rf'\g<1> {bd}', 'base_dir', bd)
        # workdir MUST live under base_dir; loam rejects the config otherwise.
        sub(r'^(\s+workdir:).*$', rf'\g<1> {bd}/work', 'workdir', bd + '/work')

    header = (f'# RepoAgent server config {name!r}, derived from {src.name}.\n'
              f'# Launch it with deploy/serve_only.py - NOT `python -m loam`, which\n'
              f'# would run a whole campaign.\n')
    dest.write_text(header + text)
    return {'created': str(dest), 'name': name, 'port': port, 'edits': edits,
            'launch': ('cd /Users/architvasan/Desktop/Code/loam_developing/loam && '
                       f'HPC_MIN_BATCH_ROWS=1 .venv/bin/python {d}/serve_only.py {dest}'),
            'next': 'run `repoagent servers --validate` before launching it'}


def validate(path: str, loam_dir: str | None = None) -> dict:
    """Ask loam's own loader whether a config is valid - the only real check."""
    import subprocess
    loam_dir = loam_dir or '/Users/architvasan/Desktop/Code/loam_developing/loam'
    py = pathlib.Path(loam_dir) / '.venv' / 'bin' / 'python'
    if not py.exists():
        return {'checked': False, 'reason': f'no loam venv at {py}'}
    code = (
        'import sys, json;'
        'sys.path.insert(0, sys.argv[1]);'
        'from loam.config import load;'
        'c = load(sys.argv[2]);'
        'd = c.execution.hpc;'
        'print(json.dumps({"valid": True, "account": d.allocation.account,'
        ' "queue": d.allocation.queue, "nodes": d.allocation.nodes,'
        ' "walltime": str(d.allocation.walltime), "base_dir": str(d.base_dir),'
        ' "url": f"http://{d.host}:{d.port}/mcp"}))'
    )
    r = subprocess.run([str(py), '-c', code, loam_dir, path],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        tail = [ln for ln in r.stderr.strip().splitlines() if ln.strip()]
        return {'valid': False, 'error': tail[-1] if tail else r.stderr[-400:]}
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return {'valid': False, 'error': r.stdout[-400:]}


# --- bringing one online -------------------------------------------------
# probe() and survey() answer "is it up?". Nothing here could make it up, so a
# down server meant leaving the app, finding the loam checkout, and remembering
# an interpreter and a working directory. That is the gap this closes.
#
# "Deterministically" cannot mean "quickly": a cold start submits a PBS
# allocation and loam's own warm timeout defaults to four hours. What it CAN
# mean is a definite answer -- up, starting, or failed, never "should be fine" --
# and the same request twice leaving one server, not two.

RUNFILE = 'server-launches.json'
LAUNCH_STATES = ('already_up', 'up', 'starting', 'failed', 'refused')


def _runfile(cfg) -> pathlib.Path:
    base = (cfg or {}).get('state_dir') or (cfg or {}).get('corpus_dir') or '.'
    return pathlib.Path(base) / RUNFILE


def _read_launches(cfg) -> dict:
    p = _runfile(cfg)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text() or '{}')
    except json.JSONDecodeError:
        return {}


def _note_launch(cfg, name: str, entry: dict) -> None:
    d = _read_launches(cfg)
    d[name] = entry
    p = _runfile(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=1, sort_keys=True) + '\n')


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError, TypeError):
        return False


def bring_up(cfg, name: str, *, wait: float = 0.0, poll: float = 5.0,
             deploy_dir=None, execute: bool = True) -> dict:
    """Start a defined server and report a definite state.

    Idempotent by design: a server already answering is never started again, and
    a launch this function previously started and that is still alive is reported
    rather than duplicated. Two of these processes would mean two PBS
    allocations, one of them unreachable and silently burning the allocation.
    """
    rows = {d['name']: d for d in defined(deploy_dir)}
    if name not in rows:
        return {'state': 'refused', 'why': f'no server named {name!r}',
                'known': sorted(rows)}
    d = rows[name]
    port = d.get('port')
    if not port:
        return {'state': 'refused', 'why': 'this config declares no port'}
    host = d.get('host') or '127.0.0.1'
    host = '127.0.0.1' if host in {'0.0.0.0', '::'} else host
    url = f'http://{host}:{port}/mcp'

    # 1. Already answering? Then there is nothing to do, and saying so is the
    #    whole point of being idempotent.
    first = probe(url, timeout=3.0)
    if first.get('reachable'):
        return {'state': 'already_up', 'url': url, 'name': name,
                'server': first.get('server'), 'tool_count': first.get('tool_count'),
                'nothing_was_started': True}

    # 2. A launch we started earlier may still be coming up. Starting a second
    #    one would submit a second allocation.
    prev = _read_launches(cfg).get(name) or {}
    if _alive(prev.get('pid')):
        return {'state': 'starting', 'url': url, 'name': name,
                'pid': prev['pid'], 'started_at': prev.get('started_at'),
                'log': prev.get('log'),
                'why_not_started_again': (
                    'A launch for this server is already running. Two would mean '
                    'two PBS allocations, one of them unreachable and still '
                    'spending the account.'),
                'how_to_watch': f"tail -f {prev.get('log')}"}

    launcher = _launch_command(cfg, d)
    if launcher.get('error'):
        return {'state': 'refused', 'why': launcher['error'],
                'what_to_fix': launcher.get('fix')}
    if not execute:
        return {'state': 'refused', 'why': 'dry run: nothing was started',
                'would_run': launcher['display'], 'cwd': launcher['cwd'],
                'url': url}

    log = pathlib.Path(launcher['log'])
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, 'ab') as fh:
        fh.write(f"\n=== launch {name} at {_now()} ===\n".encode())
        proc = subprocess.Popen(
            launcher['argv'], cwd=launcher['cwd'], env=launcher['env'],
            stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            start_new_session=True)
    _note_launch(cfg, name, {'pid': proc.pid, 'started_at': _now(),
                             'log': str(log), 'url': url,
                             'argv': launcher['display']})

    waited = 0.0
    while waited < max(0.0, wait):
        time.sleep(min(poll, max(0.0, wait) - waited))
        waited += poll
        if proc.poll() is not None:
            return {'state': 'failed', 'name': name, 'url': url,
                    'exit_code': proc.returncode, 'log': str(log),
                    'log_tail': _tail(log, 25),
                    'what_this_means': 'the launcher exited before the server '
                                       'answered; nothing is listening'}
        p = probe(url, timeout=3.0)
        if p.get('reachable'):
            return {'state': 'up', 'name': name, 'url': url, 'pid': proc.pid,
                    'seconds': round(waited, 1), 'server': p.get('server'),
                    'tool_count': p.get('tool_count'), 'log': str(log)}

    return {
        'state': 'starting', 'name': name, 'url': url, 'pid': proc.pid,
        'waited_seconds': round(waited, 1), 'log': str(log),
        'not_yet_answering': (
            'The launcher is running but the server has not answered yet. A cold '
            'start submits a PBS allocation and waits in the queue, so this is '
            'normal and can take a long time -- it is NOT a failure.'),
        'how_to_watch': f'tail -f {log}',
        'check_again': f'repoagent servers --probe {name}',
        'stop_it_with': f'repoagent servers --stop {name}   # SIGINT, never -9',
    }


def stop(cfg, name: str) -> dict:
    """Stop a server this app started. SIGINT only.

    serve_only.py releases its PBS allocation on SIGINT. A SIGKILL skips that
    handler and leaks the allocation, which keeps spending the account with
    nothing listening -- so this never escalates to -9, even if the process is
    slow to go.
    """
    prev = _read_launches(cfg).get(name) or {}
    pid = prev.get('pid')
    if not pid:
        return {'stopped': False, 'why': f'no launch of {name!r} recorded here',
                'note': 'a server started outside this app is not ours to stop'}
    if not _alive(pid):
        return {'stopped': False, 'already_gone': True, 'pid': pid}
    try:
        os.kill(pid, signal.SIGINT)
    except OSError as e:
        return {'stopped': False, 'pid': pid, 'error': str(e)}
    return {'stopped': True, 'pid': pid, 'signal': 'SIGINT',
            'why_not_kill_9': ('serve_only releases the PBS allocation in its '
                               'SIGINT handler; -9 skips it and leaks the '
                               'allocation'),
            'confirm_with': f'repoagent servers --probe {name}'}


def _tail(path, n: int = 20) -> list[str]:
    try:
        return pathlib.Path(path).read_text(errors='replace').splitlines()[-n:]
    except OSError:
        return []


def _now() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _launch_command(cfg, d: dict) -> dict:
    """Resolve HOW to start this server, or say exactly what is missing.

    The recipe lives in config, not in code: the loam checkout and its interpreter
    are the user's, and guessing at either is how a launcher starts the wrong
    python against the wrong campaign.
    """
    loam_dir = (cfg or {}).get('loam_dir')
    if not loam_dir:
        return {'error': 'config has no loam_dir, so the launcher does not know '
                         'where loam lives',
                'fix': "set loam_dir in the repoagent config to the loam checkout"}
    loam_path = pathlib.Path(str(loam_dir)).expanduser()
    if not loam_path.is_dir():
        return {'error': f'loam_dir does not exist: {loam_path}',
                'fix': 'point loam_dir at the loam checkout'}
    py = (cfg or {}).get('loam_python') or str(loam_path / '.venv312' / 'bin' / 'python')
    if not pathlib.Path(py).exists():
        return {'error': f'loam interpreter not found: {py}',
                'fix': "set loam_python in the repoagent config"}
    serve = DEPLOY_DIR / 'serve_only.py'
    if not serve.exists():
        return {'error': f'serve_only.py is missing from {DEPLOY_DIR}'}
    cfg_path = pathlib.Path(d.get('_path') or (DEPLOY_DIR / f"{d['name']}.yaml"))
    env = dict(os.environ)
    env.setdefault('HPC_MIN_BATCH_ROWS', '1')
    argv = [py, str(serve), '--warm', str(cfg_path)]
    logdir = pathlib.Path((cfg or {}).get('state_dir') or '.') / 'server-logs'
    return {'argv': argv, 'cwd': str(loam_path), 'env': env,
            'log': str(logdir / f"{d['name']}.log"),
            'display': ' '.join(argv)}
