"""Non-bypassable Python permission & path/command safety policy engine."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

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
    escalated: bool = False


class ApprovalToken(BaseModel):
    """Single-use, argument-bound approval receipt preventing stale or replayed approvals."""

    token_id: str
    session_id: str
    tool_name: str
    args_digest: str
    expires_at: float


def canonical_args_digest(arguments: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest of canonicalized tool arguments."""
    canonical = json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ApprovalTokenStore:
    """Issues and enforces single-use, argument-bound, expiring ApprovalTokens."""

    def __init__(self) -> None:
        self._active: dict[str, ApprovalToken] = {}
        self._consumed: set[str] = set()

    def issue(
        self,
        *,
        session_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        ttl_seconds: float = 120.0,
    ) -> ApprovalToken:
        token = ApprovalToken(
            token_id=secrets.token_urlsafe(16),
            session_id=session_id,
            tool_name=tool_name,
            args_digest=canonical_args_digest(arguments),
            expires_at=time.monotonic() + ttl_seconds,
        )
        self._active[token.token_id] = token
        return token

    def verify_and_consume(
        self,
        token: ApprovalToken,
        *,
        session_id: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> tuple[bool, str | None]:
        if token.token_id in self._consumed:
            return False, "Approval token was already consumed (replay rejected)."
        stored = self._active.get(token.token_id)
        if stored is None:
            return False, "Unknown or unissued approval token."
        if time.monotonic() > stored.expires_at:
            self._active.pop(token.token_id, None)
            return False, "Approval token has expired; please re-confirm."
        if stored.session_id != session_id or stored.tool_name != tool_name:
            return False, "Approval token does not match the current session or tool."
        if stored.args_digest != canonical_args_digest(arguments):
            return False, "Stale approval rejected: tool arguments changed after authorization."

        self._active.pop(token.token_id, None)
        self._consumed.add(token.token_id)
        return True, None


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

_PROTECTED_PERSISTENCE_SEGMENTS = (
    "start menu\\programs\\startup",
)

_NOVA_SECURITY_DIR = str(Path(__file__).resolve().parent).lower().replace("/", "\\")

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
    r"\b(?:reg\s+add|set-itemproperty|new-itemproperty)\b.*\\currentversion\\run(?:once)?\b",
    r"\bschtasks\s+/create\b",
    r"\brd\s+/s\s+/q\s+c:\\\s*$",
    r"\brmdir\s+/s\s+/q\s+c:\\\s*$",
    r"remove-item\b.*c:\\windows",
    r"remove-item\b.*(?:\$env:userprofile|\$home|~\\|\bc:\\\s)",
    r"\b(?:ri|rm|del|erase)\b.*(?:/s\s+/q|/q\s+/s).*(?:c:\\|\$env:userprofile)",
    r"\brm\s+-rf\s+/\b",
    r"(?:^|\s)-(?:encodedcommand|enc|e)\s+[a-z0-9+/=]{8,}",
    r"\b(?:irm|iwr|invoke-restmethod|invoke-webrequest|curl|wget)\b.*\|\s*(?:iex|invoke-expression)\b",
    r"\b(?:iex|invoke-expression)\s*\(\s*(?:irm|iwr|invoke-restmethod|invoke-webrequest)\b",
    r"(?:^|[\s'\"\\/])\.env(?!\.(?:example|sample|template)\b)(?:$|[\s'\"\.])",
    r"(?:[\\/]|^)(?:\.ssh|\.aws|\.gnupg)(?:[\\/]|$)",
    r"\b(?:id_rsa|id_ed25519|id_ecdsa)\b",
    r"\bcertutil\b.*(?:-urlcache|-decode|-encode)",
    r"\bmshta\b",
    r"\bbitsadmin\b.*/transfer\b",
)

_BLOCKED_URL_HOSTS = {
    "169.254.169.254",
    "169.254.170.2",
    "metadata.google.internal",
    "metadata.goog",
}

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


_HIGH_CONSEQUENCE_CLICK_RE = re.compile(
    r"\b("
    r"purchase|buy\s+now|checkout|place\s+order|pay\s+now|transfer|wire|"
    r"delete|remove|erase|purge|uninstall|deactivate|close\s+account|"
    r"submit|send\s+(?:email|message|money|payment)|confirm\s+(?:order|payment|delete|transfer)|"
    r"format|factory\s+reset|sign\s+out|log\s+out"
    r")\b",
    re.IGNORECASE,
)

