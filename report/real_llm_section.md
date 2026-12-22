## 4. Real-model run (reported separately from the simulator)

`python scripts/real_llm_demo.py` runs the agent against the Anthropic API
(`HARNESS_LLM=anthropic`, model `claude-opus-5-5`, effort `low`, SDK retries
disabled so every physical call goes through the harness retry policy). Two
jobs with `require_approval=true`: the first draft is rejected with feedback,
the revision is approved and published. The second job is the same, but the
worker is killed while the `draft` request is in flight and restarted.

{{real_llm_tables}}

The two jobs ran on separate stacks a few minutes apart, with the same model
and settings; the time shown is that of the first. The call lost in the crash
is counted, but its tokens and cost are unknown to the harness and are not
included.
