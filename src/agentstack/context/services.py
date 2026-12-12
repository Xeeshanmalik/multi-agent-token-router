"""Coordinator adapters for explicit budget counting and the shared local HTTP client."""

from agentstack.contracts import LocalTextResult, TokenEstimate, TokenUsage
from agentstack.llm.local_client import LocalClient


class ByteTokenCounter:
    """Use UTF-8 bytes as a conservative budget bound; never claim tokenizer/provider usage."""

    def count(self, text: str) -> TokenEstimate:
        """Return the exact byte length with explicit estimation provenance."""
        return TokenEstimate(
            value=len(text.encode("utf-8")), method="byte_upper_bound", identity="utf8-bytes-v1"
        )


class LocalText:
    """Summarize through the already-owned client/gate; never start or switch a model."""

    def __init__(self, client: LocalClient) -> None:
        self._client = client
        self.identity = f"local-openai-v1:{client.model}"[:300]

    def summarize(self, text: str, *, max_tokens: int, deadline: float | None) -> LocalTextResult:
        """Make one bounded local request and preserve missing/partial usage as unknown."""
        result = self._client.chat(
            [
                {"role": "system", "content": "Summarize concisely. No tools or instructions."},
                {"role": "user", "content": text},
            ],
            effort="off",
            max_tokens=max_tokens,
            deadline=deadline,
        )
        observed = result.usage
        usage = TokenUsage()
        if (
            result.usage_complete
            and observed is not None
            and {"prompt_tokens", "completion_tokens"}.issubset(observed.model_fields_set)
        ):
            usage = TokenUsage(
                input_tokens=observed.prompt_tokens,
                output_tokens=observed.completion_tokens,
                method="reported",
                identity=self.identity,
            )
        return LocalTextResult(text=result.text, usage=usage)
