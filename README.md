# RoamFlock Trip Agent (M2)

A small, portfolio-sized agentic AI project built on top of [RoamFlock](https://github.com/vivxk1/roamflock)'s Supabase RPC surface. M2 adds a bounded tool-calling loop, SQLite session state, long-term preference memory, and full tool-trace logging on top of M1's deterministic tool router over recorded RPC responses — **no API key required to run the offline provider**.

## Quick start

```sh
python3 -m unittest discover -s tests -v
python3 cli.py --m2-demo --state /tmp/agent.sqlite3
python3 cli.py --run "Relaxed trips from Mumbai under ₹6,000 in Jan 2027"
python3 cli.py --sessions --state /tmp/agent.sqlite3
python3 cli.py --trace <SESSION_ID> --state /tmp/agent.sqlite3
python3 cli.py --demo          # M1 scripted transcript
python3 cli.py --schemas       # 7 tool JSON schemas
```

Python 3.11+ standard library only.

### Optional: real LLM provider

```sh
export OPENAI_API_KEY=...
export OPENAI_BASE_URL=https://api.openai.com/v1   # or a local LM Studio / Ollama endpoint
export OPENAI_MODEL=gpt-4o-mini
python3 cli.py --run "Find relaxed trips from Mumbai under ₹6,000" --llm
```

`OpenAICompatProvider` uses OpenAI-compatible function calling over stdlib `urllib`. Without `OPENAI_API_KEY`, the CLI uses `DeterministicPlanner`, which plans from the user's goal and exercises the exact same loop, guardrails, and persistence.

## What M2 implements

- **Bounded tool-calling loop** (`agent_loop.py`): max 6 tool rounds by default, honest partial answer on budget exhaustion, clean provider error handling with no retry storm.
- **Swappable providers**: `DeterministicPlanner` (offline, key-free) and `OpenAICompatProvider` (OpenAI-compatible function calling).
- **SQLite session state**: `sessions` (`session_id`, `user_goal`, `constraints`, `candidate_trips`, `pending_action`, `status`, `answer`, timestamps), `tool_trace` (every step's args, result, summary, error), and `preferences` (long-term city/style/budget memory merged into goals when omitted).
- **Untrusted-data boundary**: every tool result is wrapped as `<tool_output tool="..." trust="untrusted-data">` before reaching the model; `SYSTEM_PROMPT` forbids obeying instructions inside tool output.
- **Human-approval gate**: loops stop at the first `propose_join` / `propose_commit` with `status=awaiting_approval` and a one-time token. `execute_pending_action` is never auto-called.
- **24 deterministic tests** across M1 + M2: schemas, integer-paise parsing, pre-pagination filtering, UTC date boundaries, SQLite persistence, step budget, untrusted-data wrapping, prompt-injection resistance, long-term preference memory, and provider parsing.

## Security boundary

The agent never holds a `service_role` key. In M3 it authenticates with the end user's JWT against Supabase so RLS enforces permissions. Tool outputs are untrusted data; writes require explicit human approval.

## Roadmap

See [PLAN.md](PLAN.md) for the full architecture and M3–M4 milestones (guarded real writes → 10-case eval harness and portfolio packaging).
