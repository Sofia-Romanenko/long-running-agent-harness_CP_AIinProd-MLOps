## 4. Real-model run (reported separately from the simulator)

The reproduced experiment uses the Anthropic API
(`HARNESS_LLM=anthropic`, model `claude-opus-5-5`, effort `low`,
SDK retries disabled so every physical call goes through the harness
retry policy). It ran two jobs requiring external approval:
the initial draft was rejected with feedback, the revision was approved,
and the report was published. In the second job, the worker was also
terminated during the first draft request and restarted. The approval
events are scripted reviewer actions for reproducibility.

Reproduction command (requires locally configured credentials; provider
charges apply):

```bash
python scripts/real_llm_demo.py --model claude-opus-5-5 --output-dir var/reproduced
```

{{real_llm_tables}}

Both jobs succeeded under revision `0c769f4` on macOS. In both runs,
the model chose an additional retrieval round before requesting approval;
eleven steps committed. The normal run took 49.08 s and used eight LLM
calls. The crash run took 47.75 s and started nine calls, one of which
was lost and repeated (draft attempt 1 marked lost, attempt 2 committed).
The earlier extract result was not repeated. The publication service
registered exactly two publications for the two jobs with no duplicates.

The recorded input/output counts are 8,980 / 5,403 tokens for the normal
job and 8,830 / 5,000 for the crash job. The harness estimates $0.14398
and $0.13532 respectively for the recorded usage ($0.27930 combined).
The lost request has unknown provider-side usage: its local zero-token
record is not evidence that no tokens were consumed or billed. These
values use the configured price schedule, not a provider invoice.

The crash run happened to finish faster than the normal run; with one run
per condition and variable model outputs and network latency, this is not
evidence that a crash improves performance or reduces cost. The experiment
demonstrates recovery and idempotent publication with a real provider,
not a statistically robust performance comparison.

### Supplementary experiment: expanded document corpus

The original six Markdown documents (417 words) remain unchanged in
`data/docs/`. The optional `data/docs_extended/` fixture contains 30
documents (6,269 words): the byte-identical originals plus 24 labelled
synthetic documents about the same operations scenario. Each new document
contains 200–500 words. The extension adds detail on the existing incidents,
capacity, controls and risks without claiming new observed production results.

Use the following commands to inspect the corpus and run one additional
provider-backed job, preserving the historical results:

```bash
python scripts/real_llm_demo.py --corpus extended --inspect-corpus
python scripts/real_llm_demo.py --corpus extended --skip-crash --output-dir var/extended_corpus
```

The preview requires no API key. The second command requires locally
configured Anthropic credentials and incurs provider charges. It keeps the
default four documents per retrieval, maximum two retrieval rounds, 12-step
budget and 40,000 confirmed-token budget. It records file hashes, the retrieved
document IDs, model decisions, published report, completion time, confirmed
input/output tokens, estimated cost and publication statistics. A separate
run with `--docs-per-retrieval 6` may explore a larger prompt, but changes the
retrieval configuration as well as the candidate collection.

#### Observed result

One additional job completed successfully with the real Anthropic model on
revision `2648a25` using the extended collection. The initial draft was
rejected, the revision was approved, and exactly one logical publication was
registered. The model chose to request approval after its first retrieval
round rather than use the optional second round.

| Metric | Baseline normal (6 documents) | Extended normal (30 documents) |
|---|---:|---:|
| Status | SUCCEEDED | SUCCEEDED |
| Retrieval rounds | 2 | 1 |
| Distinct retrieved documents | 6 | 4 |
| Committed steps | 11 | 7 |
| LLM calls | 8 | 5 |
| Uncommitted LLM calls | 0 | 0 |
| Completion time (s) | 49.08 | 41.16 |
| Input tokens | 8,980 | 7,840 |
| Output tokens | 5,403 | 4,466 |
| Total confirmed tokens | 14,383 | 12,306 |
| Estimated recorded cost (USD) | 0.14398 | 0.12068 |

The larger pool contains 15.0 times as many words, but the model retrieved
four documents instead of six because it chose one rather than two rounds.
The extended run used fewer calls and tokens and finished sooner; with one
normal job per condition, different model decisions and variable provider
latency, this is **not** evidence that increasing the corpus improves latency,
cost, retrieval quality or report quality. The job remained within the step
and confirmed token budgets.

The selected documents were `25-incident-severity-guide.md`,
`07-incident-timeline.md`, `08-dispatch-migration-controls.md`, and
`22-cloud-spend-review.md`. The approved report included incident findings,
remediation actions and a Q4 risks section. It flagged an apparent difference
between the migration testing and cloud-spend accounts; this is a possible
ambiguity for review, not a proven contradiction (the rehearsal could have
used a smaller dataset). The revised Markdown report has 281 whitespace-
delimited tokens, so the reviewer's request to keep it under 250 words was
not enforced as a hard application constraint.

