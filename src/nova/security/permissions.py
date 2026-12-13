"""Non-bypassable Python permission & path/command safety policy engine."""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from nova.core.registry import ToolSpec
from nova.core.types import RiskTier


class PolicyDecision(StrEnum):
    """Outcome of a pre-execution security evaluation."""

    ALLOW = "allow"
    REQUIRE_CONFIRMATION = "require_confirmation"
    BLOCK = "block"


class PermissionCheck(BaseModel):
    """Detailed decision returned by PermissionGate."""

    decision: PolicyDecision
    reason: str


_SENSITIVE_DIR_SEGMENTS = {
    ".ssh",
    ".aws",
    ".gnupg",
}

_ALLOWED_ENV_TEMPLATES = {
    ".env.example",
    ".env.sample",
    ".env.template",
}

_PROTECTED_WINDOWS_ROOTS = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
    "c:\\system volume information",
)

_BROWSER_PROFILE_PATTERNS = (
    "appdata\\local\\google\\chrome\\user data",
    "appdata\\local\\microsoft\\edge\\user data",
    "appdata\\roaming\\mozilla\\firefox\\profiles",
)

_BLOCKED_COMMAND_PATTERNS = (
    r"\bformat\s+[a-z]:",
    r"\bdiskpart\b",
    r"\bcipher\s+/w\b",
    r"\bbcdedit\b",
    r"\bvssadmin\s+delete\b",
    r"\breg\s+delete\s+hklm\b",
    r"\brd\s+/s\s+/q\s+c:\\\s*$",
    r"\brmdir\s+/s\s+/q\s+c:\\\s*$",
    r"remove-item\b.*c:\\windows",
    r"\brm\s+-rf\s+/\b",
)

_PATH_ARGUMENT_KEYS = {
    "path",
    "file_path",
    "directory",
    "working_directory",
    "source",
    "destination",
    "target_dir",
}


def _extract_candidate_paths(arguments: dict[str, Any]) -> list[str]:
    """Extract all path strings referenced inside tool arguments."""
    candidates: list[str] = []
    for key, value in arguments.items():
        if key in _PATH_ARGUMENT_KEYS and isinstance(value, str) and value.strip():
            candidates.append(value.strip())
        elif key in {"paths", "sources", "files"} and isinstance(value, list):
            candidates.extend(str(item).strip() for item in value if str(item).strip())
        elif key == "moves" and isinstance(value, list):
            for entry in value:
                if isinstance(entry, dict):
                    for subkey in ("source", "destination", "from", "to"):
                        subval = entry.get(subkey)
                        if isinstance(subval, str) and subval.strip():
                            candidates.append(subval.strip())
    return candidates


class PermissionGate:
    """Enforces path boundaries, destructive command blocks, and risk tiers."""

    def __init__(self, *, auto_approve_reversible: bool = True) -> None:
        self.auto_approve_reversible = auto_approve_reversible

    def check_path_safety(self, raw_path: str, *, is_mutation: bool) -> tuple[bool, str | None]:
        """Verify that a path does not violate credential or OS protection boundaries."""
        try:
            resolved = Path(raw_path).expanduser().resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            return False, f"Invalid path '{raw_path}': {exc}"

        norm = str(resolved).lower().replace("/", "\\")
        name_lower = resolved.name.lower()
        parts_lower = {part.lower() for part in resolved.parts}

        # 1. Credential & secret protection (blocked for BOTH read and write)
        if (
            (name_lower == ".env" or name_lower.startswith(".env."))
            and name_lower not in _ALLOWED_ENV_TEMPLATES
        ):
            return False, f"Access to secret environment file '{resolved}' is blocked by policy."

        if name_lower in {"id_rsa", "id_ed25519", "id_ecdsa"} or (
            parts_lower & _SENSITIVE_DIR_SEGMENTS
        ):
            return False, f"Access to credential directory/file '{resolved}' is blocked by policy."

        for browser_pat in _BROWSER_PROFILE_PATTERNS:
            if browser_pat in norm:
                return (
                    False,
                    f"Direct file access to browser profile store '{resolved}' is blocked.",
                )

        # 2. OS system root protection (blocked for mutations)
        if is_mutation:
            for root in _PROTECTED_WINDOWS_ROOTS:
                if norm == root or norm.startswith(root + "\\"):
                    return (
                        False,
                        f"Modifying protected Windows system directory '{resolved}' is blocked.",
                    )

        return True, None

    def check_command_safety(self, command: str) -> tuple[bool, str | None]:
        """Block catastrophic shell commands before confirmation is even offered."""
        lowered = command.strip().lower()
        for pattern in _BLOCKED_COMMAND_PATTERNS:
            if re.search(pattern, lowered):
                return (
                    False,
                    f"Shell command matched blocked destructive pattern ('{pattern}').",
                )
        return True, None

    def evaluate(self, spec: ToolSpec, arguments: dict[str, Any]) -> PermissionCheck:
        """Evaluate whether a validated tool invocation should run, pause, or abort."""
        is_mutation = spec.risk_tier != RiskTier.READ_ONLY

        # Check all path-bearing arguments
        for path_str in _extract_candidate_paths(arguments):
            safe, error_reason = self.check_path_safety(path_str, is_mutation=is_mutation)
            if not safe:
                return PermissionCheck(
                    decision=PolicyDecision.BLOCK,
                    reason=error_reason or "Blocked path.",
                )

        # Check shell command argument if present
        cmd = arguments.get("command")
        if isinstance(cmd, str) and cmd.strip():
            safe, error_reason = self.check_command_safety(cmd)
            if not safe:
                return PermissionCheck(
                    decision=PolicyDecision.BLOCK,
                    reason=error_reason or "Blocked command.",
                )

        # Evaluate tool risk tier
        if spec.risk_tier == RiskTier.READ_ONLY:
            return PermissionCheck(
                decision=PolicyDecision.ALLOW,
                reason="Read-only operation.",
            )

        if spec.risk_tier == RiskTier.REVERSIBLE:
            if self.auto_approve_reversible:
                return PermissionCheck(
                    decision=PolicyDecision.ALLOW,
                    reason="Reversible operation (rollback journaled).",
                )
            return PermissionCheck(
                decision=PolicyDecision.REQUIRE_CONFIRMATION,
                reason="Reversible operation requires confirmation under current profile.",
            )

        return PermissionCheck(
            decision=PolicyDecision.REQUIRE_CONFIRMATION,
            reason=f"Tool '{spec.name}' performs a sensitive or non-reversible operation.",
        )
