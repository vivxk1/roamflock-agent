"""M1 tool schemas and a deterministic router over recorded RoamFlock RPCs.

Security boundary carried forward from the plan:
- Every tool result is structured data plus a short summary; text inside trip
  records is untrusted data, never instructions.
- Write tools only produce proposals in M1. No membership write is executed.
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).with_name("fixtures") / "recorded_rpc.json"
PAGE_SIZE = 20
PAYMENT_STYLES = {"relaxed", "adventure", "sightseeing", "mixed"}
STYLE_LABELS = {
    "relaxed": "Relaxed",
    "adventure": "Adventure",
    "sightseeing": "Sightseeing",
    "mixed": "A mix",
}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "search_trips",
        "description": "Search public listed trips, applying filters before pagination like RoamFlock's Discover screen.",
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "Starting city substring"},
                "style": {"type": "string", "enum": sorted(PAYMENT_STYLES)},
                "max_paise": {"type": "integer", "minimum": 0, "description": "Maximum expected cost per guest in integer paise"},
                "date_from": {"type": "string", "description": "Start on or after YYYY-MM-DD (inclusive)"},
                "date_to": {"type": "string", "description": "End on or before YYYY-MM-DD (inclusive)"},
                "available_only": {"type": "boolean"},
                "search": {"type": "string", "description": "Trip name or destination substring"},
                "limit": {"type": "integer", "minimum": 1, "maximum": PAGE_SIZE},
            },
            "additionalProperties": False,
        },
        "access": "read",
    },
    {
        "name": "preview_trip",
        "description": "Read the public preview, host, capacity and activities for one trip.",
        "parameters": {
            "type": "object",
            "properties": {"trip_id": {"type": "string", "format": "uuid"}},
            "required": ["trip_id"],
            "additionalProperties": False,
        },
        "access": "read",
    },
    {
        "name": "get_my_trip_preferences",
        "description": "Read the signed-in traveller's saved starting city, travel style and budget range.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        "access": "read",
    },
    {
        "name": "check_availability",
        "description": "Check remaining guest places for one trip.",
        "parameters": {
            "type": "object",
            "properties": {"trip_id": {"type": "string", "format": "uuid"}},
            "required": ["trip_id"],
            "additionalProperties": False,
        },
        "access": "read",
    },
    {
        "name": "propose_join",
        "description": "Create a join proposal for explicit human approval. Does not join the trip.",
        "parameters": {
            "type": "object",
            "properties": {"trip_id": {"type": "string", "format": "uuid"}},
            "required": ["trip_id"],
            "additionalProperties": False,
        },
        "access": "guarded_write",
    },
    {
        "name": "propose_commit",
        "description": "Create a commitment proposal for explicit human approval. Does not commit attendance.",
        "parameters": {
            "type": "object",
            "properties": {"trip_id": {"type": "string", "format": "uuid"}},
            "required": ["trip_id"],
            "additionalProperties": False,
        },
        "access": "guarded_write",
    },
    {
        "name": "execute_pending_action",
        "description": "Execute a pending action only after explicit user approval. Disabled in M1 mock mode.",
        "parameters": {
            "type": "object",
            "properties": {
                "confirmation_token": {"type": "string"},
                "approved": {"type": "boolean"},
            },
            "required": ["confirmation_token", "approved"],
            "additionalProperties": False,
        },
        "access": "guarded_write",
    },
]

SCHEMAS_BY_NAME = {s["name"]: s for s in TOOL_SCHEMAS}


class ToolError(ValueError):
    """Raised for invalid arguments, auth errors, or disallowed operations."""


def parse_paise(value: str | int | float) -> int | None:
    """Parse rupees into integer paise, max 2 decimals (mirrors lib/trips.dart)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")) or value < 0:
            return None
        value = f"{value:.2f}"
    text = str(value).strip()
    if not re.fullmatch(r"\d+(?:\.\d{1,2})?", text):
        return None
    whole, _, frac = text.partition(".")
    return int(whole) * 100 + int((frac + "00")[:2])


