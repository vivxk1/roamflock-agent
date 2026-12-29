"""CLI runner for the RoamFlock Trip Agent (M1 tools + M2 loop/state)."""

from __future__ import annotations

import argparse
import json

from agent_loop import AgentLoop, SessionStore, make_provider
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
    parser.add_argument("--run", metavar="GOAL", help="Run the M2 agent loop on a goal")
    parser.add_argument("--session", help="Session id for --run (default: generated)")
    parser.add_argument("--state", default=None, help="Path to the SQLite state file")
    parser.add_argument("--llm", action="store_true", help="Use OPENAI_API_KEY / OPENAI_BASE_URL provider")
    parser.add_argument("--sessions", action="store_true", help="List stored sessions")
    parser.add_argument("--trace", metavar="SESSION_ID", help="Print stored tool trace for a session")
    parser.add_argument("--m2-demo", action="store_true", help="Run two goals to show state and trace")
    opts = parser.parse_args()

    store = SessionStore(opts.state) if any(
        (opts.run, opts.sessions, opts.trace, opts.m2_demo)
    ) else None

    if opts.sessions:
        for row in store.list_sessions():
            print(f"{row['session_id']}  [{row['status']}]  {row['user_goal']}")
        return

    if opts.trace:
        session = store.get_session(opts.trace)
        if session is None:
            print(f"Unknown session: {opts.trace}")
            return
        print(json.dumps(session, indent=2, ensure_ascii=False))
        return

    if opts.run or opts.m2_demo:
        provider = make_provider(force_llm=opts.llm)
        loop = AgentLoop(store, provider=provider)
        goals = (
            [opts.run]
            if opts.run
            else [
                "Relaxed trips from Mumbai under ₹6,000 in Jan 2027",
                "Find trips with places left and join Kochi Backwaters",
            ]
        )
        print(f"=== RoamFlock Trip Agent M2 — provider: {provider.name} ===")
        for idx, goal in enumerate(goals, start=1):
            session_id = opts.session if len(goals) == 1 and opts.session else None
            result = loop.run(goal, session_id=session_id)
            print(f"\n[{idx}] Goal: {goal}")
            print(f"    Session: {result.session_id} | status={result.status} | steps={result.steps}")
            for entry in result.trace:
                print(f"    - [{entry['step']}] {entry['tool']}({json.dumps(entry['args'])}) -> {entry['summary'] or entry['error']}")
            print(f"    Answer: {result.answer}")
            if result.pending_action:
                print(f"    Pending approval: {result.pending_action['action']} token={result.pending_action['confirmation_token']} executed=False")
        print(f"\nStored sessions: {len(store.list_sessions())}")
        return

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
