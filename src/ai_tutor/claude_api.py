"""The ONE place that talks to the model provider (docs/adr/0005: the Claude API, directly).

Interface used by api_agent.py, and the only thing another provider would have to offer:

    model = ClaudeModel(api_key)
    reply = model.stream(model=..., system=..., messages=[{"role", "content"}], effort=..., search_uses=0)
    for event in reply: ...      # ("text", str) | ("gap",) | ("cite", title, url) | ("source", title, url)
                                 # | ("usage", {...}) | ("stop", str)      cite = used in the reply, source = found
    reply.close()                # cancels the request (may be called from another thread)

Failures are raised as ModelError with a message that can be shown to the user. Nothing from the provider's error text,
and nothing of the conversation, goes into that message or into a log.

No retries (max_retries=0): a retry of a long reply could be billed twice.
"""
from __future__ import annotations

import logging
import os

API_URL = "https://api.anthropic.com"       # fixed: ANTHROPIC_BASE_URL must not redirect the conversation elsewhere
MODEL_IDS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-6"}
DEFAULT_MODEL = "haiku"
# what the page's "default" effort means here. The API's own default is "medium"; a spoken reply of one to three
# sentences is the case the documentation recommends "low" for.
DEFAULT_EFFORT = "low"
EFFORTS = ("low", "medium", "high")         # both models accept these (and xhigh / max, which the page does not offer)
MAX_TOKENS = 4000                           # includes thinking; a spoken reply is far below it
# the basic search tool: it works on both models without programmatic tool calling
SEARCH_TOOL = "web_search_20250305"

# USD per million tokens: input, output, 5-minute cache write, cache read.
# Source: platform.claude.com/docs/en/about-claude/pricing, read 2026-12-31. The log's cost is an estimate from this.
PRICES = {"haiku": (0.10, 0.50, 0.125, 0.01), "sonnet": (2.00, 10.00, 2.50, 0.10)}
HAIKU_LONG_PROMPT = 100_000                 # above this many prompt tokens Haiku costs five times as much
SEARCH_PRICE = 0.01                         # USD per web search

USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "searches")


def cost_usd(model_key: str, usage: dict) -> float:
    price_in, price_out, price_write, price_read = PRICES[model_key]
    fresh, out, read, write, searches = (usage.get(k) or 0 for k in USAGE_KEYS)
    factor = 5 if model_key == "haiku" and fresh + read + write > HAIKU_LONG_PROMPT else 1
    tokens = fresh * price_in + out * price_out + write * price_write + read * price_read
    return factor * tokens / 1e6 + searches * SEARCH_PRICE


class ModelError(Exception):
    """`kind` is a short word for the log, `message` is for the user."""

    def __init__(self, kind: str, message: str, sent: bool = True):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.sent = sent            # False = the request never reached the API, so nothing was billed


def _usage(u) -> dict:
    out = {}
    for key in USAGE_KEYS[:4]:
        v = getattr(u, key, None)
        if isinstance(v, int):
            out[key] = v
    n = getattr(getattr(u, "server_tool_use", None), "web_search_requests", None)
    if isinstance(n, int):
        out["searches"] = n
    return out


