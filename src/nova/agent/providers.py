"""LLM provider adapters for Google Gemini Interactions API (v1) and Groq."""

from __future__ import annotations

import json
import uuid
from typing import Any, Protocol

from nova.agent.state import ConversationTurn, ToolCallRequest
from nova.config import NovaSettings
from nova.core.registry import ToolRegistry


class LLMProvider(Protocol):
    """Protocol implemented by all NOVA reasoning backends."""

    provider_name: str
    model_name: str

    def complete(
        self,
        *,
        system_instruction: str,
        history: list[ConversationTurn],
        registry: ToolRegistry,
    ) -> ConversationTurn:
        """Generate the next assistant turn (text and/or tool calls)."""
        ...


class GeminiInteractionsProvider:
    """Google Gemini 4 adapter built on the current `google-genai` Interactions API."""

    provider_name = "gemini"

    def __init__(self, *, api_key: str, model: str = "gemini-4-hydrogen") -> None:
        from google import genai

        # Disable google-genai's default 5-attempt / 60s exponential sleep on free-tier 429s
        self._client = genai.Client(
            api_key=api_key,
            http_options={
                "timeout": 25000,
                "retry_options": {"attempts": 1},
            },
        )
        self.model_name = model

    @staticmethod
    def _to_gemini_steps(history: list[ConversationTurn]) -> list[dict[str, Any]]:
        steps: list[dict[str, Any]] = []
        for turn in history:
            if turn.role == "user":
                steps.append(
                    {
                        "type": "user_input",
                        "content": [{"type": "text", "text": turn.text}],
                    }
                )
            elif turn.role == "assistant":
                if turn.gemini_raw_steps:
                    steps.extend(turn.gemini_raw_steps)
                else:
                    # Cross-provider fallback if history originated from another backend
                    for tc in turn.tool_calls:
                        steps.append(
                            {
                                "type": "function_call",
                                "id": tc.id,
                                "name": tc.name,
                                "arguments": tc.arguments,
                            }
                        )
                    if turn.text:
                        steps.append(
                            {
                                "type": "model_output",
                                "content": [{"type": "text", "text": turn.text}],
                            }
                        )
            elif turn.role == "tool":
                for res in turn.tool_results:
                    steps.append(
                        {
                            "type": "function_result",
                            "name": res.name,
                            "call_id": res.call_id,
                            "result": [
                                {
                                    "type": "text",
                                    "text": json.dumps(
                                        res.payload, ensure_ascii=False, default=str
                                    ),
                                }
                            ],
                        }
                    )
        return steps

    def complete(
        self,
        *,
        system_instruction: str,
        history: list[ConversationTurn],
        registry: ToolRegistry,
    ) -> ConversationTurn:
        # Note: Do NOT pass temperature/top_p/top_k — Gemini 4 deprecates custom sampling params.
        interaction = self._client.interactions.create(
            model=self.model_name,
            system_instruction=system_instruction,
            store=False,
            input=self._to_gemini_steps(history),
            tools=registry.gemini_tools(),
        )

        raw_steps: list[dict[str, Any]] = []
        tool_calls: list[ToolCallRequest] = []
        thoughts: list[str] = []
        text_parts: list[str] = []

        for step in interaction.steps or []:
            dumped = (
                step.model_dump(exclude_none=True)
                if hasattr(step, "model_dump")
                else dict(step)
            )
            raw_steps.append(dumped)

            step_type = getattr(step, "type", dumped.get("type"))
            if step_type == "function_call":
                call_id = getattr(step, "id", None) or f"fc_{uuid.uuid4().hex[:8]}"
                fn_name = getattr(step, "name", "")
                raw_args = getattr(step, "arguments", None) or {}
                if isinstance(raw_args, str):
                    raw_args = json.loads(raw_args)
                tool_calls.append(
                    ToolCallRequest(
                        id=str(call_id),
                        name=str(fn_name),
                        arguments=dict(raw_args),
                    )
                )
            elif step_type == "thought":
                summary = getattr(step, "summary", None) or []
                for item in summary:
                    t_val = getattr(item, "text", None) or (
                        item.get("text") if isinstance(item, dict) else None
                    )
                    if t_val:
                        thoughts.append(str(t_val))
            elif step_type == "model_output":
                for block in getattr(step, "content", None) or []:
                    if getattr(block, "type", None) == "text" and getattr(
                        block, "text", None
                    ):
                        text_parts.append(str(block.text))

        output_text = getattr(interaction, "output_text", None)
        final_text = (
            str(output_text) if output_text is not None else "\n".join(text_parts)
        ).strip()

        usage = getattr(interaction, "usage", None)
        in_tok = int(
            getattr(usage, "total_input_tokens", 0)
            or getattr(usage, "input_tokens", 0)
            or 0
        )
        out_tok = int(
            getattr(usage, "total_output_tokens", 0)
            or getattr(usage, "output_tokens", 0)
            or 0
        )

        return ConversationTurn(
            role="assistant",
            text=final_text,
            thought_summary=" ".join(thoughts).strip(),
            tool_calls=tool_calls,
            gemini_raw_steps=raw_steps,
            input_tokens=in_tok,
            output_tokens=out_tok,
        )


