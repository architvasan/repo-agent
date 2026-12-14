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