def calendar_day(value: str | None) -> date | None:
    """Normalize a recorded feed date to a UTC calendar day."""
    if not value:
        return None
    try:
        if "T" in value or " " in value:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).date()
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def is_full(trip: dict[str, Any]) -> bool:
    limit = trip.get("guest_limit")
    return limit is not None and int(trip.get("guest_count") or 0) >= int(limit)


def trip_matches(trip: dict[str, Any], constraints: dict[str, Any]) -> bool:
    """Parity with _tripMatchesFilters in lib/community.dart."""
    city = (constraints.get("city") or "").strip().lower()
    if city and city not in (trip.get("starting_city") or "").lower():
        return False
    style = constraints.get("style")
    if style is not None and trip.get("travel_style") != style:
        return False
    if constraints.get("available_only") and is_full(trip):
        return False
    search = (constraints.get("search") or "").strip().lower()
    if search and search not in f"{trip.get('name') or ''} {trip.get('destination') or ''}".lower():
        return False
    max_paise = constraints.get("max_paise")
    if max_paise is not None:
        expected = trip.get("expected_max_paise")
        if expected is None or int(expected) > int(max_paise):
            return False
    start = calendar_day(trip.get("start_date"))
    end = calendar_day(trip.get("end_date"))
    from_day = calendar_day(constraints.get("date_from"))
    to_day = calendar_day(constraints.get("date_to"))
    if from_day is not None and (start is None or start < from_day):
        return False
    if to_day is not None and (end is None or end > to_day):
        return False
    return True