_FAST_CHAT_GREETINGS = {
    "hi",
    "hey",
    "hello",
    "yo",
    "sup",
    "hola",
    "good morning",
    "good afternoon",
    "good evening",
    "how are you",
    "how are you doing",
    "what's up",
    "whats up",
    "thanks",
    "thank you",
    "ok",
    "okay",
    "cool",
    "nice",
    "bye",
    "goodbye",
}


def _is_fast_conversational_turn(text: str, used_tools: set[str]) -> bool:
    """Detect simple greetings/acknowledgments that need zero tool schemas for ~250ms replies."""
    if used_tools:
        return False
    cleaned = " ".join(
        ch for ch in (text or "").lower().replace("?", "").replace("!", "").replace(".", "").split()
    )
    return cleaned in _FAST_CHAT_GREETINGS


class GroqProvider:
    """Groq fast LPU adapter supporting tool calling via Chat Completions."""

    provider_name = "groq"

    def __init__(self, *, api_key: str, model: str = "openai/gpt-oss-120b") -> None:
        from groq import Groq

        # max_retries=0 ensures fast failover on 429 instead of sleeping 20-40s on Retry-After
        self._client = Groq(api_key=api_key, max_retries=0, timeout=20.0)
        self.model_name = model

    @staticmethod
    def _to_groq_messages(
        system_instruction: str,
        history: list[ConversationTurn],
        *,
        max_recent_turns: int = 10,
        max_tool_chars: int = 3200,
    ) -> list[dict[str, Any]]:
        trimmed = history[-max_recent_turns:] if len(history) > max_recent_turns else history
        # Ensure window starts on a user turn (avoid orphan tool results at index 0)
        while trimmed and trimmed[0].role == "tool":
            trimmed = trimmed[1:]

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_instruction}
        ]
        last_idx = len(trimmed) - 1
        for idx, turn in enumerate(trimmed):
            if turn.role == "user":
                messages.append({"role": "user", "content": turn.text})
            elif turn.role == "assistant":
                msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": turn.text or "",
                }
                if turn.tool_calls:
                    msg["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments),
                            },
                        }
                        for tc in turn.tool_calls
                    ]
                messages.append(msg)
            elif turn.role == "tool":
                # Keep the most recent tool outputs richer; compact older historical tool outputs
                char_budget = max_tool_chars if idx >= last_idx - 1 else 600
                for res in turn.tool_results:
                    serialized = json.dumps(res.payload, ensure_ascii=False, default=str)
                    if len(serialized) > char_budget:
                        serialized = serialized[:char_budget] + '...(truncated)"}'
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": res.call_id,
                            "name": res.name,
                            "content": serialized,
                        }
                    )
        return messages

    def complete(
        self,
        *,
        system_instruction: str,
        history: list[ConversationTurn],
        registry: ToolRegistry,
    ) -> ConversationTurn:
        from groq import APIStatusError, BadRequestError

        # Dynamically select relevant tool categories to stay well under Groq's 8,000 TPM cap
        latest_user_text = next(
            (t.text for t in reversed(history) if t.role == "user" and t.text),
            "",
        )
        used_tools = {
            tc.name
            for t in history[-6:]
            if t.role == "assistant"
            for tc in t.tool_calls
        }
        fast_chat = _is_fast_conversational_turn(latest_user_text, used_tools)
        if fast_chat:
            active_tools = None
        else:
            categories = registry.select_categories_for_query(
                latest_user_text,
                already_used_tools=used_tools,
            )
            active_tools = registry.groq_tools(categories=categories)
        messages = self._to_groq_messages(system_instruction, history)

        create_kwargs: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
        }
        if active_tools:
            create_kwargs["tools"] = active_tools
            create_kwargs["tool_choice"] = "auto"

        try:
            response = self._client.chat.completions.create(**create_kwargs)
        except APIStatusError as exc:
            err_txt = str(exc)
            if getattr(exc, "status_code", None) == 413 or "rate_limit_exceeded" in err_txt:
                # Compact aggressively (last 4 turns + 1200-char tool outputs) and retry once
                compact_msgs = self._to_groq_messages(
                    system_instruction,
                    history,
                    max_recent_turns=4,
                    max_tool_chars=1200,
                )
                response = self._client.chat.completions.create(
                    model=self.model_name,
                    messages=compact_msgs,
                    tools=active_tools,
                    tool_choice="auto",
                )
            elif isinstance(exc, BadRequestError) and "tool_use_failed" in err_txt:
                retry_messages = messages + [
                    {
                        "role": "system",
                        "content": (
                            "Your previous tool call failed JSON validation due to nested quotes. "
                            "Use simple, unescaped arguments or built-in NOVA tools, or explain the issue concisely."
                        ),
                    }
                ]
                response = self._client.chat.completions.create(
                    model=self.model_name,
                    messages=retry_messages,
                    tools=active_tools,
                    tool_choice="auto",
                )
            else:
                raise
        choice_msg = response.choices[0].message
        tool_calls: list[ToolCallRequest] = []
        for tc in choice_msg.tool_calls or []:
            parsed_args = json.loads(tc.function.arguments or "{}")
            tool_calls.append(
                ToolCallRequest(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=parsed_args,
                )
            )
        usage = getattr(response, "usage", None)
        in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        return ConversationTurn(
            role="assistant",
            text=(choice_msg.content or "").strip(),
            tool_calls=tool_calls,
            input_tokens=in_tok,
            output_tokens=out_tok,
        )


