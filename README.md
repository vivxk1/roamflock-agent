# RoamFlock Trip Agent (M1)

A small, portfolio-sized agentic AI project built on top of [RoamFlock](https://github.com/vivxk1/roamflock)'s real Supabase RPC surface. This repository is **M1: tool schemas + deterministic router over recorded RPC responses**, with no LLM calls and no API keys required.

## Why it exists

Turns "learning agentic AI by building it" into a concrete artifact: tool calling, pre-pagination filtering, bounded state/trace, and an explicit human-approval gate for writes — reusing RoamFlock's own authorization model instead of inventing a new product.

## Quick start

```sh
python3 -m unittest discover -s tests -v
python3 cli.py --demo
python3 cli.py --goal "Relaxed trips from Mumbai under ₹6,000 in Jan 2027"
python3 cli.py --schemas
```

No dependencies beyond Python 3.11+.

## What M1 implements

- **7 JSON tool schemas** (`agent_tools.py`): `search_trips`, `preview_trip`, `get_my_trip_preferences`, `check_availability`, `propose_join`, `propose_commit`, `execute_pending_action`.
- **Filter-before-pagination parity** with `lib/community.dart`: starting city substring, travel style, availability, integer-paise max budget (max 2 decimals), UTC calendar-day date boundaries, and search. Fetches recorded `community_trip_feed` pages (20 per page, 21-row RPC limit) until matches are exhausted.
- **Approval gate**: write tools only create proposals with one-time confirmation tokens. `execute_pending_action` refuses without `approved: true`, and even with approval performs **no write** in M1 mock mode.
- **Untrusted-data boundary**: `wrap_tool_output()` wraps tool results as data for the M2 LLM loop; trip names are never treated as instructions.
- **Full tool trace** on every `ToolRouter.call()`.
- **12 deterministic unit tests** covering schemas, budget parsing, page-2 pagination, date boundaries, availability, honest empty results, two-step proposals, full trips, prompt injection, auth errors, and private trips.

## Security boundary

The agent never holds a `service_role` key. In later milestones it uses the end user's JWT against Supabase so RLS enforces permissions. Tool outputs are untrusted data; writes require explicit human approval.

## Roadmap

See [PLAN.md](PLAN.md) for the full architecture and M2–M4 milestones (LLM loop + SQLite state → guarded real writes → 10-case eval harness).
