"""The Ollama tags the Deploy LLM page offers exist in the backend catalogues.

DeployLLM.vue keeps its own lists. Simple mode sends `model` straight to the deploy
API, which only accepts ids from LLM_CATALOG["models"]["ollama"]: before 2026-12 it
offered untagged names (phi3, mistral, llama3.1, ...) that the API refused, and a
`llama3.2:8b` tag that does not exist.
"""
import re
from pathlib import Path

from app.api.llm import LLM_CATALOG, OLLAMA_CATALOG, RAG_CATALOG

VUE = (Path(__file__).resolve().parents[2] / "frontend/src/views/DeployLLM.vue").read_text()
DEPLOYABLE = {m["id"] for m in LLM_CATALOG["models"]["ollama"]}
KNOWN = DEPLOYABLE | {m["id"] for m in OLLAMA_CATALOG} | {m["id"] for m in RAG_CATALOG}


def _block(start, end):
    return VUE.split(start, 1)[1].split(end, 1)[0]


def test_simple_mode_models_are_deployable_ids():
    use_case = re.findall(r"model: '([^']+)'", _block("const USE_CASE_MODELS = {", "\n}\n"))
    recs = _block("const SIMPLE_RECS = {", "\n}\n")
    ollama_recs = [m for line in recs.splitlines() if "engine:" not in line
                   for m in re.findall(r"model: '([^']+)'", line)]
    assert use_case and ollama_recs
    assert sorted(set(use_case + ollama_recs) - DEPLOYABLE) == []


def test_catalog_and_quick_pull_tags_are_known():
    catalog = re.findall(r"id: '([^']+)'", _block("const CATALOG_CATEGORIES = [", "\n]\n"))
    catalog = [t for t in catalog if t not in {"chat", "code", "vision", "reasoning", "embedding"}]
    quick = re.findall(r"id: '([^']+)'", _block("const QUICK_PULL_MODELS = [", "\n]\n"))
    assert len(catalog) > 15 and quick
    assert sorted(set(catalog + quick) - KNOWN) == []


def test_no_known_bad_tags():
    for bad in ("llama3.2:8b", "nous-hermes2", "bakllava"):
        assert bad not in VUE
        assert bad not in KNOWN


def test_small_defaults_stay_small():
    # A memory-overcommitted Proxmox host killed test VMs loading models of 4 GB and up.
    small = [m for m in LLM_CATALOG["models"]["ollama"][:9]]
    assert all(m["size_gb"] <= 2.5 for m in small)
    assert {"llama3.2:1b", "nomic-embed-text"} <= DEPLOYABLE
    assert "qwen2.5:3b" in KNOWN  # pulled by the Meme Maker stack