class OllamaProvider:
    """Local offline LLM adapter via Ollama's OpenAI-compatible /v1/chat/completions API."""

    provider_name = "local"

    def __init__(
        self,
        *,
        model: str = "qwen2.5:3b",
        base_url: str = "http://localhost:11434/v1",
    ) -> None:
        self._model = model
        self._base_url = base_url.rstrip("/")
        self.model_name = f"ollama/{model}"

    def is_available(self) -> bool:
        """Fast 300ms local ping to verify Ollama daemon is running before failing over."""
        import httpx

        try:
            resp = httpx.get(f"{self._base_url}/models", timeout=0.35)
            return resp.status_code < 500
        except Exception:  # noqa: BLE001
            return False

    def complete(
        self,
        *,
        system_instruction: str,
        history: list[ConversationTurn],
        registry: ToolRegistry,
    ) -> ConversationTurn:
        import httpx

        latest_user_text = next(
            (t.text for t in reversed(history) if t.role == "user" and t.text),
            "",
        )
        used_tools = {
            tc.name
            for t in history[-4:]
            if t.role == "assistant"
            for tc in t.tool_calls
        }
        categories = registry.select_categories_for_query(
            latest_user_text,
            already_used_tools=used_tools,
        )
        active_tools = registry.groq_tools(categories=categories)
        messages = GroqProvider._to_groq_messages(
            system_instruction,
            history,
            max_recent_turns=6,
            max_tool_chars=1800,
        )

        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "tools": active_tools,
            "stream": False,
        }
        try:
            resp = httpx.post(
                f"{self._base_url}/chat/completions",
                json=payload,
                timeout=45.0,
            )
            resp.raise_for_status()
        except httpx.ConnectError as exc:
            raise RuntimeError(
                f"Local Ollama server is not running at {self._base_url}. "
                f"Start Ollama and run: ollama pull {self._model}"
            ) from exc

        data = resp.json()
        choice_msg = data["choices"][0]["message"]
        tool_calls: list[ToolCallRequest] = []
        for tc in choice_msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            parsed_args = (
                json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            )
            tool_calls.append(
                ToolCallRequest(
                    id=str(tc.get("id") or f"loc_{uuid.uuid4().hex[:8]}"),
                    name=str(fn.get("name") or ""),
                    arguments=parsed_args,
                )
            )
        usage = data.get("usage") or {}
        return ConversationTurn(
            role="assistant",
            text=str(choice_msg.get("content") or "").strip(),
            tool_calls=tool_calls,
            input_tokens=int(usage.get("prompt_tokens", 0) or 0),
            output_tokens=int(usage.get("completion_tokens", 0) or 0),
        )


