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

**Measurement status:** the extended corpus and experiment protocol are
prepared; the new provider-backed measurement has not yet been performed.
The earlier real-model and simulated measurements are unchanged. A single
additional run illustrates the workflow, not a statistically robust comparison
of model quality, latency or cost.