_SENSITIVE_INPUT_CONTEXT_RE = re.compile(
    r"\b("
    r"bank|banking|payment|credit\s*card|cvv|password|passcode|otp|pin|"
    r"powershell|cmd\.exe|terminal|command\s+prompt|registry|admin"
    r")\b",
    re.IGNORECASE,
)


def _check_argument_escalation(spec: ToolSpec, arguments: dict[str, Any]) -> str | None:
    """Inspect tool arguments & target context to escalate high-consequence actions."""
    if spec.name in {"browser_click", "click_window_control"}:
        targets: list[str] = []
        for k in ("target", "control_name", "window_title"):
            val = arguments.get(k)
            if isinstance(val, str) and val.strip():
                targets.append(val)
        ctrl_list = arguments.get("control_names")
        if isinstance(ctrl_list, list):
            targets.extend(str(c) for c in ctrl_list if str(c).strip())
        # Normalize underscores & hyphens to spaces so HTML IDs like 'Confirm_Order' or '#buy-now-btn' match
        combined = re.sub(r"[_\-#]+", " ", " ".join(targets))
        match = _HIGH_CONSEQUENCE_CLICK_RE.search(combined)
        if match:
            return (
                f"Argument-aware policy escalation: '{spec.name}' targets high-consequence "
                f"action '{match.group(0)}' ({combined[:80]})."
            )

    if spec.name in {"browser_type_text", "send_keyboard_input"}:
        context_str = " ".join(
            str(arguments.get(k, ""))
            for k in ("target", "window_title", "text")
            if arguments.get(k)
        )
        match = _SENSITIVE_INPUT_CONTEXT_RE.search(context_str)
        if match:
            return (
                f"Argument-aware policy escalation: '{spec.name}' targets sensitive "
                f"context '{match.group(0)}'."
            )

    return None


class PermissionGate:
    """Enforces path boundaries, destructive command blocks, argument-aware escalation, and risk tiers."""

    def __init__(self, *, auto_approve_reversible: bool = True) -> None:
        self.auto_approve_reversible = auto_approve_reversible
        self.tokens = ApprovalTokenStore()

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

        # 2. OS system root & Windows Startup persistence protection (blocked for mutations)
        if is_mutation:
            for root in _PROTECTED_WINDOWS_ROOTS:
                if norm == root or norm.startswith(root + "\\"):
                    return (
                        False,
                        f"Modifying protected Windows system directory '{resolved}' is blocked.",
                    )
            for persist_seg in _PROTECTED_PERSISTENCE_SEGMENTS:
                if persist_seg in norm:
                    return (
                        False,
                        f"Writing to Windows Startup persistence folder '{resolved}' is blocked by policy.",
                    )
            if norm == _NOVA_SECURITY_DIR or norm.startswith(_NOVA_SECURITY_DIR + "\\"):
                return (
                    False,
                    f"Self-modification of NOVA security module '{resolved}' is blocked by policy.",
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

    def check_url_safety(self, raw_url: str) -> tuple[bool, str | None]:
        """Block dangerous browser URL schemes (file://, javascript:, data:) and metadata SSRF."""
        cleaned = raw_url.strip()
        if not cleaned:
            return True, None
        lowered = cleaned.lower()
        if any(lowered.startswith(s) for s in ("file:", "javascript:", "vbscript:", "data:", "ftp:")):
            return False, f"Browser navigation to dangerous URL scheme '{cleaned[:80]}' is blocked by policy."
        candidate = cleaned if "://" in cleaned else f"https://{cleaned}"
        parsed = urlparse(candidate)
        if parsed.scheme.lower() not in {"http", "https"}:
            return False, f"Unsupported URL scheme '{parsed.scheme}' is blocked by policy."
        host = (parsed.hostname or "").lower()
        if host in _BLOCKED_URL_HOSTS:
            return False, f"Navigation to restricted metadata endpoint '{host}' is blocked by policy."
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

        # Check URL arguments (block file://, javascript:, and cloud metadata SSRF)
        url_val = arguments.get("url")
        if isinstance(url_val, str) and url_val.strip():
            safe, error_reason = self.check_url_safety(url_val)
            if not safe:
                return PermissionCheck(
                    decision=PolicyDecision.BLOCK,
                    reason=error_reason or "Blocked URL.",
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

        # Argument & context-aware escalation (evaluates consequences beyond static tool tier)
        escalation_reason = _check_argument_escalation(spec, arguments)
        if escalation_reason is not None:
            return PermissionCheck(
                decision=PolicyDecision.REQUIRE_CONFIRMATION,
                reason=escalation_reason,
                escalated=True,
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
