"""Offline importer tests use invented fixture pages, never live provider calls."""
import io
import json
import ssl
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from scripts import prepare_gitlab_corpus as importer
from scripts import real_llm_demo as demo


REV = "a" * 40
LICENSE = b"Copyright (c) Test Fixture\nPermission is hereby granted for this test fixture.\n"


def test_importer_uses_trusted_ca_bundle_without_disabling_tls():
    context = importer.trusted_tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert context.cert_store_stats()["x509_ca"] > 0


def make_archive(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, body in members.items():
            member = tarfile.TarInfo(name)
            member.size = len(body)
            tar.addfile(member, io.BytesIO(body))


@pytest.fixture
def source_archive(tmp_path):
    root = f"handbook-{REV}-content-handbook-engineering-infrastructure-platforms"
    first = ("---\ntitle: Incident management fixture\n---\n\n" +
             "<!-- OMIT COMMENT -->\n```sh\nOMIT COMMAND\n```\n" +
             "Incident responders review service availability and recovery evidence. " * 140).encode()
    second = ("# Capacity planning fixture\n\n" + "Capacity teams monitor resource saturation and validate forecasts. " * 50).encode()
    third = ("# Team planning fixture\n\n" + "A team reviews its calendar and meeting notes each week. " * 20).encode()
    archive = tmp_path / "snapshot.tar.gz"
    make_archive(archive, {f"{root}/{importer.SCOPE}/incident-management/_index.md": first,
                           f"{root}/{importer.SCOPE}/capacity-planning.md": second,
                           f"{root}/{importer.SCOPE}/team.md": third,
                           f"{root}/{importer.SCOPE}/redirect.md": b"Page moved.",
                           f"{root}/content/handbook/company/unrelated.md": third,
                           f"{root}/images/example.png": b"not markdown"})
    license_path = tmp_path / "LICENSE"
    license_path.write_bytes(LICENSE)
    return archive, license_path


def test_offline_import_is_deterministic_bounded_and_attributed(tmp_path, source_archive):
    archive, _ = source_archive
    files = importer.archive_sources(archive, REV)
    assert len(files) == 4
    a = importer.build_corpus(files, LICENSE, REV, tmp_path / "first", 2)
    b = importer.build_corpus(files, LICENSE, REV, tmp_path / "second", 2)
    assert a == b
    assert a["source_count"] == 2
    assert a["chunk_count"] > a["source_count"]
    assert a["selection"]["eligible_sources"] == 3
    assert all("team.md" not in source["path"] for source in a["sources"])
    assert (tmp_path / "first/LICENSE").read_bytes() == LICENSE
    for doc in a["documents"]:
        content = (tmp_path / "first/docs" / doc["doc_id"]).read_bytes()
        assert content == (tmp_path / "second/docs" / doc["doc_id"]).read_bytes()
        assert importer.sha256(content) == doc["sha256"]
        assert doc["source_url"].startswith(f"{importer.REPOSITORY}/-/blob/{REV}/")
        assert doc["source_url"].encode() in content
        assert doc["body_words"] <= importer.MAX_WORDS
        assert doc["body_chars"] <= importer.MAX_CHARS
        assert b"OMIT COMMENT" not in content and b"OMIT COMMAND" not in content
    with pytest.raises(ValueError, match="already exists"):
        importer.build_corpus(files, LICENSE, REV, tmp_path / "first", 2)


def test_archive_rejects_wrong_commit_and_unsafe_paths(tmp_path):
    path = tmp_path / "bad.tar.gz"
    make_archive(path, {"handbook-other/incident.md": b"invalid"})
    with pytest.raises(ValueError, match="pinned commit"):
        importer.archive_sources(path, REV)
    make_archive(path, {f"handbook-{REV}/../unsafe.md": b"invalid"})
    with pytest.raises(ValueError, match="Unsafe path"):
        importer.archive_sources(path, REV)


def test_preview_validates_import_and_exposes_provenance(tmp_path, source_archive, monkeypatch, capsys):
    archive, license_path = source_archive
    output = tmp_path / "var/corpora/gitlab"
    monkeypatch.setattr(sys, "argv", ["prepare_gitlab_corpus.py", "--archive", str(archive),
                                     "--license-file", str(license_path), "--revision", REV, "--output-dir", str(output),
                                     "--max-sources", "2"])
    monkeypatch.setattr(importer, "download", lambda *a: pytest.fail("Offline import must not download"))
    importer.main()
    capsys.readouterr()
    monkeypatch.setattr(demo, "ROOT", tmp_path)
    corpus = demo.corpus_manifest("gitlab")
    assert corpus["source_count"] == 2
    assert corpus["source_snapshot"]["revision"] == REV
    assert corpus["document_count"] == len(corpus["documents"])
    monkeypatch.setattr(sys, "argv", ["real_llm_demo.py", "--corpus", "gitlab", "--inspect-corpus"])
    monkeypatch.setattr(demo, "load_env_file", lambda *a: pytest.fail("Preview must not access the provider"))
    demo.main()
    result = json.loads(capsys.readouterr().out)
    assert result["job_config"]["topic"] == demo.GITLAB_TOPIC
    assert len(result["first_retrieval"]) == 4
    assert all(d["source_url"].startswith(importer.REPOSITORY) for d in result["first_retrieval"])
    (output / "docs" / corpus["documents"][0]["doc_id"]).write_text("altered", encoding="utf-8")
    with pytest.raises(ValueError, match="provenance manifest"):
        demo.corpus_manifest("gitlab")


def test_online_resolves_main_then_uses_exact_commit(tmp_path, source_archive, monkeypatch):
    archive, license_path = source_archive
    calls = []

    def fixture_download(url, dest, limit):
        calls.append(url)
        assert f"/projects/{importer.PROJECT_ID}/" in url
        if url.endswith("/repository/commits/main"):
            dest.write_text(json.dumps({"id": REV}))
        elif "/repository/archive.tar.gz?" in url:
            assert f"sha={REV}" in url
            dest.write_bytes(archive.read_bytes())
        elif "/repository/files/LICENSE/raw?" in url:
            assert f"ref={REV}" in url
            dest.write_bytes(license_path.read_bytes())
        else:
            pytest.fail(f"Unexpected URL: {url}")

    monkeypatch.setattr(importer, "download", fixture_download)
    files, license_bytes, revision = importer.online_sources(tmp_path, "main")
    assert revision == REV
    assert len(files) == 4 and license_bytes == LICENSE
    assert len(calls) == 3


def test_archive_404_falls_back_to_same_exact_commit(tmp_path, monkeypatch):
    from urllib.error import HTTPError

    def missing_archive(url, dest, limit):
        if url.endswith("/repository/commits/main"):
            dest.write_text(json.dumps({"id": REV}))
        else:
            raise HTTPError(url, 404, "Not Found", None, None)

    def fallback(tmp, ref):
        assert ref == REV  # do not re-resolve main or substitute another revision
        return {"fixture.md": b"fixture"}, LICENSE, ref

    monkeypatch.setattr(importer, "download", missing_archive)
    monkeypatch.setattr(importer, "git_sources", fallback)
    assert importer.online_sources(tmp_path, "main")[2] == REV
    assert importer.online_sources(tmp_path, REV)[2] == REV


def test_commit_lookup_404_uses_git_main(tmp_path, monkeypatch):
    def missing_commit(*args):
        raise OSError("HTTP 404")

    def fallback(tmp, ref):
        assert ref == "main"
        return {"fixture.md": b"fixture"}, LICENSE, REV

    monkeypatch.setattr(importer, "download", missing_commit)
    monkeypatch.setattr(importer, "git_sources", fallback)
    assert importer.online_sources(tmp_path, "main")[2] == REV


def test_sparse_git_fallback_reads_only_scope_and_license(tmp_path, monkeypatch):
    source = tmp_path / "source.git"
    source.mkdir()
    git = lambda *args: subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()
    git("init", "-q", "-b", "main")
    git("config", "uploadpack.allowFilter", "true")
    scope = source / importer.SCOPE
    (scope / "nested").mkdir(parents=True)
    (source / "LICENSE").write_bytes(LICENSE)
    (scope / "incident.md").write_bytes(b"Incident details")
    (scope / "nested/capacity.md").write_bytes(b"Capacity details")
    (scope / "image.png").write_bytes(b"not markdown")
    (source / "unrelated.md").write_bytes(b"outside scope")
    (scope / "link.md").symlink_to(source / "unrelated.md")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Fixture")
    revision = git("rev-parse", "HEAD")
    monkeypatch.setattr(importer, "REPOSITORY", source.as_uri().removesuffix(".git"))

    for ref, directory in (("main", "branch"), (revision, "pinned")):
        work = tmp_path / directory
        work.mkdir()
        files, license_bytes, resolved = importer.git_sources(work, ref)
        assert resolved == revision
        assert license_bytes == LICENSE
        assert files == {f"{importer.SCOPE}/incident.md": b"Incident details",
                         f"{importer.SCOPE}/nested/capacity.md": b"Capacity details"}
        assert not (work / "checkout" / importer.SCOPE / "image.png").exists()
        assert not (work / "checkout/unrelated.md").exists()


def test_published_gitlab_result_has_traceable_evidence_and_consistent_totals():
    """Validate the saved real-domain run without requiring GitLab or Anthropic."""
    import re

    root = Path(__file__).resolve().parents[1]
    result_dir = root / "report/results/gitlab"
    result = json.loads((result_dir / "real_llm.json").read_text())
    corpus = result["corpus"]
    run = result["runs"]["normal"]
    docs = {d["doc_id"]: d for d in corpus["documents"]}
    assert corpus["source_snapshot"]["revision"] == "e696ce2ed8feeff912d452ca279377acb6172437"
    assert corpus["source_count"] == len(corpus["source_snapshot"]["sources"]) == 120
    assert corpus["document_count"] == len(docs) == 530
    assert corpus["body_word_count"] == sum(d["body_words"] for d in docs.values()) == 156904
    assert corpus["word_count"] == sum(d["words"] for d in docs.values())
    assert run["status"] == "SUCCEEDED"
    assert len(run["steps"]) == 11
    assert len(run["retrievals"]) == 2
    selected = [doc_id for retrieval in run["retrievals"] for doc_id in retrieval["doc_ids"]]
    assert selected == run["retrieved_document_ids"]
    assert len(selected) == len(set(selected)) == 8
    for src in run["retrieved_sources"]:
        assert src["doc_id"] in selected
        assert src["source_url"] == docs[src["doc_id"]]["source_url"]
    retrieved_urls = {src["source_url"] for src in run["retrieved_sources"]}
    report = run["report_markdown"]
    cited = set(re.findall(r"https://[^)\s]+", report))
    assert len(retrieved_urls) == 7
    assert len(cited) == 6 and cited <= retrieved_urls
    assert (result_dir / "final_report.md").read_text() == report + "\n"
    assert len(run["calls"]) == run["llm_calls"] == 8
    assert run["input_tokens"] == sum(call["input_tokens"] for call in run["calls"])
    assert run["output_tokens"] == sum(call["output_tokens"] for call in run["calls"])
    assert result["pubsvc"]["logical_publications"] == 1
    assert result["pubsvc"]["duplicate_logical_publications"] == 0