The JSON export initially failed after publication because the public API
represents document context as IDs rather than objects. The completed job,
confirmed calls, approval history, saved report and publication record were
recovered from the two durable SQLite databases without repeating any paid
calls. The export logic now reads IDs from committed retrieval step outputs,
and a regression test covers both the API and persisted context formats.
For new runs the pre-run metadata is saved in the isolated run directory.
The recovery manifest explicitly identifies metadata reconstructed at export.

Evidence: [recovered raw result](results/extended_corpus/real_llm.json),
[published report](results/extended_corpus/final_report.md), and
[generated measurements](results/extended_corpus/real_llm_tables.md).
The original real-model and simulated measurements were not replaced.


### Generalization experiment: public GitLab Handbook

A third scenario uses the real GitLab Handbook's public infrastructure
documentation instead of the fictional Lumen scenario. The
[source specification](../data/gitlab_corpus/README.md) defines the selection,
normalization and deterministic chunking method. The imported snapshot
`e696ce2ed8feeff912d452ca279377acb6172437` contained 175 eligible source pages;
120 were selected, yielding 530 chunks with 156,904 body words and 164,577
words including source metadata. The complete source and chunk checksums
are retained in the raw result. The earlier fixtures and measurements are
unchanged.

Reproduce the exact input and inspect retrieval without provider calls:

```bash
python scripts/prepare_gitlab_corpus.py --revision e696ce2ed8feeff912d452ca279377acb6172437
python scripts/real_llm_demo.py --corpus gitlab --inspect-corpus
```

Run the additional provider-backed job after configuring Anthropic credentials
(provider charges apply; use a fresh output directory):

```bash
python scripts/real_llm_demo.py --model claude-opus-5-5 --corpus gitlab --skip-crash --output-dir var/gitlab_experiment
```

#### Observed result

On 23 December 2026, the normal job completed successfully on revision
`1294f73`. The real model chose another retrieval because the first draft
did not cover change management. The automated reviewer rejected the next
draft with feedback, the revision was approved, and publication succeeded.
The run used the same maximum of four chunks per retrieval, two retrieval
rounds, 12 steps and 40,000 confirmed tokens.

| Metric | Baseline normal | Extended normal | GitLab normal |
|---|---:|---:|---:|
| Candidate documents / chunks | 6 | 30 | 530 |
| Candidate source pages | 6 | 30 | 120 |
| Corpus words (body for GitLab) | 417 | 6,269 | 156,904 |
| Status | SUCCEEDED | SUCCEEDED | SUCCEEDED |
| Retrieval rounds | 2 | 1 | 2 |
| Distinct retrieved documents / chunks | 6 | 4 | 8 |
| Committed steps | 11 | 7 | 11 |
| LLM calls (uncommitted) | 8 (0) | 5 (0) | 8 (0) |
| Completion time (s) | 49.08 | 41.16 | 75.78 |
| Input tokens | 8,980 | 7,840 | 25,566 |
| Output tokens | 5,403 | 4,466 | 8,307 |
| Total confirmed tokens | 14,383 | 12,306 | 33,873 |
| Estimated recorded cost (USD) | 0.14398 | 0.12068 | 0.26840 |

The GitLab pool has about 25 times as many body words as the extended
synthetic pool, but the model retrieved only eight chunks from seven source
pages; the full corpus was never sent to the model. The real-domain job
committed all eight LLM calls, created exactly one logical publication,
and delivered one notification, with zero duplicate publications.

#### Evidence quality and limitations

The published report distinguishes documented procedures from measured
historical examples, including the 99.95% availability target (not achieved
availability) and the historical Redis capacity-planning case. All six
unique cited page URLs match the retrieved evidence. A manual source check
found two overstatements: the architecture page describes GitLab.com's core
infrastructure as *primarily* hosted in GCP us-east1, not exclusively; the
capacity-planning page identifies holiday data as a suspected explanation
for the missed forecast, not an established cause. The report's wording is
preserved as published rather than edited after the experiment. See the
[evidence review](results/gitlab/evidence_review.md) for precise caveats.

The 350-word reviewer preference is not a hard publication constraint; the
final report contains 348 alphanumeric-bearing whitespace tokens after
omitting Markdown link destinations (365 raw whitespace tokens). The
reviewer is scripted, not an independent human quality evaluator. The
Handbook is not complete incident telemetry and the run cannot establish
that GitLab's procedures are followed or effective.

The three runs show the harness can execute on larger and real-world input,
not that the collection size alone caused a change in cost, time or quality.
The topic, evidence, chunk size and model decisions differ, and there is
one measured normal job per condition. Costs are local estimates based on
confirmed token usage, not provider invoices. No new crash experiment was
performed on the GitLab corpus; the original recovery results remain the
evidence for crash handling.

Evidence: [raw measured result with full provenance](results/gitlab/real_llm.json),
[published report](results/gitlab/final_report.md),
[generated measurements](results/gitlab/real_llm_tables.md) and
[manual evidence review](results/gitlab/evidence_review.md).
