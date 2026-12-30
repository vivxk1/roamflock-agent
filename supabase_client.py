"""M3 live Supabase backend using the end user's JWT only.

Security boundary:
- Never reads or accepts a service_role / secret key.
- Every request carries Authorization: Bearer <end user's short-lived JWT>,
  so RoamFlock's Postgres RLS and security-definer RPCs decide permissions.
- Only an explicit allowlist of PostgREST RPCs is reachable; no direct table writes.
- Auth failures raise immediately with no retry storm, and tokens are never persisted.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from typing import Any

from agent_tools import ToolError

DEFAULT_URL = "https://nrxavcfiodljnslpnftn.supabase.co"

READ_RPCS = frozenset(
    {
        "community_trip_feed",
        "community_trip_preview",
        "get_my_trip_preferences",
    }
)
WRITE_RPCS = frozenset(
    {
        "set_trip_membership",
        "set_trip_commitment",
    }
)
ALLOWED_RPCS = READ_RPCS | WRITE_RPCS

# Maps guarded proposal actions to RoamFlock's real RPCs and named parameters.
ACTION_TO_RPC: dict[str, tuple[str, str]] = {
    "join_trip": ("set_trip_membership", "p_join"),
    "commit_attendance": ("set_trip_commitment", "p_commit"),
}


def _jwt_role(token: str) -> str | None:
    """Inspect the unverified JWT payload only to reject privileged roles."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
    except Exception:
        return None
    role = payload.get("role") if isinstance(payload, dict) else None
    return role if isinstance(role, str) else None


class SupabaseBackend:
    """PostgREST adapter for the recorded RoamFlock RPC surface."""

    supports_writes = True
    page_size = 20

    def __init__(
        self,
        user_jwt: str | None = None,
        *,
        url: str | None = None,
        anon_key: str | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.url = (url or os.environ.get("ROAMFLOCK_SUPABASE_URL") or DEFAULT_URL).rstrip("/")
        self.anon_key = anon_key or os.environ.get("ROAMFLOCK_SUPABASE_ANON_KEY") or ""
        self.user_jwt = (user_jwt if user_jwt is not None else os.environ.get("ROAMFLOCK_USER_JWT") or "").strip()
        self.timeout = timeout
        self.calls: list[dict[str, Any]] = []
        self._validate_credentials()

    def _validate_credentials(self) -> None:
        if not self.anon_key:
            raise ToolError("ROAMFLOCK_SUPABASE_ANON_KEY (publishable key) is required")
        if not self.user_jwt:
            raise ToolError("ROAMFLOCK_USER_JWT is required; sign in as a real traveller first")
        lowered = self.user_jwt.lower()
        if "sb_secret_" in lowered or "service_role" in lowered:
            raise ToolError("Refusing privileged key: the agent may only use a user JWT")
        if _jwt_role(self.user_jwt) == "service_role":
            raise ToolError("Refusing service_role JWT: the agent may only use a user JWT")

    def whoami(self) -> dict[str, Any]:
        """Validate the user JWT against Supabase Auth; never stores the token."""
        req = urllib.request.Request(
            self.url + "/auth/v1/user",
            method="GET",
            headers={
                "apikey": self.anon_key,
                "Authorization": "Bearer " + self.user_jwt,
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8") or "{}")
            return {"authenticated": True, "user_id": data.get("id"), "email": data.get("email")}
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise ToolError("Supabase auth failed: sign in again with a valid user JWT (no retry)") from None
            raise ToolError(f"Supabase auth check failed ({exc.code})") from None
        except urllib.error.URLError as exc:
            raise ToolError(f"Supabase is unreachable: {exc.reason}") from None

    def rpc(self, name: str, params: dict[str, Any] | None = None) -> Any:
        if name not in ALLOWED_RPCS:
            raise ToolError(f"RPC not allowed: {name}")
        params = dict(params or {})
        self.calls.append({"rpc": name, "params": params})
        # RoamFlock has no saved-preferences RPC yet; return none rather than fabricate.
        if name == "get_my_trip_preferences":
            return {}

        body = json.dumps(params).encode("utf-8")
        headers = {
            "apikey": self.anon_key,
            "Authorization": "Bearer " + self.user_jwt,
            "Content-Type": "application/json",
        }
        if name in WRITE_RPCS:
            headers["Prefer"] = "return=minimal"
        req = urllib.request.Request(
            self.url + "/rest/v1/rpc/" + name,
            data=body,
            method="POST",
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace").strip()
            message = detail
            code = None
            try:
                parsed = json.loads(detail)
                if isinstance(parsed, dict):
                    message = parsed.get("message") or detail
                    code = parsed.get("code")
            except ValueError:
                pass
            if exc.code in (401, 403):
                raise ToolError(
                    "Supabase authorization failed (401/403): sign in again with a valid user JWT; "
                    "no retry attempted"
                ) from None
            if exc.code == 404:
                raise ToolError(f"RPC {name} is not available on this Supabase project ({code or 404})") from None
            suffix = f" ({code})" if code and code not in str(message) else ""
            raise ToolError(f"Supabase RPC {name} failed: {message}{suffix}") from None
        except urllib.error.URLError as exc:
            raise ToolError(f"Supabase is unreachable: {exc.reason}") from None

    def execute_proposal(self, action: str, trip_id: str) -> dict[str, Any]:
        """Run one approved, mapped write RPC under the end user's JWT."""
        mapping = ACTION_TO_RPC.get(action)
        if mapping is None:
            raise ToolError(f"Unsupported guarded action: {action}")
        rpc_name, flag = mapping
        self.rpc(rpc_name, {"p_trip": trip_id, flag: True})
        return {"rpc": rpc_name, "trip_id": trip_id, "action": action}
