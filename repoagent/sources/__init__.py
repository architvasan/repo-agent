"""Source registry.

PaperAgent's `fetch_subject` is an `if sname == "arxiv" / elif "europepmc"` chain,
so adding a source means editing core. That is the single thing this build fixes
first (DESIGN.md -> Build strategy). A source is any callable:

    fetch(cfg, **kw) -> list[card]

registered by name. Nothing in core knows what sources exist.
"""
from __future__ import annotations

from typing import Callable

REGISTRY: dict[str, Callable] = {}
_DOC: dict[str, str] = {}


def register(name: str, fn: Callable | None = None):
    def _wrap(f):
        REGISTRY[name] = f
        _DOC[name] = (f.__doc__ or '').strip().split('\n')[0]
        return f
    return _wrap(fn) if fn else _wrap


def get(name: str) -> Callable:
    if name not in REGISTRY:
        raise KeyError(f'unknown source {name!r}; have {sorted(REGISTRY)}')
    return REGISTRY[name]


def names() -> list[str]:
    return sorted(REGISTRY)


def describe() -> dict[str, str]:
    return dict(_DOC)


def load_all() -> None:
    """Import the bundled sources so they self-register."""
    from . import pinned, clones, kg, github, platforms, skilldesc  # noqa: F401
