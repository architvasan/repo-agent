"""Vector index - OPTIONAL, lazy, with a deterministic fallback.

Layout and contract are experiments-index's, unchanged: faiss.index +
dataset/ (row-aligned, FAISS row i <-> dataset row i), MiniLM-384,
IndexFlatIP with normalized embeddings so inner product == cosine, fcntl lock,
and the dataset committed BEFORE the index so a mid-failure cannot leave the
index ahead of the data.

faiss / datasets / sentence_transformers are NOT importable in the default
python3 on this machine, so `keyword_search` is what actually runs in v1. That is
by design: the ground contract must work on a login node with no venv.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

from . import cards

STOP = set('a an the of for to in on with and or is are be this that it its as by '
           'from at use used using you your we our can will library tool code repo '
           'repository implementation based support provides'.split())


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r'[a-z0-9][a-z0-9\-_\.]+', (text or '').lower())
            if t not in STOP and len(t) > 1]


def available() -> dict:
    out = {}
    for mod in ('faiss', 'datasets', 'sentence_transformers'):
        try:
            __import__(mod)
            out[mod] = True
        except ImportError:
            out[mod] = False
    return out


def usable() -> bool:
    return all(available().values())


def keyword_search(corpus: list[dict], query: str, limit: int = 10) -> list[dict]:
    """Deterministic ranking: IDF-weighted overlap on the composed embed text.

    Unlike PaperAgent's relevance_score (full-phrase 1 / partial 0.3 / +0.15
    title, hand-tuned), this at least weights by rarity, so a match on
    'weighted-ensemble' outranks a match on 'protein' across a corpus where
    nearly everything is protein.
    """
    q = _tokens(query)
    if not q:
        return []
    docs = [(c, _tokens(cards.embed_text(c))) for c in corpus]
    n = len(docs) or 1
    df: dict[str, int] = {}
    for _, toks in docs:
        for t in set(toks):
            df[t] = df.get(t, 0) + 1

    scored = []
    for c, toks in docs:
        tset = set(toks)
        if not tset:
            continue
        score = 0.0
        hits = []
        for t in set(q):
            idf = math.log((n + 1) / (df.get(t, 0) + 1)) + 1.0
            if t in tset:
                score += idf
                hits.append(t)
            else:
                for cand in tset:
                    if len(t) > 4 and (t in cand or cand in t):
                        score += 0.35 * idf
                        hits.append(t)
                        break
        if (c.get('name') or '').lower() in {t.lower() for t in q}:
            score += 3.0
        if score > 0:
            scored.append({'card': c, 'score': round(score, 4), 'matched': sorted(set(hits)),
                           'how': 'keyword'})
    scored.sort(key=lambda r: -r['score'])
    return scored[:limit]


# --- optional vector path -------------------------------------------------

def _paths(cfg):
    d = Path(cfg.index_dir)
    return d / 'faiss.index', d / 'dataset', str(d / 'faiss.index') + '.lock'


def build(cfg, corpus: list[dict]) -> dict:
    """Build fresh from the corpus. Requires the optional deps."""
    if not usable():
        return {'ok': False, 'reason': 'optional deps missing', 'have': available()}
    import faiss, fcntl  # noqa: E401
    from datasets import Dataset
    from sentence_transformers import SentenceTransformer

    idx_path, ds_path, lock = _paths(cfg)
    Path(cfg.index_dir).mkdir(parents=True, exist_ok=True)
    records = [{'text': cards.embed_text(c), 'key': c['key'], 'kind': c['kind'],
                'origin': c.get('origin') or '', 'name': c.get('name') or ''}
               for c in corpus if cards.embed_text(c).strip()]
    if not records:
        return {'ok': False, 'reason': 'nothing to embed'}
    enc = SentenceTransformer(cfg.encoder)
    vecs = enc.encode([r['text'] for r in records], normalize_embeddings=True)
    with open(lock, 'a+') as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            ds = Dataset.from_list(records)
            ds.save_to_disk(str(ds_path))          # dataset first, always
            index = faiss.IndexFlatIP(int(cfg.encoder_dim))
            index.add(vecs)
            faiss.write_index(index, str(idx_path))
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    return {'ok': True, 'rows': len(records), 'index': str(idx_path)}


def vector_search(cfg, query: str, limit: int = 10) -> list[dict] | None:
    if not usable():
        return None
    import faiss
    from datasets import load_from_disk
    from sentence_transformers import SentenceTransformer
    idx_path, ds_path, _ = _paths(cfg)
    if not idx_path.exists() or not ds_path.exists():
        return None
    index = faiss.read_index(str(idx_path))
    ds = load_from_disk(str(ds_path))
    enc = SentenceTransformer(cfg.encoder)
    qv = enc.encode([query], normalize_embeddings=True)
    scores, rows = index.search(qv, min(limit, index.ntotal))
    out = []
    for score, row in zip(scores[0], rows[0]):
        if row < 0:
            continue
        rec = ds[int(row)]
        out.append({'key': rec['key'], 'score': float(score), 'how': 'vector'})
    return out
