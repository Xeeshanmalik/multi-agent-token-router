"""`doctor --bench`: measure local throughput and classifier latency, probe `reasoning_effort`."""

import time

from pydantic import BaseModel

from agentstack.backends.base import BackendBase
from agentstack.contracts import ClassifierOutput
from agentstack.llm.local_client import LocalClient, ReasoningMapper, probe_reasoning

SAMPLE_TASK = "Add a docstring to the parse_config function in src/app/config.py."
THROUGHPUT_PROMPT = "Write a short paragraph about version control."


class BenchResult(BaseModel):
    """Measurements for one backend and model."""

    tok_s: float
    classifier_latency_s: float
    reasoning_mapping: str | None


def run_bench(backend: BackendBase, alternatives: dict[str, ReasoningMapper]) -> BenchResult:
    """Benchmark a healthy backend.

    `tok_s` is end-to-end (prefill included) completion tokens per second at `low` effort.
    The classifier latency is one strict-schema call at effort `off`. `alternatives` are
    candidate reasoning mappings, with the backend's own tried first.
    """
    client = LocalClient(backend.endpoint(), backend.model_id(), backend.reasoning_params)
    try:
        started = time.monotonic()
        result = client.chat(
            [{"role": "user", "content": THROUGHPUT_PROMPT}], effort="low", max_tokens=256
        )
        usage = result.usage
        tokens = usage.completion_tokens if usage else len(result.text.split())
        tok_s = tokens / max(time.monotonic() - started, 1e-6)
        started = time.monotonic()
        client.chat_json(
            [{"role": "user", "content": f"Classify this task: {SAMPLE_TASK}"}],
            ClassifierOutput,
            effort="off",
        )
        latency = time.monotonic() - started
    finally:
        client.close()
    candidates = {"backend": backend.reasoning_params, **alternatives}
    mapping = probe_reasoning(backend.endpoint(), backend.model_id(), candidates)
    return BenchResult(tok_s=tok_s, classifier_latency_s=latency, reasoning_mapping=mapping)
