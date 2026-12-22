"""Token budget and provider cancellation checks without network access."""
import asyncio
from types import SimpleNamespace

import pytest

from harness.llm import AnthropicLLM, SimLLM, bounded_output_tokens
from harness.models import PermanentError, TransientError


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


def fake_anthropic(create):
    """Use the production provider adapter with an asynchronous SDK double."""
    llm = AnthropicLLM.__new__(AnthropicLLM)
    llm.model = "claude-opus-5-5"
    error_names = ("RateLimitError", "APITimeoutError", "APIConnectionError", "InternalServerError",
                   "OverloadedError", "ServiceUnavailableError", "GatewayTimeoutError",
                   "RequestTimeoutError", "DeadlineExceededError", "APIStatusError", "AnthropicError")
    llm._anthropic = SimpleNamespace(**{name: type(name, (Exception,), {}) for name in error_names})
    llm.client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    return llm


async def complete(llm, mid_call):
    return await llm.complete(system="system", prompt="prompt", max_tokens=20, step="draft",
                              sim_output="", latency_s=0, mid_call=mid_call)


@pytest.mark.parametrize("mode", ["cancel", "timeout"])
def test_provider_request_is_cancelled_and_drained_during_crash_probe(mode):
    async def scenario():
        started = asyncio.Event()
        cleaned = asyncio.Event()

        async def create(**kwargs):
            started.set()
            try:
                await asyncio.Future()
            finally:
                # The adapter must wait for async transport cleanup as well.
                await asyncio.sleep(0)
                cleaned.set()

        llm = fake_anthropic(create)
        if mode == "cancel":
            parent = asyncio.create_task(complete(llm, lambda: None))
            await started.wait()
            parent.cancel()
            with pytest.raises(asyncio.CancelledError):
                await parent
        else:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(complete(llm, lambda: None), timeout=0.05)
        assert started.is_set()
        assert cleaned.is_set(), "provider task outlived its parent"

    asyncio.run(scenario())


def test_provider_response_still_returns_normally():
    async def create(**kwargs):
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="ok")],
                               usage=SimpleNamespace(input_tokens=6, output_tokens=1), model="claude-opus-5-5")

    def unexpected_hook():
        pytest.fail("crash hook must not run when the request already completed")

    response = asyncio.run(complete(fake_anthropic(create), unexpected_hook))
    assert response.text == "ok" and response.input_tokens == 6 and response.output_tokens == 1


def test_provider_transient_error_is_still_classified():
    async def create(**kwargs):
        raise llm._anthropic.RateLimitError("rate limited")

    llm = fake_anthropic(create)
    with pytest.raises(TransientError, match="rate limited"):
        asyncio.run(complete(llm, lambda: None))


def test_provider_request_is_drained_if_crash_hook_raises():
    async def scenario():
        cleaned = asyncio.Event()

        async def create(**kwargs):
            try:
                await asyncio.Future()
            finally:
                cleaned.set()

        def faulty_hook():
            raise RuntimeError("crash hook failed")

        with pytest.raises(RuntimeError, match="crash hook failed"):
            await complete(fake_anthropic(create), faulty_hook)
        assert cleaned.is_set()

    asyncio.run(scenario())
