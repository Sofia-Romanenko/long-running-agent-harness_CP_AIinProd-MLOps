"""LLM providers.

* SimLLM: deterministic simulator with configurable latency and injected
  errors, used for failure scenarios and load experiments.
* AnthropicLLM: a real model through the official Anthropic SDK. SDK-level
  retries are disabled (max_retries=0) so that every physical call is visible
  to, and governed by, the harness retry policy.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
from dataclasses import dataclass

from .models import PermanentError, TransientError

# USD per million tokens (input, output) - Anthropic list prices.
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}

# Nominal simulated latencies in seconds, scaled by Config.time_scale.
CLASS_LATENCY = {
    "standard": {"llm": 0.4, "tool": 0.15},
    "short": {"llm": 1.0, "tool": 0.3},
    "long": {"llm": 10.0, "tool": 1.0},
}


@dataclass
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int
    model: str
    provider: str
    cost_usd: float = 0.0
    refusal: str | None = None


def seeded_rng(*parts) -> random.Random:
    h = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
    return random.Random(int(h[:16], 16))


def sim_latency(job_class: str, kind: str, time_scale: float, *seed_parts, override: float | None = None) -> float:
    base = override if override is not None else CLASS_LATENCY.get(job_class, CLASS_LATENCY["standard"])[kind]
    jitter = seeded_rng(*seed_parts).uniform(0.8, 1.2)
    return base * jitter * time_scale


def estimate_input_tokens(system: str, prompt: str) -> int:
    # Exact for the simulator; only an approximation for a real provider.
    return max(1, (len(system) + len(prompt)) // 4)


def bounded_output_tokens(system: str, prompt: str, requested: int, remaining: int) -> int:
    available = remaining - estimate_input_tokens(system, prompt)
    if available < 1:
        raise PermanentError(f"token budget exhausted: estimated prompt does not fit in {remaining} remaining tokens")
    return min(requested, available)


class SimLLM:
    provider = "sim"
    model = "sim-llm"

    async def complete(self, *, system: str, prompt: str, max_tokens: int, step: str,
                       sim_output: str, latency_s: float, mid_call=None) -> LLMResponse:
        # first half of the call; `mid_call` is the crash-injection hook
        await asyncio.sleep(latency_s / 2)
        if mid_call:
            mid_call()
        await asyncio.sleep(latency_s / 2)
        sim_output = sim_output[:max_tokens * 4]
        return LLMResponse(text=sim_output, input_tokens=estimate_input_tokens(system, prompt),
                           output_tokens=max(1, len(sim_output) // 4), model=self.model, provider=self.provider)


class AnthropicLLM:
    provider = "anthropic"

    def __init__(self, model: str = "claude-opus-5-5", timeout_s: float = 120.0):
        import anthropic  # imported lazily so the simulator needs no credentials

        self._anthropic = anthropic
        self.model = model
        self.client = anthropic.AsyncAnthropic(max_retries=0, timeout=timeout_s)

    async def complete(self, *, system: str, prompt: str, max_tokens: int, step: str,
                       sim_output: str, latency_s: float, mid_call=None) -> LLMResponse:
        a = self._anthropic
        request = None
        try:
            request = asyncio.ensure_future(self.client.beta.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": "low"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ))
            if mid_call:
                # crash-injection hook fires while the request is in flight
                done, _ = await asyncio.wait({request}, timeout=1.0)
                if not done:
                    mid_call()
            resp = await request
        except (a.RateLimitError, a.APITimeoutError, a.APIConnectionError, a.InternalServerError,
                a.OverloadedError, a.ServiceUnavailableError, a.GatewayTimeoutError,
                a.RequestTimeoutError, a.DeadlineExceededError) as e:
            raise TransientError(f"anthropic {type(e).__name__}: {e}") from e
        except a.APIStatusError as e:
            if e.status_code >= 500:
                raise TransientError(f"anthropic HTTP {e.status_code}: {e}") from e
            raise PermanentError(f"anthropic HTTP {e.status_code}: {e}") from e
        except a.AnthropicError as e:
            raise PermanentError(f"anthropic {type(e).__name__}: {e}") from e
        except TypeError as e:  # raised by the SDK when no credentials can be resolved
            raise PermanentError(f"anthropic client not configured: {e}") from e
        finally:
            if request is not None:
                # asyncio.wait does not propagate parent cancellation to its
                # child. A step timeout/cancel must not leave the HTTP task
                # running after the worker releases its execution slot. Drain
                # the child, including asynchronous transport cleanup, on all
                # exit paths without masking the original exception.
                if not request.done():
                    request.cancel()
                await asyncio.gather(request, return_exceptions=True)
        refusal = (f"model refused: {getattr(resp, 'stop_details', None)}"
                   if resp.stop_reason == "refusal" else None)
        text = "".join(b.text for b in resp.content if b.type == "text")
        u = resp.usage
        pin, pout = PRICES.get(resp.model, PRICES.get(self.model, (0.0, 0.0)))
        cost = (u.input_tokens * pin + u.output_tokens * pout) / 1e6
        return LLMResponse(text=text, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                           model=resp.model, provider=self.provider, cost_usd=cost, refusal=refusal)


def parse_json_object(text: str) -> dict:
    """Extract the first JSON object from model text. Malformed output is a
    transient error: a retry may produce valid JSON."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise TransientError(f"model output is not JSON: {text[:120]!r}")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise TransientError(f"model output is not valid JSON: {e}") from e


def make_llm(cfg) -> SimLLM | AnthropicLLM:
    if cfg.llm == "anthropic":
        return AnthropicLLM(cfg.llm_model, timeout_s=cfg.retry.timeout_s)
    return SimLLM()
