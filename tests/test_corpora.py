"""The extended fixture is separate, reproducible and usable without a paid call."""
import json
import sys

import pytest

from harness.agent import search_documents
from scripts import real_llm_demo as demo


def test_extended_corpus_preserves_baseline_and_adds_synthetic_documents():
    baseline = demo.corpus_manifest("baseline")
    extended = demo.corpus_manifest("extended")
    assert baseline["document_count"] == 6
    assert extended["document_count"] == 30
    baseline_by_id = {d["doc_id"]: d for d in baseline["documents"]}
    extended_by_id = {d["doc_id"]: d for d in extended["documents"]}
    assert all(extended_by_id[name] == doc for name, doc in baseline_by_id.items())
    for name in extended_by_id.keys() - baseline_by_id.keys():
        assert 200 <= extended_by_id[name]["words"] <= 500
        assert "Synthetic test document" in (demo.ROOT / extended["path"] / name).read_text()
    assert extended["word_count"] > 6000
    assert demo.corpus_manifest("extended") == extended


def test_extended_search_excludes_previously_retrieved_documents():
    path = str(demo.ROOT / demo.CORPORA["extended"])
    first = search_documents(path, demo.TOPIC, 4, [])
    ids = [doc["doc_id"] for doc in first]
    second = search_documents(path, "dispatch migration lock incident", 4, ids)
    assert len(first) == len(second) == 4
    assert not set(ids) & {doc["doc_id"] for doc in second}
    assert first == search_documents(path, demo.TOPIC, 4, [])


def test_inspect_corpus_needs_no_provider_or_result_directory(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["real_llm_demo.py", "--corpus", "extended",
                                     "--docs-per-retrieval", "6", "--inspect-corpus"])

    def forbidden(*args, **kwargs):
        pytest.fail("Preview must not start a paid run or create results")

    monkeypatch.setattr(demo, "load_env_file", forbidden)
    monkeypatch.setattr(demo, "output_path", forbidden)
    monkeypatch.setattr(demo, "Stack", forbidden)
    demo.main()
    result = json.loads(capsys.readouterr().out)
    assert result["corpus"]["document_count"] == 30
    assert result["job_config"]["docs_per_retrieval"] == 6
    assert len(result["first_retrieval"]) == 6


def test_extended_corpus_requires_separate_output_directory(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["real_llm_demo.py", "--corpus", "extended"])
    with pytest.raises(SystemExit) as exc:
        demo.main()
    assert exc.value.code == 2

