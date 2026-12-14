"""Single source of truth for paths. Every module resolves through here.

Config-driven from the first commit so the public split at v3 is an extraction,
not a fork (DESIGN.md -> Build strategy).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ENV_VAR = 'REPOAGENT_CONFIG'
_HERE = Path(__file__).resolve().parent.parent

DEFAULTS = {
    'corpus_dir': '~/Desktop/RepoLibrary',
    'skills_out_dir': '~/Desktop/RepoLibrary/_skills',
    'index_dir': '~/Desktop/RepoLibrary/_index',
    'code_dirs': ['~/Desktop/Code'],
    'own_owners': ['architvasan'],
    'claude_skills_dir': '~/.claude/skills',
    'scan_depth': 2,
    'kg_triples': '~/.hermes/kg/global.triples.jsonl',
    'skillaxe_set_upstream': '',
    'gh_bin': 'gh',
    'python_bin': 'python3',
    'platforms': ['aurora', 'polaris', 'jupiter', 'local'],
    'mcp_url': 'http://127.0.0.1:8000/mcp',
    'hpc_base_dir': '',
    'probe_subdir': 'repoagent_probes',
    'software_root': '/flare/FRAME-IDP/avasan/Software/RepoAgent_Suggestions',
    'software_root_var': 'REPOAGENT_SOFTWARE_ROOT',
    'default_tracks': 'main',
    'drift_ttl_days': 7,
    'port': 8788,
    'encoder': 'sentence-transformers/all-MiniLM-L6-v2',
    'encoder_dim': 384,
}

_PATH_KEYS = ('corpus_dir', 'skills_out_dir', 'index_dir', 'kg_triples',
              'skillaxe_set_upstream', 'claude_skills_dir')


def _expand(v: str) -> str:
    return os.path.expandvars(os.path.expanduser(v)) if v else v


def config_path() -> Path:
    if os.environ.get(ENV_VAR):
        return Path(_expand(os.environ[ENV_VAR]))
    return _HERE / 'config.json'


class Config(dict):
    """Resolved config. Path-valued keys come back as Path objects."""

    def __getattr__(self, k):
        try:
            return self[k]
        except KeyError as e:
            raise AttributeError(k) from e

    def as_exports(self) -> str:
        """Shell `export` lines, so scripts and cron share one source of truth."""
        out = []
        for k, v in sorted(self.items()):
            if isinstance(v, (list, tuple)):
                v = ':'.join(str(x) for x in v)
            out.append(f'export REPOAGENT_{k.upper()}={json.dumps(str(v))}')
        return '\n'.join(out)


def load(path: Path | None = None) -> Config:
    p = path or config_path()
    raw = dict(DEFAULTS)
    if p.exists():
        try:
            raw.update(json.loads(p.read_text()))
        except json.JSONDecodeError as e:
            raise SystemExit(f'config {p} is not valid JSON: {e}')
    for k in _PATH_KEYS:
        raw[k] = Path(_expand(raw[k])) if raw.get(k) else None
    raw['code_dirs'] = [Path(_expand(d)) for d in raw.get('code_dirs') or []]
    raw['_config_path'] = str(p)
    return Config(raw)
