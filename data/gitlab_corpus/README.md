# GitLab Handbook corpus (public source)

This is the reproducible source specification for the third corpus. The actual
Markdown excerpts are materialized locally in `var/corpora/gitlab/docs/` by
`scripts/prepare_gitlab_corpus.py`; they are not duplicated in the public project
repository. No credentials or paid service are necessary for the import.

## Source and provenance

- Official repository: <https://gitlab.com/gitlab-com/content-sites/handbook>
- GitLab project ID: `42817607`
- Revision: resolve the public `main` branch to an exact commit on the first
  import; the full SHA is stored in the manifest. The measured run used
  `e696ce2ed8feeff912d452ca279377acb6172437` (see the command below).
- Scope: `content/handbook/engineering/infrastructure-platforms`
- License: the importer retrieves the exact upstream `LICENSE` at the pinned
  commit and preserves its copyright notice beside the local excerpts. The
  Handbook repository uses an MIT-style license; third-party material retains
  any original license. The importer refuses an unexpected license notice.

The source is **real public corporate documentation**, not a generated company
scenario. It describes operational procedures, incident response, production
monitoring, reliability, change management and related infrastructure practices.
It does not constitute a complete incident history or contain confidential
operational telemetry. Public incident issue descriptions are not bulk-copied
into this corpus: the Handbook repository license does not establish a license
for all issue comments or third-party materials.

## Reproducible preparation

From the project directory with the virtual environment activated:

```bash
python scripts/prepare_gitlab_corpus.py --revision e696ce2ed8feeff912d452ca279377acb6172437
python scripts/real_llm_demo.py --corpus gitlab --inspect-corpus
```

The first command resolves the commit and downloads the public, path-limited
archive and license by numeric GitLab project ID. If the public API is
unavailable, it uses a shallow Git fetch and sparse checkout of the Markdown
files and license (Git must be installed; this may take a few minutes). Once
a commit is resolved, both routes use that exact SHA. HTTPS verification
remains enabled; the importer supplements Python's default trusted CA store
with the pinned `certifi` bundle, including on macOS installations where
Python's own certificate store is empty. It chooses up to 120 substantive
Markdown pages, preferring
reliability-related terms in relative paths and titles, with deterministic
path ordering as a tie-breaker. Empty pages and redirect stubs are excluded.
It removes front matter, HTML comments, fenced code blocks and image references,
simplifies whitespace, and splits the remaining text into nonoverlapping excerpts
of at most 350 body words and 2,800 body characters. Oversized tokens are marked
as omitted. Every excerpt includes the title, pinned source URL and revision.

The generated `manifest.json` records actual source and chunk counts, source
file hashes, excerpt hashes, selection parameters and the upstream license
hash. The demo validates the generated chunk files against the manifest before
making any API calls. The measured snapshot contains 175 eligible pages; the fixed selection
limit retains 120, yielding 530 chunks and 156,904 body words (164,577 words
including the source headers). A fresh import of another commit may differ.
The [published experiment result](../../report/results/gitlab/real_llm.json)
retains all source and chunk hashes and the exact selection parameters.

To inspect an already downloaded official archive without network access, pass
`--archive path/to/handbook.tar.gz --license-file path/to/LICENSE
--revision <full-sha>` using the exact commit recorded in the manifest. The importer reads archive members without extracting
arbitrary paths. It refuses to overwrite an existing output directory.

The original six- and thirty-document fixtures remain unchanged.

## Additional real-model experiment

```bash
python scripts/real_llm_demo.py --model claude-opus-5-5 --corpus gitlab \
  --skip-crash --output-dir var/gitlab_experiment
```

The model is asked to assess publicly documented production reliability and
incident response practices, identify risks and evidence limitations, and cite
source URLs. Each retrieval still returns up to four excerpts, with at most
two retrieval rounds and the existing step/token limits. The demo records
actual retrieved source locations, model calls, confirmed tokens, publication
statistics and the approved report. A different domain and source corpus mean
that this run is a generalization demonstration, not a controlled comparison
of performance with the fictional Lumen corpus.

Official API reference: <https://docs.gitlab.com/api/repositories/#retrieve-file-archive-from-a-repository>