_FAILOVER_ERROR_MARKERS = (
    "429",
    "413",
    "403",
    "404",
    "500",
    "502",
    "503",
    "504",
    "RESOURCE_EXHAUSTED",
    "UNAVAILABLE",
    "INTERNAL",
    "OVERLOADED",
    "high demand",
    "overloaded",
    "Internal Server Error",
    "Service Unavailable",
    "rate_limit",
    "NOT_FOUND",
    "Timeout",
    "timed out",
    "ConnectionError",
    "ConnectError",
    "APIConnectionError",
    "APIStatusError",
    "ServerError",
)


class ResilientLLMProvider:
    """Multi-tier automatic LLM failover chain (e.g. Gemini -> Groq -> Local Ollama)."""

    def __init__(
        self,
        primary: LLMProvider,
        fallback: LLMProvider | None = None,
        *,
        chain: list[LLMProvider] | None = None,
    ) -> None:
        if chain is not None:
            self._chain = list(chain)
        else:
            self._chain = [primary] + ([fallback] if fallback is not None else [])
        self._active_idx = 0
        self.provider_name = self._chain[0].provider_name
        self.model_name = self._chain[0].model_name

    def complete(
        self,
        *,
        system_instruction: str,
        history: list[ConversationTurn],
        registry: ToolRegistry,
    ) -> ConversationTurn:
        first_err: Exception | None = None
        # Try from active provider through the rest of the chain; if active was already a fallback
        # and IT fails, wrap around to try earlier providers too in case they recovered!
        order = list(range(self._active_idx, len(self._chain))) + list(range(self._active_idx))
        for idx in order:
            candidate = self._chain[idx]
            # Skip unreachable local Ollama fallback so we don't mask the real cloud error
            if (
                idx != self._active_idx
                and isinstance(candidate, OllamaProvider)
                and not candidate.is_available()
            ):
                continue
            try:
                turn = candidate.complete(
                    system_instruction=system_instruction,
                    history=history,
                    registry=registry,
                )
                if idx != self._active_idx:
                    self._active_idx = idx
                    self.provider_name = f"{candidate.provider_name} (fallback)"
                    self.model_name = candidate.model_name
                    turn.failover_used = True
                return turn
            except Exception as exc:
                if first_err is None:
                    first_err = exc
                err_txt = f"{type(exc).__name__}: {exc}".lower()
                should_failover = any(
                    marker.lower() in err_txt for marker in _FAILOVER_ERROR_MARKERS
                )
                if not should_failover:
                    raise
        assert first_err is not None
        raise first_err


def build_provider(settings: NovaSettings) -> LLMProvider:
    """Instantiate the configured LLMProvider with automatic multi-tier failover."""
    selected = settings.resolve_provider()
    local_ollama = OllamaProvider(
        model=settings.local_llm_model,
        base_url=settings.ollama_base_url,
    )

    if selected == "local":
        return local_ollama

    chain: list[LLMProvider] = []
    if selected == "gemini":
        assert settings.gemini_api_key is not None
        chain.append(
            GeminiInteractionsProvider(
                api_key=settings.gemini_api_key,
                model=settings.gemini_model,
            )
        )
        if settings.provider == "auto" and settings.has_groq_key:
            assert settings.groq_api_key is not None
            chain.append(
                GroqProvider(
                    api_key=settings.groq_api_key,
                    model=settings.groq_model,
                )
            )
        chain.append(local_ollama)
        return ResilientLLMProvider(chain[0], chain=chain)

    # selected == "groq"
    assert settings.groq_api_key is not None
    chain.append(
        GroqProvider(
            api_key=settings.groq_api_key,
            model=settings.groq_model,
        )
    )
    if settings.provider == "auto" and settings.has_gemini_key:
        assert settings.gemini_api_key is not None
        chain.append(
            GeminiInteractionsProvider(
                api_key=settings.gemini_api_key,
                model=settings.gemini_model,
            )
        )
    chain.append(local_ollama)
    return ResilientLLMProvider(chain[0], chain=chain)
