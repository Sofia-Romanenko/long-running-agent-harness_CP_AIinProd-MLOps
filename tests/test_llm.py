"""Token budget checks that do not need a real provider or network access."""
import asyncio

import pytest

from harness.llm import SimLLM, bounded_output_tokens
from harness.models import PermanentError


def test_output_limit_is_clamped_to_remaining_budget():
    assert bounded_output_tokens("abcd", "efgh", requested=20, remaining=5) == 3
    assert bounded_output_tokens("abcd", "efgh", requested=2, remaining=5) == 2


def test_call_is_rejected_if_prompt_leaves_no_output_budget():
    with pytest.raises(PermanentError, match="token budget exhausted"):
        bounded_output_tokens("abcd", "efgh", requested=20, remaining=2)


def test_simulator_obeys_output_limit_and_reports_usage():
    response = asyncio.run(SimLLM().complete(system="abcd", prompt="efgh", max_tokens=3,
                           step="draft", sim_output="x" * 100, latency_s=0))
    assert response.input_tokens == 2 and response.output_tokens == 3
    assert len(response.text) == 12