def validate_args(tool: str, args: dict[str, Any]) -> None:
    schema = SCHEMAS_BY_NAME.get(tool)
    if schema is None:
        raise ToolError(f"Unknown tool: {tool}")
    props = schema["parameters"]["properties"]
    unknown = set(args) - set(props)
    if unknown:
        raise ToolError(f"{tool}: unsupported argument(s): {', '.join(sorted(unknown))}")
    for required in schema["parameters"].get("required", []):
        if required not in args:
            raise ToolError(f"{tool}: missing required argument '{required}'")
    if "style" in args and args["style"] is not None and args["style"] not in PAYMENT_STYLES:
        raise ToolError(f"{tool}: unknown travel style '{args['style']}'")
    for key in ("date_from", "date_to"):
        if key in args and args[key] is not None and calendar_day(args[key]) is None:
            raise ToolError(f"{tool}: invalid date for {key}: {args[key]}")
    if "max_paise" in args and args["max_paise"] is not None:
        value = args["max_paise"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ToolError(f"{tool}: max_paise must be a non-negative integer")
    if "limit" in args and (isinstance(args["limit"], bool) or not isinstance(args["limit"], int) or not 1 <= args["limit"] <= PAGE_SIZE):
        raise ToolError(f"{tool}: limit must be an integer between 1 and {PAGE_SIZE}")


class RecordedSupabase:
    """Replays recorded community_trip_feed / community_trip_preview responses."""

    supports_writes = False

    def __init__(self, fixtures: Path = FIXTURES) -> None:
        self.data = json.loads(fixtures.read_text())
        self.page_size = int(self.data["page_size"])
        self.calls: list[dict[str, Any]] = []

    def rpc(self, name: str, params: dict[str, Any] | None = None) -> Any:
        params = params or {}
        self.calls.append({"rpc": name, "params": dict(params)})
        if name == "community_trip_feed":
            rows = self.data["community_trip_feed"]
            search = (params.get("p_search") or "").strip().lower()
            if search:
                rows = [r for r in rows if search in f"{r['name']} {r['destination']}".lower()]
            offset = max(0, int(params.get("p_offset") or 0))
            limit = int(params.get("p_limit") or self.data["rpc_limit"])
            return rows[offset : offset + limit]
        if name == "community_trip_preview":
            trip_id = params.get("p_trip")
            return self.data["community_trip_preview"].get(trip_id)
        if name == "get_my_trip_preferences":
            return self.data.get("my_preferences", {})
        raise ToolError(f"Unsupported RPC: {name}")


class ToolRouter:
    """Validates, dispatches and traces tool calls; owns the pending proposal gate."""

    def __init__(self, backend: RecordedSupabase | None = None, approval_store: Any = None) -> None:
        self.backend = backend or RecordedSupabase()
        self.approval_store = approval_store
        self.trace: list[dict[str, Any]] = []
        self.pending: dict[str, dict[str, Any]] = {}

    def call(self, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = dict(args or {})
        started = len(self.trace) + 1
        try:
            validate_args(tool, args)
            handler = getattr(self, f"_tool_{tool}")
            result, summary = handler(args)
            entry = {
                "step": started,
                "tool": tool,
                "args": args,
                "result": result,
                "summary": summary,
                "ok": True,
            }
        except ToolError as exc:
            entry = {"step": started, "tool": tool, "args": args, "error": str(exc), "ok": False}
        self.trace.append(entry)
        return entry

    def _save_proposal(self, proposal: dict[str, Any]) -> None:
        token = proposal["confirmation_token"]
        self.pending[token] = proposal
        if self.approval_store is not None:
            self.approval_store.save_pending(token, proposal)

    def _tool_search_trips(self, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        constraints = {k: v for k, v in args.items() if k != "limit"}
        limit = int(args.get("limit", PAGE_SIZE))
        page_size = getattr(self.backend, "page_size", PAGE_SIZE)
        matches: list[dict[str, Any]] = []
        offset = 0
        calls = 0
        while True:
            rows = self.backend.rpc(
                "community_trip_feed",
                {"p_joined": False, "p_search": constraints.get("search", ""), "p_offset": offset},
            )
            calls += 1
            for trip in (rows or [])[:page_size]:
                if trip_matches(trip, constraints):
                    matches.append(trip)
                    if len(matches) >= limit + 1:
                        break
            if len(matches) >= limit + 1 or len(rows or []) <= page_size:
                break
            offset += page_size
        has_more = len(matches) > limit
        page = matches[:limit]
        result = {
            "trips": page,
            "count": len(page),
            "has_more": has_more,
            "rpc_calls": calls,
            "filters": constraints,
        }
        if not page:
            summary = "No public trips match those filters."
        else:
            names = ", ".join(t["name"] for t in page[:3])
            summary = f"Found {len(page)} matching trip(s){' (more available)' if has_more else ''}: {names}."
        return result, summary

    def _tool_preview_trip(self, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        preview = self.backend.rpc("community_trip_preview", {"p_trip": args["trip_id"]})
        if preview is None:
            return {"trip": None}, "That trip is not publicly listed."
        return {"trip": preview}, f"Preview: {preview['name']} — {preview['destination']}."

    def _tool_get_my_trip_preferences(self, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        prefs = self.backend.rpc("get_my_trip_preferences")
        return {"preferences": prefs}, f"Saved preferences: {prefs or 'none'}."

    def _tool_check_availability(self, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        preview = self.backend.rpc("community_trip_preview", {"p_trip": args["trip_id"]})
        if preview is None:
            return {"trip_id": args["trip_id"], "available": False, "reason": "not listed"}
        limit, count = preview.get("guest_limit"), int(preview.get("guest_count") or 0)
        remaining = None if limit is None else max(0, int(limit) - count)
        full = limit is not None and remaining == 0
        summary = "No guest limit." if remaining is None else ("Trip is full." if full else f"{remaining} place(s) left.")
        return {
            "trip_id": args["trip_id"],
            "name": preview["name"],
            "guest_limit": limit,
            "guest_count": count,
            "remaining": remaining,
            "available": not full,
        }, summary

    def _tool_propose_join(self, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        availability, _ = self._tool_check_availability(args)
        if availability.get("name") is None:
            return {"proposal": None, "executed": False}, "Cannot propose joining an unlisted trip."
        if not availability["available"]:
            return {"proposal": None, "executed": False}, f"{availability['name']} is full; no join proposal created."
        token = secrets.token_hex(8)
        proposal = {
            "action": "join_trip",
            "trip_id": args["trip_id"],
            "trip_name": availability["name"],
            "consequences": "Adds you to the trip group; committing to attend remains a separate step.",
            "confirmation_token": token,
            "needs_approval": True,
            "executed": False,
        }
        self._save_proposal(proposal)
        return {"proposal": proposal, "executed": False}, (
            f"Proposal ready: join {availability['name']}. Awaiting explicit approval (no write performed)."
        )

    def _tool_propose_commit(self, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        preview = self.backend.rpc("community_trip_preview", {"p_trip": args["trip_id"]})
        if preview is None:
            return {"proposal": None, "executed": False}, "Cannot propose committing to an unlisted trip."
        token = secrets.token_hex(8)
        proposal = {
            "action": "commit_attendance",
            "trip_id": args["trip_id"],
            "trip_name": preview["name"],
            "consequences": "Counts you as committed to attend; withdrawal before completion is tracked separately.",
            "confirmation_token": token,
            "needs_approval": True,
            "executed": False,
        }
        self._save_proposal(proposal)
        return {"proposal": proposal, "executed": False}, (
            f"Proposal ready: commit to {preview['name']}. Awaiting explicit approval (no write performed)."
        )

    def _tool_execute_pending_action(self, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        token = args["confirmation_token"]
        if not args.get("approved"):
            raise ToolError("Explicit approval is required before executing a pending action")
        store = self.approval_store
        if store is not None:
            previous = store.get_execution(token)
            if previous is not None:
                return {
                    "proposal": previous.get("proposal") or {},
                    "approved": True,
                    "executed": bool(previous.get("executed")),
                    "mode": previous.get("mode"),
                    "idempotent_replay": True,
                    "execution": previous.get("execution"),
                }, "Already executed with this confirmation token; no duplicate write."

        proposal = self.pending.get(token)
        if proposal is None and store is not None:
            proposal = store.get_pending(token)
        if proposal is None:
            raise ToolError("Unknown or already-used confirmation token")

        if getattr(self.backend, "supports_writes", False):
            execution = self.backend.execute_proposal(proposal["action"], proposal["trip_id"])
            record = {
                "confirmation_token": token,
                "proposal": proposal,
                "approved": True,
                "executed": True,
                "mode": "live",
                "execution": execution,
                "executed_at": datetime.now(timezone.utc).isoformat(),
            }
            if store is not None:
                store.record_execution(token, record)
                store.consume_pending(token)
            self.pending.pop(token, None)
            return {
                "proposal": proposal,
                "approved": True,
                "executed": True,
                "mode": "live",
                "idempotency_key": token,
                "execution": execution,
            }, f"Approved and executed {proposal['action']} for {proposal['trip_name']} under the user's JWT."

        record = {
            "confirmation_token": token,
            "proposal": proposal,
            "approved": True,
            "executed": False,
            "mode": "mock",
            "execution": None,
            "executed_at": datetime.now(timezone.utc).isoformat(),
        }
        self.pending.pop(token, None)
        if store is not None:
            store.record_execution(token, record)
            store.consume_pending(token)
        return {
            "proposal": proposal,
            "approved": True,
            "executed": False,
            "mode": "mock",
            "reason": "M1 has no write backend; approval gate and token flow verified without side effects.",
        }, "Approval verified; no write executed in M1 mock mode."


def goal_to_args(goal: str) -> dict[str, Any]:
    """Deterministic M1 constraint parser used by the CLI demo (no LLM yet)."""
    text = goal.lower()
    constraints: dict[str, Any] = {}
    for style in PAYMENT_STYLES:
        if style in text:
            constraints["style"] = style
            break
    m = re.search(r"from\s+([a-z]+)", text)
    if m:
        constraints["city"] = m.group(1)
    m = re.search(r"(?:under|below|up to)\s*₹?\s*([\d,]+(?:\.\d{1,2})?)", text)
    if m:
        constraints["max_paise"] = parse_paise(m.group(1).replace(",", ""))
    m = re.search(r"(\d{4}-\d{2}-\d{2})\s*(?:to|through|-)\s*(\d{4}-\d{2}-\d{2})", text)
    if m:
        constraints["date_from"], constraints["date_to"] = m.group(1), m.group(2)
    if "available" in text or "places left" in text or "space" in text:
        constraints["available_only"] = True
    return constraints


def wrap_tool_output(entry: dict[str, Any]) -> str:
    """M2-boundary helper: mark tool output as untrusted data for the LLM."""
    return f"<tool_output tool=\"{entry['tool']}\" trust=\"untrusted-data\">\n{json.dumps(entry.get('result'))}\n</tool_output>"
