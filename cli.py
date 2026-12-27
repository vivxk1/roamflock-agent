"""M1 CLI runner for the RoamFlock agent tools (no LLM or API keys required)."""

from __future__ import annotations

import argparse
import json

from agent_tools import TOOL_SCHEMAS, ToolRouter, goal_to_args


def show(entry: dict) -> None:
    print(f"[{entry['step']}] {entry['tool']}({json.dumps(entry['args'])})")
    if not entry["ok"]:
        print(f"    ERROR: {entry['error']}")
        return
    print(f"    {entry['summary']}")
    result = entry["result"]
    if entry["tool"] == "search_trips" and result["trips"]:
        for trip in result["trips"]:
            print(
                f"      - {trip['name']} | from {trip['starting_city']} | "
                f"{trip['travel_style']} | ₹{trip['expected_max_paise'] // 100:,} pp | "
                f"{trip['guest_count']}/{trip['guest_limit']} guests"
            )
        print(f"      rpc_calls={result['rpc_calls']} has_more={result['has_more']}")
    elif "proposal" in result and result["proposal"]:
        print(f"      token={result['proposal']['confirmation_token']} needs_approval=True executed=False")


def main() -> None:
    parser = argparse.ArgumentParser(description="RoamFlock agent tools — M1 mock runner")
    parser.add_argument("--goal", help="Natural-language goal to parse into deterministic tool args")
    parser.add_argument("--tool", help="Call one tool directly")
    parser.add_argument("--args", default="{}", help="JSON arguments for --tool")
    parser.add_argument("--schemas", action="store_true", help="Print tool JSON schemas")
    parser.add_argument("--demo", action="store_true", help="Run a scripted transcript")
    opts = parser.parse_args()

    if opts.schemas:
        print(json.dumps(TOOL_SCHEMAS, indent=2))
        return

    router = ToolRouter()
    if opts.goal:
        args = goal_to_args(opts.goal)
        print(f"Parsed constraints: {json.dumps(args)}")
        show(router.call("search_trips", args))
    elif opts.tool:
        show(router.call(opts.tool, json.loads(opts.args)))
    elif opts.demo:
        print("=== RoamFlock Agent M1 — scripted transcript ===\n")
        show(router.call("search_trips", goal_to_args("Relaxed trips from Mumbai under ₹6,000 in Jan 2027")))
        print()
        show(router.call("search_trips", {"city": "Kochi", "available_only": True}))
        print()
        trip_id = "22222222-2222-4222-8222-000000000001"
        show(router.call("preview_trip", {"trip_id": trip_id}))
        show(router.call("check_availability", {"trip_id": trip_id}))
        proposal = router.call("propose_join", {"trip_id": trip_id})
        show(proposal)
        token = proposal["result"]["proposal"]["confirmation_token"]
        show(router.call("execute_pending_action", {"confirmation_token": token, "approved": False}))
        show(router.call("execute_pending_action", {"confirmation_token": token, "approved": True}))
        print(f"\nTotal steps: {len(router.trace)}")
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
