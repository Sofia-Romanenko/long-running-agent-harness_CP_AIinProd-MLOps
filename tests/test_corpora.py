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


@pytest.mark.parametrize("docs", [["01.md", "02.md"], [{"doc_id": "01.md"}, {"doc_id": "02.md"}]])
def test_real_model_summary_works_with_public_and_persisted_context(docs):
    job = {"job_id": "job-1", "status": "SUCCEEDED", "terminal_reason": "completed",
           "created_at": 10.0, "finished_at": 12.0, "calls": [], "attempts": [],
           "steps": [{"step_key": "001-retrieve", "step_name": "retrieve", "attempt": 1,
                      "output": {"query": "first", "doc_ids": ["01.md"]}},
                     {"step_key": "005-retrieve", "step_name": "retrieve", "attempt": 1,
                      "output": {"query": "second", "doc_ids": ["02.md"]}}],
           "context": {"docs": docs, "draft": "# Approved report", "publication_id": "pub-1"}}
    result = demo.summarize(job)
    assert result["retrieved_document_ids"] == ["01.md", "02.md"]
    assert len(result["retrievals"]) == 2
    assert result["report_markdown"] == "# Approved report"
    assert result["publication_id"] == "pub-1"


def test_published_extended_result_matches_corpus_and_call_accounting():
    result_dir = demo.ROOT / "report/results/extended_corpus"
    result = json.loads((result_dir / "real_llm.json").read_text())
    run = result["runs"]["normal"]
    assert result["corpus"] == demo.corpus_manifest("extended")
    assert result["job_config"]["docs_per_retrieval"] == 4
    assert run["status"] == "SUCCEEDED"
    assert run["approval_statuses"] == ["rejected", "granted"]
    assert len(run["steps"]) == 7
    assert len(run["retrievals"]) == 1
    assert run["retrieved_document_ids"] == run["retrievals"][0]["doc_ids"]
    assert len(set(run["retrieved_document_ids"])) == 4
    assert set(run["retrieved_document_ids"]) <= {d["doc_id"] for d in result["corpus"]["documents"]}
    assert run["llm_calls"] == len(run["calls"]) == 5
    assert run["llm_calls_not_committed"] == 0
    assert run["input_tokens"] == sum(c["input_tokens"] for c in run["calls"])
    assert run["output_tokens"] == sum(c["output_tokens"] for c in run["calls"])
    assert run["reported_tokens_total"] == run["input_tokens"] + run["output_tokens"]
    assert run["cost_usd"] == pytest.approx(sum(c["cost_usd"] for c in run["calls"]), abs=1e-5)
    assert (result_dir / "final_report.md").read_text().rstrip("\n") == run["report_markdown"]
    assert result["pubsvc"]["logical_publications"] == 1
    assert result["pubsvc"]["duplicate_logical_publications"] == 0
    assert len(result["baseline_retrieval_trace"]["retrieved_document_ids"]) == 6

