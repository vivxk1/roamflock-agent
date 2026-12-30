"""CLI runner for the RoamFlock Trip Agent (M1 tools, M2 loop/state, M3 live writes)."""

from __future__ import annotations

import argparse
import json

from agent_loop import AgentLoop, SessionStore, make_provider
from agent_tools import TOOL_SCHEMAS, ToolError, ToolRouter, goal_to_args
from supabase_client import SupabaseBackend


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
        print(
            f"      token={result['proposal']['confirmation_token']} "
            f"needs_approval=True executed={result.get('executed', False)}"
        )
    elif "execution" in result and result["execution"]:
        print(f"      execution={json.dumps(result['execution'])}")


def main() -> None:
    parser = argparse.ArgumentParser(description="RoamFlock Trip Agent — tools, loop, and guarded live writes")
    parser.add_argument("--live", action="store_true", help="Use live Supabase RPCs with ROAMFLOCK_USER_JWT")
    parser.add_argument("--auth-check", action="store_true", help="Validate the user JWT against Supabase Auth")
    parser.add_argument("--approve", metavar="TOKEN", help="Execute one pending proposal after explicit approval (requires --live)")
    parser.add_argument("--pending", action="store_true", help="List pending approval tokens in the state DB")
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

    needs_store = any(
        (
            opts.run,
            opts.sessions,
            opts.trace,
            opts.m2_demo,
            opts.approve,
            opts.pending,
            opts.live,
        )
    )
    store = SessionStore(opts.state) if needs_store else None

    try:
        backend = SupabaseBackend() if opts.live else None
    except ToolError as exc:
        print(f"ERROR: {exc}")
        return

    if opts.auth_check:
        if backend is None:
            print("ERROR: --auth-check requires --live")
            return
        try:
            print("Auth OK:", json.dumps(backend.whoami()))
        except ToolError as exc:
            print(f"ERROR: {exc}")
        return

    if opts.pending:
        with store.connection() as db:
            rows = db.execute(
                "select token, proposal, created_at from pending_actions order by created_at desc"
            ).fetchall()
        if not rows:
            print("No pending approvals.")
        for row in rows:
            proposal = json.loads(row["proposal"])
            print(
                f"{row['token']}  {proposal['action']}  "
                f"{proposal['trip_name']}  {row['created_at']}"
            )
        return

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
        router = ToolRouter(backend, approval_store=store)
        loop = AgentLoop(store, router=router, provider=provider)
        goals = (
            [opts.run]
            if opts.run
            else [
                "Relaxed trips from Mumbai under ₹6,000 in Jan 2027",
                "Find trips with places left and join Kochi Backwaters",
            ]
        )
        mode = "LIVE Supabase (user JWT)" if backend else "M1 recorded fixtures"
        print(f"=== RoamFlock Trip Agent — provider: {provider.name} | backend: {mode} ===")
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

    if opts.approve:
        if backend is None:
            print("ERROR: --approve requires --live; a live write backend is mandatory")
            return
        router = ToolRouter(backend, approval_store=store)
        show(router.call("execute_pending_action", {"confirmation_token": opts.approve, "approved": True}))
        return

    router = ToolRouter(backend, approval_store=store)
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
