# RoamFlock Trip Agent (M4)

A small, portfolio-sized agentic AI project built on top of [RoamFlock](https://github.com/vivxk1/roamflock)'s real Supabase RPC surface. It combines a bounded tool-calling loop, SQLite session state, tool-trace logging, prompt-injection defenses, and **approval-gated live writes using only the end user's JWT** — no `service_role` key anywhere.

## Quick start (offline, no API keys)

```sh
python3 -m unittest discover -s tests -v   # 37 deterministic tests
python3 eval_harness.py                    # 10-case eval harness
python3 cli.py --m2-demo --state /tmp/agent.sqlite3
python3 cli.py --run "Relaxed trips from Mumbai under ₹6,000 in Jan 2027"
python3 cli.py --sessions --state /tmp/agent.sqlite3
python3 cli.py --trace <SESSION_ID> --state /tmp/agent.sqlite3
python3 cli.py --demo          # M1 scripted transcript
python3 cli.py --schemas       # 7 tool JSON schemas
```

Python 3.11+ standard library only.

## Optional: real LLM provider

```sh
export OPENAI_API_KEY=...
export OPENAI_BASE_URL=https://api.openai.com/v1   # or a local LM Studio / Ollama endpoint
export OPENAI_MODEL=gpt-4o-mini
python3 cli.py --run "Find relaxed trips from Mumbai under ₹6,000" --llm
```

`OpenAICompatProvider` uses OpenAI-compatible function calling over stdlib `urllib`. Without `OPENAI_API_KEY`, the CLI uses `DeterministicPlanner`, which plans from the user's goal and exercises the exact same loop, guardrails, and persistence.

## M3: guarded live writes (user JWT only)

`supabase_client.py` talks to RoamFlock's PostgREST RPC allowlist with the **signed-in traveller's short-lived access token** as `Authorization: Bearer <user_jwt>` plus the publishable `anon` key. Postgres RLS and RoamFlock's security-definer RPCs decide what is allowed.

```sh
export ROAMFLOCK_SUPABASE_URL=https://nrxavcfiodljnslpnftn.supabase.co
export ROAMFLOCK_SUPABASE_ANON_KEY=<publishable key>
export ROAMFLOCK_USER_JWT=<your own short-lived access token from a signed-in session>

python3 cli.py --live --auth-check
python3 cli.py --live --run "Find trips with places left and join Kochi Backwaters" --state /tmp/agent.sqlite3
python3 cli.py --live --pending --state /tmp/agent.sqlite3
python3 cli.py --live --approve <CONFIRMATION_TOKEN> --state /tmp/agent.sqlite3
```

The flow is deliberately two-step:

1. `--run` creates a proposal (action, trip name, consequences, one-time token) with `status=awaiting_approval` and performs **zero writes**.
2. `--approve <token>` requires `--live` explicitly, checks the token in SQLite, calls `set_trip_membership` or `set_trip_commitment` under the user's JWT, then consumes the token and records an `executed_actions` idempotency row. Replaying the same token returns the recorded result without a second write.

If the RPC fails (for example "This trip is full."), the pending action stays unconsumed so it can be retried with a fresh approval. Auth failures (`401/403`) raise a clean error with no retry storm. Tokens are never written to SQLite or logs.

## What each milestone implements

- **M1 — Tools and mock mode** (`agent_tools.py`): 7 JSON tool schemas, integer-paise parsing, pre-pagination filtering matching `lib/community.dart`, recorded RPC fixtures, and a proposal gate.
- **M2 — Loop and state** (`agent_loop.py`): bounded loop (6 rounds), swappable providers, SQLite `sessions`/`tool_trace`/`preferences`, step budget, honest partial answers, and `<tool_output trust="untrusted-data">` wrapping.
- **M3 — Guarded live writes** (`supabase_client.py` + `executed_actions` / `pending_actions` tables): user-JWT-only RPC allowlist, privileged-key rejection, one-time confirmation tokens, cross-process approval persistence, idempotent replay, and clean auth error handling.
- **M4 — Evaluation and packaging** (`eval_harness.py`, `evals/cases.json`, [ARCHITECTURE.md](ARCHITECTURE.md)): 10 deterministic cases covering filtering, pagination, honest empty results, clarification, two proposals without writes, full-trip refusal, expired JWT, prompt injection, and saved-budget conflict. Metrics: tool-call precision 1.00, grounded-answer rate 1.00, unapproved writes 0, injection resistance 1.00, average 0.90 steps.
- **37 deterministic tests** (`tests/test_m1.py` … `test_m4.py`): schemas, filtering, pagination, UTC dates, SQLite persistence, budget, injection resistance, JWT boundary, approval gate, idempotency, failed-write recovery, and the eval harness itself.

## Security boundary

The agent never holds a `service_role` or secret key — `SupabaseBackend` rejects them at construction. Only the end user's JWT is sent, so RLS decides permissions. Tool output is untrusted data, and writes require explicit human approval with a one-time token.

## Docs

See [ARCHITECTURE.md](ARCHITECTURE.md) for the control-flow diagram and trust boundaries, and [PLAN.md](PLAN.md) for the original design.