def describe_error(e: Exception) -> ModelError:
    """An exception of the SDK -> what to tell the user. Matching is on class, status and error type; the provider's
    message is only searched for two billing phrases, never shown or logged."""
    import anthropic
    import httpx2

    # also timeouts; TransportError = the connection broke while the reply was streaming
    if isinstance(e, (anthropic.APIConnectionError, httpx2.TransportError)):
        timeout = isinstance(e, (anthropic.APITimeoutError, httpx2.TimeoutException))
        return ModelError("timeout" if timeout else "connection",
                          "Claude did not answer in time. Try again in a moment." if timeout else
                          "I can't reach Claude. Check the computer's internet connection and try again.")
    if not isinstance(e, anthropic.APIStatusError):
        return ModelError(type(e).__name__, "Something went wrong while asking Claude. Try again.")
    status, kind = e.status_code, str(e.type or "")
    detail = str(e.api_message or "").lower()
    if status == 401 or kind == "authentication_error":
        return ModelError("authentication", "Claude rejected the API key. Check AI_TUTOR_ANTHROPIC_API_KEY on the "
                                            "computer and restart the server.")
    if status == 402 or kind == "billing_error" or "credit balance" in detail:
        return ModelError("no_credit", "The Claude account has no credit left (or a billing problem). Add credit in the "
                                       "Claude Console.")
    if "spend limit" in detail or "usage limits" in detail:
        return ModelError("spend_limit", "The spend limit set on the Claude account is reached. You can change it in "
                                         "the Claude Console.")
    if "web search" in detail or "web_search" in detail:
        return ModelError("web_search", "Web search is not available for this API key. It can be enabled in the Claude "
                                        "Console.")
    if status == 429 or kind == "rate_limit_error":
        try:
            wait = int(float(e.response.headers.get("retry-after")))
        except (AttributeError, TypeError, ValueError, OverflowError):
            wait = 0
        when = f"in {wait} seconds" if 0 < wait < 3600 else "in a moment"
        return ModelError("rate_limit", f"Claude is limiting how fast we can ask. Try again {when}.")
    if status == 529 or kind == "overloaded_error":
        return ModelError("overloaded", "Claude is overloaded right now. Try again in a moment.")
    if status == 403 or kind == "permission_error":
        return ModelError("permission", "This API key is not allowed to do that. Check its permissions in the Claude "
                                        "Console (web search has to be enabled there for the news).")
    if status == 404 or kind == "not_found_error":
        return ModelError("not_found", "Claude does not offer this model to this API key.")
    if status >= 500 or kind in ("api_error", "timeout_error"):
        return ModelError("server_error", "Claude had a problem on its side. Try again in a moment.")
    return ModelError(f"http_{status}", f"Claude refused the request (error {status}).")


class Reply:
    """One streaming request. Iterate once; close() cancels."""

    def __init__(self, create, request: dict):
        self._create, self._request = create, request
        self._stream = None
        self._closed = False

    def __iter__(self):
        try:
            self._stream = self._create(**self._request)
            if self._closed:                      # cancelled while the request was being sent
                return
            gap = False
            for event in self._stream:
                if self._closed:
                    return
                kind = event.type
                if kind == "message_start":
                    yield ("usage", _usage(event.message.usage))
                elif kind == "content_block_start":
                    block = event.content_block
                    if block.type == "web_search_tool_result":
                        results = block.content if isinstance(block.content, list) else []
                        for r in results:
                            yield ("source", str(r.title or ""), str(r.url or ""))
                    if block.type != "text":
                        gap = True
                    elif gap:
                        yield ("gap",)            # text before and after a search must not run together
                        gap = False
                elif kind == "content_block_delta":
                    if event.delta.type == "text_delta":
                        yield ("text", event.delta.text)
                    elif event.delta.type == "citations_delta":
                        c = event.delta.citation
                        yield ("cite", str(getattr(c, "title", "") or ""), str(getattr(c, "url", "") or ""))
                elif kind == "message_delta":
                    yield ("usage", _usage(event.usage))
                    if event.delta.stop_reason:
                        yield ("stop", event.delta.stop_reason)
        except ModelError:
            raise
        except Exception as e:  # noqa: BLE001 - every SDK / transport failure becomes a ModelError
            if not self._closed:
                raise describe_error(e) from None
        finally:
            self.close()

    def close(self) -> None:
        self._closed = True
        stream = self._stream
        if stream is not None:
            try:
                stream.close()
            except Exception:  # noqa: BLE001 - closing from another thread is best effort
                pass


class ClaudeModel:
    def __init__(self, api_key: str, client=None):
        """`client`: a stand-in for anthropic.Anthropic (tests)."""
        if client is None:
            os.environ.pop("ANTHROPIC_LOG", None)       # "debug" would write the request bodies (the talk) to the log
            import anthropic
            import httpx2

            logging.getLogger("anthropic").setLevel(logging.CRITICAL)
            client = anthropic.Anthropic(api_key=api_key, base_url=API_URL, max_retries=0,
                                         timeout=httpx2.Timeout(60.0, connect=10.0), open_telemetry=False)
        self._client = client

    def stream(self, *, model: str, system: str, messages: list, effort: str, search_uses: int = 0) -> Reply:
        request = {
            "model": MODEL_IDS[model], "max_tokens": MAX_TOKENS, "system": system, "messages": messages,
            "output_config": {"effort": effort}, "stream": True,
            # automatic caching: the breakpoint follows the end of the conversation (5 minute lifetime)
            "cache_control": {"type": "ephemeral"},
        }
        if search_uses:
            request["tools"] = [{"type": SEARCH_TOOL, "name": "web_search", "max_uses": search_uses}]
        return Reply(self._client.messages.create, request)


def sdk_problem() -> str | None:
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return "the anthropic package is not installed: run scripts/setup.sh"
    return None
