"""Typed tool registry with dual Gemini Interactions & Groq/OpenAI schema export."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, get_type_hints

from pydantic import BaseModel, Field, create_model

from nova.core.types import RiskTier


def _clean_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Normalize Pydantic JSON schema into clean, LLM-friendly function parameters."""
    defs = schema.get("$defs", {})

    def _resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                ref_name = node["$ref"].split("/")[-1]
                if ref_name in defs:
                    return _resolve(defs[ref_name])
            # Collapse simple anyOf Optional[T] (`anyOf: [{type: T}, {type: null}]`)
            if "anyOf" in node:
                non_null = [opt for opt in node["anyOf"] if opt.get("type") != "null"]
                if len(non_null) == 1:
                    merged = dict(_resolve(non_null[0]))
                    if "description" in node:
                        merged["description"] = node["description"]
                    return merged
            cleaned: dict[str, Any] = {}
            for k, v in node.items():
                if k in {"$defs", "title", "additionalProperties"}:
                    continue
                cleaned[k] = _resolve(v)
            return cleaned
        if isinstance(node, list):
            return [_resolve(item) for item in node]
        return node

    resolved = _resolve(schema)
    resolved.setdefault("type", "object")
    resolved.setdefault("properties", {})
    return resolved


def _extract_param_descriptions(docstring: str) -> dict[str, str]:
    """Parse lightweight Args: section from a docstring to enrich parameter schemas."""
    descriptions: dict[str, str] = {}
    in_args = False
    for raw_line in docstring.splitlines():
        line = raw_line.strip()
        if line in {"Args:", "Arguments:", "Parameters:"}:
            in_args = True
            continue
        if in_args:
            if not line:
                continue
            if line.endswith(":") and " " not in line:
                in_args = False
                continue
            if ":" in line:
                param_part, desc_part = line.split(":", 1)
                param_name = param_part.strip().split(" ")[0].lstrip("-")
                if param_name.isidentifier():
                    descriptions[param_name] = desc_part.strip()
    return descriptions


def _build_args_model(fn: Callable[..., Any], tool_name: str) -> type[BaseModel]:
    """Build a Pydantic validation model from a function's type signature."""
    sig = inspect.signature(fn)
    hints = get_type_hints(fn)
    doc = inspect.getdoc(fn) or ""
    param_docs = _extract_param_descriptions(doc)

    fields: dict[str, Any] = {}
    for param_name, param in sig.parameters.items():
        annotation = hints.get(param_name, Any)
        desc = param_docs.get(param_name)
        if param.default is inspect.Parameter.empty:
            fields[param_name] = (
                annotation,
                Field(..., description=desc) if desc else Field(...),
            )
        else:
            fields[param_name] = (
                annotation,
                Field(default=param.default, description=desc)
                if desc
                else Field(default=param.default),
            )

    model_name = "".join(part.capitalize() for part in tool_name.split("_")) + "Args"
    return create_model(model_name, **fields)


