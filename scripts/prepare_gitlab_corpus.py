"""Build a reproducible, chunked corpus from the public GitLab Handbook.

No credentials are required. The source copy stays under git-ignored var/;
the manifest retains file-level provenance and checksums for every excerpt.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import certifi


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://gitlab.com/gitlab-com/content-sites/handbook"
# Numeric project ID from the official GitLab project page; avoids encoded-path routing.
PROJECT_ID = 42817607
API = f"https://gitlab.com/api/v4/projects/{PROJECT_ID}"
DEFAULT_REVISION = "main"  # resolved to a full commit before reading any documents
COMMIT_PATTERN = r"[0-9a-f]{40}"
SCOPE = "content/handbook/engineering/infrastructure-platforms"
DEFAULT_OUTPUT = ROOT / "var/corpora/gitlab"
DEFAULT_MAX_SOURCES = 120
MAX_WORDS = 350
MAX_CHARS = 2800  # body only, before source metadata
MAX_SOURCE_BYTES = 250_000
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
TOPICS = ("incident", "reliability", "sre", "on-call", "monitor", "observability",
          "capacity", "saturation", "change-management", "disaster-recovery",
          "database", "backup", "availability", "slo", "service-level", "alert",
          "postmortem", "emergency-change", "production", "scalability")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def trusted_tls_context() -> ssl.SSLContext:
    """Keep normal TLS checks and supplement Python's possibly empty CA store."""
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    return context


def download(url: str, dest: Path, limit: int) -> None:
    """Download only a bounded public response, without sending credentials."""
    req = Request(url, headers={"User-Agent": "long-running-agent-harness/1.0"})
    with urlopen(req, timeout=90, context=trusted_tls_context()) as response, dest.open("wb") as f:
        received = 0
        while chunk := response.read(64 * 1024):
            received += len(chunk)
            if received > limit:
                raise ValueError(f"Download exceeds the {limit}-byte limit")
            f.write(chunk)


def download_artifact(label: str, url: str, dest: Path, limit: int) -> None:
    try:
        download(url, dest, limit)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{label}: {exc}") from exc


def resolve_revision(ref: str, tmp: Path) -> str:
    """Resolve the default branch once; keep explicit commit requests exact."""
    if re.fullmatch(COMMIT_PATTERN, ref):
        return ref
    metadata = tmp / "commit.json"
    download_artifact("GitLab commit lookup", f"{API}/repository/commits/{quote(ref, safe='')}",
                      metadata, 256 * 1024)
    payload = json.loads(metadata.read_text(encoding="utf-8"))
    revision = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(revision, str) or not re.fullmatch(COMMIT_PATTERN, revision):
        raise ValueError("GitLab commit lookup returned no full commit SHA")
    return revision


