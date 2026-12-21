"""Bounded recovery for read-only visual checks. Never resubmit a render."""
from __future__ import annotations

from copy import copy

from little_crew.agent.llm import LLMError


def review_call(client, prompt, image, *, trace=None, detail=False, **options):
    """One attempt plus one short, non-reasoning retry for timeout, transient network loss or empty content."""
    for attempt in range(1 if detail else 2):
        local = copy(client) if hasattr(client, 'timeout_s') else client
        if local is not client:
            local.max_retries = 0
            local.timeout_s = min(client.timeout_s, 60 if attempt or detail else 90)
        if local is not client and (attempt or detail):
            local.model_parameters = {**getattr(client, "model_parameters", {}),
                                      "reasoningEffort": "none", "maxTokens": options["max_tokens"]}
        try:
            reply = local.chat_image(prompt, image, **options)
            content = reply if isinstance(reply, str) else getattr(reply, "text", "")
            if isinstance(content, str) and content.strip():
                return content
            reason = "empty"
        except (TimeoutError, LLMError) as exc:
            if isinstance(exc, LLMError) and exc.kind == "network":
                if not exc.retryable:
                    raise
                reason = "network"
            else:
                if isinstance(exc, LLMError) and exc.kind not in ("timeout", "no-content", "empty-output"):
                    raise
                reason = "timeout" if isinstance(exc, TimeoutError) or exc.kind == "timeout" else "empty"
        if trace is not None:
            trace.append({"reason": reason, "retried": not detail and not attempt})
        if detail or attempt:
            raise LLMError(reason, "视觉核验没有返回可用内容", retryable=False)