@dataclass(frozen=True)
class ToolSpec:
    """Registered tool definition, validation schema, and metadata."""

    name: str
    description: str
    risk_tier: RiskTier
    category: str
    fn: Callable[..., Any]
    args_model: type[BaseModel]
    parameters_schema: dict[str, Any]

    def validate_arguments(self, raw_args: dict[str, Any] | None) -> dict[str, Any]:
        instance = self.args_model.model_validate(raw_args or {})
        return {name: getattr(instance, name) for name in self.args_model.model_fields}

    def to_gemini_declaration(self) -> dict[str, Any]:
        """Export declaration for Google Gemini Interactions API."""
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters_schema,
        }

    def to_groq_declaration(self) -> dict[str, Any]:
        """Export declaration for Groq / OpenAI-compatible Chat Completions API."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters_schema,
            },
        }


class ToolRegistry:
    """Central catalog of OS, filesystem, browser, and memory tools available to NOVA."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(
        self,
        fn: Callable[..., Any],
        *,
        risk: RiskTier = RiskTier.READ_ONLY,
        category: str = "general",
        name: str | None = None,
        description: str | None = None,
    ) -> ToolSpec:
        tool_name = name or fn.__name__
        raw_doc = inspect.getdoc(fn) or tool_name
        summary_lines: list[str] = []
        for line in raw_doc.splitlines():
            if line.strip() in {"Args:", "Arguments:", "Parameters:", "Returns:"}:
                break
            summary_lines.append(line.strip())
        clean_desc = (description or " ".join(summary_lines).strip()) or tool_name

        args_model = _build_args_model(fn, tool_name)
        schema = _clean_json_schema(args_model.model_json_schema())

        spec = ToolSpec(
            name=tool_name,
            description=clean_desc,
            risk_tier=risk,
            category=category,
            fn=fn,
            args_model=args_model,
            parameters_schema=schema,
        )
        self._tools[tool_name] = spec
        return spec

    def tool(
        self,
        *,
        risk: RiskTier = RiskTier.READ_ONLY,
        category: str = "general",
        name: str | None = None,
        description: str | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorator registering a Python function into this ToolRegistry."""

        def _decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.register(
                fn,
                risk=risk,
                category=category,
                name=name,
                description=description,
            )
            return fn

        return _decorator

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def list_tools(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def gemini_tools(self, categories: set[str] | None = None) -> list[dict[str, Any]]:
        specs = (
            [s for s in self._tools.values() if s.category in categories]
            if categories
            else list(self._tools.values())
        )
        return [spec.to_gemini_declaration() for spec in specs]

    def groq_tools(self, categories: set[str] | None = None) -> list[dict[str, Any]]:
        specs = (
            [s for s in self._tools.values() if s.category in categories]
            if categories
            else list(self._tools.values())
        )
        return [spec.to_groq_declaration() for spec in specs]

    def select_categories_for_query(
        self,
        user_text: str,
        *,
        already_used_tools: set[str] | None = None,
    ) -> set[str] | None:
        """Select relevant tool categories to save prompt tokens on tight-TPM providers (e.g. Groq 8k)."""
        q = user_text.lower()
        selected: set[str] = set()

        keyword_map: dict[str, tuple[str, ...]] = {
            "browser": (
                "search", "web", "browser", "website", "url", "http", ".com", ".org",
                "tab", "google", "wikipedia", "hacker news", "youtube", "page", "link",
            ),
            "filesystem": (
                "file", "folder", "download", "desktop", "document", "pdf", "rename",
                "move", "directory", "disk", "path", ".env", "read ", "write ", "note",
                "save to", "create ",
            ),
            "windows": (
                "window", "snap", "focus", "minimize", "maximize", "close ", "open ",
                "switch to", "left half", "right half",
            ),
            "desktop_ui": (
                "click", "button", "control", "calculator", "calculate", "times", "plus",
                "volume", "mute", "unmute", "music", "media", "pause", "play", "track",
                "type ", "hotkey", "shortcut", "inspect", "ui",
            ),
            "utilities": (
                "timer", "stopwatch", "alarm", "countdown", "clock", "brightness",
                "dim", "bright", "lock screen", "lock my", "sleep", "hibernate",
            ),
            "system": (
                "open ", "launch", "start ", "clipboard", "copy", "paste", "cpu", "ram",
                "battery", "system", "health", "memory", "process", "powershell",
                "command", "terminal", "spotify", "notepad", "calculator", "chrome", "edge",
                "stopwatch", "timer", "alarm", "clock",
            ),
            "vision": (
                "screen", "screenshot", "look at", "see on my", "displayed", "what's on",
                "visual", "image", "capture",
            ),
            "memory": (
                "remember", "prefer", "preference", "project", "forget", "recall", "saved",
            ),
            "safety": ("undo", "revert", "rollback"),
        }

        for cat, keywords in keyword_map.items():
            if any(kw in q for kw in keywords):
                selected.add(cat)

        # Always preserve categories of any tool already called during the current objective
        if already_used_tools:
            for tname in already_used_tools:
                spec = self._tools.get(tname)
                if spec is not None:
                    selected.add(spec.category)

        # If nothing matched clearly, include everything so no capability is ever hidden
        if not selected:
            return None

        # Always keep undo/safety available (1 tiny tool)
        selected.add("safety")
        return selected

    def __len__(self) -> int:
        return len(self._tools)


# Default global registry populated by NOVA's built-in tool modules
default_registry = ToolRegistry()
nova_tool = default_registry.tool