def git_command(repo: Path, *args: str, timeout: int = 300) -> str:
    """Run non-interactive Git over verified HTTPS (no access token required)."""
    env = os.environ.copy()
    env.pop("GIT_SSL_NO_VERIFY", None)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="", GIT_LFS_SKIP_SMUDGE="1")
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "-c", "credential.helper=", "-c", "core.askPass=",
             "-c", "http.sslVerify=true", *args],
            env=env, capture_output=True, text=True, timeout=timeout, check=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or f"exit status {exc.returncode}"
        raise ValueError(f"Git {args[0]} failed: {detail}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"Git {args[0]} timed out after {timeout} seconds") from exc
    return result.stdout.strip()


def git_sources(tmp: Path, ref: str) -> tuple[dict[str, bytes], bytes, str]:
    """Fallback independent of the archive API, using a shallow sparse fetch."""
    repo = tmp / "checkout"
    repo.mkdir()
    git_command(repo, "init", "--quiet")
    git_command(repo, "remote", "add", "origin", REPOSITORY + ".git")
    git_command(repo, "config", "remote.origin.promisor", "true")
    git_command(repo, "config", "remote.origin.partialclonefilter", "blob:none")
    git_command(repo, "config", "core.autocrlf", "false")
    target = "refs/heads/main" if ref == DEFAULT_REVISION else ref
    print(f"Fetching Handbook via Git ({ref[:12]}); this may take a few minutes...", flush=True)
    git_command(repo, "fetch", "--depth=1", "--no-tags", "--filter=blob:none", "origin", target)
    revision = git_command(repo, "rev-parse", "FETCH_HEAD")
    if not re.fullmatch(COMMIT_PATTERN, revision) or (ref != DEFAULT_REVISION and revision != ref):
        raise ValueError("Git fetch did not return the requested commit")
    git_command(repo, "sparse-checkout", "set", "--no-cone", "/LICENSE", f"/{SCOPE}/**/*.md")
    git_command(repo, "checkout", "--detach", revision)
    scope = repo / SCOPE
    license_file = repo / "LICENSE"
    if not scope.is_dir() or scope.resolve() != repo.resolve() / SCOPE:
        raise ValueError(f"GitLab snapshot has no expected directory: {SCOPE}")
    if not license_file.is_file() or license_file.is_symlink() or license_file.stat().st_size > 64 * 1024:
        raise ValueError("GitLab snapshot has no eligible repository LICENSE")
    files = {}
    for path in scope.rglob("*.md"):
        if (path.is_file() and not path.is_symlink()
                and path.resolve().is_relative_to(scope.resolve()) and path.stat().st_size <= MAX_SOURCE_BYTES):
            files[path.relative_to(repo).as_posix()] = path.read_bytes()
    if not files:
        raise ValueError("No eligible Markdown sources found in Git checkout")
    return files, license_file.read_bytes(), revision


def online_sources(tmp: Path, ref: str) -> tuple[dict[str, bytes], bytes, str]:
    """Prefer a bounded archive; use Git if the public API is unavailable."""
    selected_ref = ref
    try:
        revision = resolve_revision(ref, tmp)
        selected_ref = revision  # any fallback must use exactly this snapshot
        archive = tmp / "source.tar.gz"
        license_file = tmp / "LICENSE"
        query = urlencode({"sha": revision, "path": SCOPE, "include_lfs_blobs": "false"})
        print(f"Downloading public Handbook snapshot {revision}...", flush=True)
        download_artifact("GitLab scoped archive", f"{API}/repository/archive.tar.gz?{query}",
                          archive, MAX_ARCHIVE_BYTES)
        download_artifact("GitLab LICENSE", f"{API}/repository/files/LICENSE/raw?{urlencode({'ref': revision})}",
                          license_file, 64 * 1024)
        return archive_sources(archive, revision), license_file.read_bytes(), revision
    except (OSError, ValueError, tarfile.TarError) as exc:
        print(f"Public archive import unavailable: {exc}. Trying Git instead.", flush=True)
        try:
            return git_sources(tmp, selected_ref)
        except (OSError, ValueError) as fallback_exc:
            raise ValueError(f"Archive route failed ({exc}); Git route failed ({fallback_exc})") from fallback_exc


def normalized_markdown(raw: str, path: str) -> tuple[str, str]:
    """Omit front matter, comments, fenced code and oversized tokens.

    Preserve the words of the remaining public text rather than generating
    new factual statements. Source markdown formatting is simplified.
    """
    raw = raw.replace("\r\n", "\n")
    title = ""
    if raw.startswith("---\n"):
        front = re.match(r"\A---\n(.*?)\n---\s*\n", raw, re.S)
        if front:
            match = re.search(r"^title:\s*(.+)$", front[1], re.M)
            if match:
                title = match[1].strip().strip('"\'')
            raw = raw[front.end():]
    if not title:
        heading = re.search(r"^#\s+(.+)$", raw, re.M)
        source = PurePosixPath(path)
        fallback = source.parent.name if source.stem == "_index" else source.stem
        title = heading[1].strip() if heading else fallback.replace("-", " ")
    raw = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
    lines = []
    fence = None
    for line in raw.splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            symbol = marker[1][0]
            if fence is None:
                fence = symbol
            elif symbol == fence:
                fence = None
            continue
        if fence is None:
            lines.append(line)
    text = "\n".join(lines)
    # Image references are not useful for a text-only report generator.
    text = re.sub(r"!\[[^\]]*\]\([^\n)]*\)", "", text)
    text = re.sub(r"\S{501,}", "[oversized token omitted]", text)
    return title[:180], text.strip()


def split_chunks(text: str, max_words: int = MAX_WORDS, max_chars: int = MAX_CHARS) -> list[str]:
    """Split into deterministic, nonoverlapping excerpts with bounded context."""
    chunks: list[str] = []
    words: list[str] = []
    chars = 0
    for word in text.split():
        if len(word) > max_chars:
            word = "[oversized token omitted]"
        added = len(word) + bool(words)
        if words and (len(words) >= max_words or chars + added > max_chars):
            chunks.append(" ".join(words))
            words, chars = [], 0
        chars += len(word) + bool(words)
        words.append(word)
    if words:
        chunks.append(" ".join(words))
    return chunks


def archive_sources(archive: Path, revision: str) -> dict[str, bytes]:
    """Read regular Markdown members only. Never extract archive paths."""
    files: dict[str, bytes] = {}
    roots: set[str] = set()
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or not name.parts:
                raise ValueError("Unsafe path in source archive")
            roots.add(name.parts[0])
            if not member.isfile() or name.suffix.lower() != ".md" or member.size > MAX_SOURCE_BYTES:
                continue
            if len(name.parts) < 2:
                continue
            relative = "/".join(name.parts[1:])
            if relative.startswith(SCOPE + "/"):
                path = relative
            elif relative.startswith("infrastructure-platforms/"):
                path = SCOPE + "/" + relative.split("/", 1)[1]
            elif relative.startswith("content/"):
                continue  # never import a different Handbook section
            elif "infrastructure-platforms" in name.parts[0]:
                # GitLab's path-limited archive may use paths relative to scope.
                path = SCOPE + "/" + relative
            else:
                continue
            if path in files:
                raise ValueError(f"Duplicate source path: {path}")
            fileobj = tar.extractfile(member)
            if fileobj is not None:
                files[path] = fileobj.read()
    if len(roots) != 1 or revision not in next(iter(roots), ""):
        raise ValueError("Source archive root does not match the pinned commit")
    if not files:
        raise ValueError("No eligible Markdown sources found in the archive")
    return files


def build_corpus(files: dict[str, bytes], license_bytes: bytes, revision: str,
                 output: Path, max_sources: int) -> dict:
    """Select public infrastructure pages and materialize an atomic snapshot."""
    license_text = license_bytes.decode("utf-8")
    if "permission is hereby granted" not in license_text.lower() or "copyright" not in license_text.lower():
        raise ValueError("The upstream license is not the expected MIT-style notice; review it before importing")
    if output.exists():
        raise ValueError(f"Output already exists: {output}. Use a fresh directory.")
    candidates = []
    for path, raw in files.items():
        if not path.startswith(SCOPE + "/"):
            continue
        try:
            title, body = normalized_markdown(raw.decode("utf-8"), path)
        except UnicodeDecodeError:
            continue
        if len(body.split()) < 50:  # skip redirect stubs and near-empty pages
            continue
        label = f"{path.removeprefix(SCOPE)} {title}".lower().replace(" ", "-")
        rank = sum(1 for term in TOPICS if term in label)
        candidates.append((-rank, path, title, raw, body))
    candidates.sort(key=lambda item: (item[0], item[1]))
    chosen = candidates[:max_sources]
    if not chosen:
        raise ValueError("No substantive public infrastructure pages found")
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="gitlab-corpus-", dir=output.parent))
    try:
        docs_dir = staging / "docs"
        docs_dir.mkdir()
        (staging / "LICENSE").write_bytes(license_bytes)
        sources = []
        documents = []
        for _, path, title, raw, body in chosen:
            source_url = f"{REPOSITORY}/-/blob/{revision}/{quote(path, safe='/')}"
            chunks = split_chunks(body)
            sources.append({"path": path, "title": title, "url": source_url,
                            "source_sha256": sha256(raw), "normalized_words": len(body.split()),
                            "chunk_count": len(chunks)})
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:55] or "document"
            identity = sha256(path.encode())[:12]
            for number, chunk in enumerate(chunks, 1):
                doc_id = f"gitlab-{slug}-{identity}-p{number:04d}.md"
                content = (f"# {title}\n\nSource: {source_url}\n"
                           f"Public Handbook excerpt {number} of {len(chunks)}. Snapshot: {revision}.\n\n"
                           f"{chunk}\n")
                data = content.encode("utf-8")
                (docs_dir / doc_id).write_bytes(data)
                documents.append({"doc_id": doc_id, "sha256": sha256(data), "words": len(content.split()),
                                  "body_words": len(chunk.split()), "body_chars": len(chunk),
                                  "source_path": path, "source_url": source_url, "chunk_index": number})
        manifest = {"schema_version": 1, "repository": REPOSITORY, "revision": revision,
                    "scope": SCOPE, "license": {"file": "LICENSE", "sha256": sha256(license_bytes),
                    "url": f"{REPOSITORY}/-/blob/{revision}/LICENSE"},
                    "selection": {"max_sources": max_sources, "eligible_sources": len(candidates),
                                  "max_body_words": MAX_WORDS, "max_body_chars": MAX_CHARS,
                                  "method": "topic matches in relative path and title, then path order"},
                    "source_count": len(sources), "chunk_count": len(documents),
                    "body_word_count": sum(d["body_words"] for d in documents),
                    "sources": sources, "documents": sorted(documents, key=lambda d: d["doc_id"])}
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staging.rename(output)
        return manifest
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default=DEFAULT_REVISION, help="full commit SHA, or main (resolved once and recorded)")
    parser.add_argument("--max-sources", type=int, default=DEFAULT_MAX_SOURCES)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--archive", type=Path, help="use a previously downloaded official .tar.gz archive")
    parser.add_argument("--license-file", type=Path, help="exact LICENSE from that same commit (with --archive)")
    args = parser.parse_args()
    if args.revision != DEFAULT_REVISION and not re.fullmatch(COMMIT_PATTERN, args.revision):
        parser.error("--revision must be main or a full lowercase 40-character commit SHA")
    if not 1 <= args.max_sources <= 200:
        parser.error("--max-sources must be between 1 and 200")
    if bool(args.archive) != bool(args.license_file):
        parser.error("--archive and --license-file must be supplied together")
    if args.archive and args.revision == DEFAULT_REVISION:
        parser.error("Offline import requires --revision with the exact full commit SHA")
    if args.output_dir.exists():
        parser.error(f"Output already exists: {args.output_dir}. Use a fresh directory.")
    try:
        with tempfile.TemporaryDirectory(prefix="gitlab-handbook-") as temp:
            tmp = Path(temp)
            if args.archive:
                revision = args.revision
                files = archive_sources(args.archive, revision)
                license_bytes = args.license_file.read_bytes()
            else:
                files, license_bytes, revision = online_sources(tmp, args.revision)
            manifest = build_corpus(files, license_bytes, revision, args.output_dir, args.max_sources)
    except (OSError, ValueError, tarfile.TarError) as exc:
        sys.exit(f"GitLab corpus import failed: {exc}. No partial corpus was published.")
    print(f"Prepared {manifest['source_count']} source pages, {manifest['chunk_count']} chunks, "
          f"{manifest['body_word_count']:,} body words in {args.output_dir}")
    print(f"Revision: {manifest['revision']}")
    print(f"Manifest: {args.output_dir / 'manifest.json'}")


if __name__ == "__main__":
    main()
