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

### Proposed generalization experiment: public GitLab Handbook

A third scenario is prepared using a pinned snapshot of the real GitLab
Handbook's public infrastructure documentation. The [source specification](../data/gitlab_corpus/README.md)
defines an importer selecting up to 120 substantive Markdown source pages,
normalizing and splitting them into excerpts of at most 350 body words and
2,800 body characters. File hashes, the exact upstream license, pinned source
URLs and actual counts are recorded in a local manifest. The earlier Lumen
fixtures and measurements remain unchanged.

```bash
python scripts/prepare_gitlab_corpus.py
python scripts/real_llm_demo.py --corpus gitlab --inspect-corpus
python scripts/real_llm_demo.py --corpus gitlab --skip-crash --output-dir var/gitlab_experiment
```

The GitLab topic concerns documented production reliability, incident response,
monitoring, capacity planning and change management. The report should
distinguish documented procedures from measured outcomes and cite the source
URLs. The Handbook is not a complete incident event dataset. Because the topic
and domain change, the additional job would demonstrate that the harness works
with real corporate documents, not provide a controlled latency or quality
comparison. No imported corpus size, provider result, or quality outcome is
claimed until the import and actual provider-backed run have completed.
