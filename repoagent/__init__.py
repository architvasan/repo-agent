"""RepoAgent - a corpus of verified software-artifact cards for weak agents.

Design of record: ../DESIGN.md. The core is stdlib-only on purpose: the ground
contract is a JSON-in/JSON-out CLI that must run on a login node with no venv.
Vector search (faiss + datasets + sentence-transformers) is an OPTIONAL lazy
import; every path degrades to deterministic keyword matching without it.
"""
__version__ = '0.1.0'
