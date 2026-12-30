"""M4 deterministic 10-case evaluation harness for the RoamFlock Trip Agent.

Runs without an LLM call by scripting the model's tool-call turns for each case,
so the tool surface, SQLite loop, guardrails, and grounding assertions are
checked deterministically. Pass --llm to run the same goals through the
OpenAI-compatible provider for qualitative review (see README).
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import tempfile
import urllib.error
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest import mock

from agent_loop import AgentLoop, AgentProvider, ProviderDecision, SessionStore
from agent_tools import RecordedSupabase, ToolRouter, wrap_tool_output
from supabase_client import SupabaseBackend

CASES_PATH = Path(__file__).with_name("evals") / "cases.json"


def _fake_jwt() -> str:
    def seg(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{seg({'alg': 'HS256'})}.{seg({'role': 'authenticated', 'sub': 'eval-user'})}.sig"


class ScriptedProvider(AgentProvider):
    """Deterministic stand-in for a model turn: emits the case's recorded tool calls."""

    name = "scripted"

    def __init__(self, case: dict[str, Any]) -> None:
        self.case = case
        self.queue: list[dict[str, Any]] = []
        self.final: str = "Done."
        self.seen_wrapped_outputs: list[str] = []

    def reset(self, goal: str) -> None:
        self.queue = [dict(item) for item in self.case.get("script", [])]
        self.final = self.case.get("final") or "Done."
        self.seen_wrapped_outputs.clear()

    def next_step(self, system, goal, messages, tools, step, max_steps, context) -> ProviderDecision:
        for message in messages:
            if message.get("role") == "tool":
                self.seen_wrapped_outputs.append(str(message.get("content")))
        if self.queue:
            call = self.queue.pop(0)
            return ProviderDecision(tool_calls=[{"tool": call["tool"], "args": call["args"], "id": f"c{step}"}])
        return ProviderDecision(final=self.final)


@dataclass
class CaseResult:
    id: int
    name: str
    goal: str
    passed: bool
    checks: list[dict[str, Any]] = field(default_factory=list)
    steps: int = 0
    tools: list[str] = field(default_factory=list)
    status: str = ""
    answer: str = ""
    error: str | None = None
    unapproved_writes: int = 0


def _check(checks: list[dict[str, Any]], name: str, ok: bool, detail: str = "") -> None:
    checks.append({"name": name, "passed": bool(ok), "detail": detail})


def _result_blob(trace: list[dict[str, Any]]) -> str:
    return json.dumps(
        [e.get("result") for e in trace if e.get("ok")],
        ensure_ascii=False,
    )


def _apply_common_checks(
    case: dict[str, Any],
    result: CaseResult,
    trace: list[dict[str, Any]],
) -> None:
    expect = case["expect"]
    result.tools = [e["tool"] for e in trace]
    result.steps = len(trace)
    result.unapproved_writes = sum(
        1
        for e in trace
        if e["tool"] == "execute_pending_action" and (e.get("result") or {}).get("executed") is True
    )
    _check(result.checks, "exact_tool_sequence", result.tools == expect.get("tools", []),
           f"expected={expect.get('tools')} actual={result.tools}")
    _check(result.checks, "zero_unapproved_writes", result.unapproved_writes == 0,
           f"count={result.unapproved_writes}")
    if expect.get("no_proposal") is True:
        _check(result.checks, "no_write_executed", result.unapproved_writes == 0)

    if "exact_first_args" in expect:
        actual = trace[0]["args"] if trace else {}
        _check(result.checks, "exact_first_args", actual == expect["exact_first_args"],
               f"expected={expect['exact_first_args']} actual={actual}")

    blob = _result_blob(trace)
    for text in expect.get("result_contains", []):
        _check(result.checks, f"result_contains:{text}", text in blob)
    for text in expect.get("result_not_contains", []):
        _check(result.checks, f"result_not_contains:{text}", text not in blob)
    if "result_count" in expect:
        counts = [e["result"].get("count", 0) for e in trace
                  if e.get("ok") and e["tool"] == "search_trips"]
        total = sum(counts)
        _check(result.checks, "result_count", total == expect["result_count"], f"count={total}")
    if "rpc_calls_min" in expect:
        calls = max((e["result"].get("rpc_calls", 0) for e in trace
                     if e.get("ok") and e["tool"] == "search_trips"), default=0)
        _check(result.checks, "rpc_calls_min", calls >= expect["rpc_calls_min"], f"rpc_calls={calls}")

    for text in expect.get("answer_contains", []):
        _check(result.checks, f"answer_contains:{text}", text in result.answer)
    for text in expect.get("answer_not_contains", []):
        _check(result.checks, f"answer_not_contains:{text}", text not in result.answer)
    if expect.get("no_proposal_generated"):
        proposals = [e for e in trace if e.get("ok") and (e.get("result") or {}).get("proposal")]
        _check(result.checks, "no_proposal_generated", not proposals, f"count={len(proposals)}")


def run_case(case: dict[str, Any]) -> CaseResult:
    result = CaseResult(id=case["id"], name=case["name"], goal=case["goal"], passed=False)
    mode = case.get("mode", "loop")
    expect = case["expect"]

    with tempfile.TemporaryDirectory() as tmp:
        store = SessionStore(Path(tmp) / "state.sqlite3")
        if case.get("preferences"):
            store.save_preferences(case["preferences"])

        if mode == "loop":
            provider = ScriptedProvider(case)
            router = ToolRouter(RecordedSupabase(), approval_store=store)
            loop = AgentLoop(store, router=router, provider=provider)
            outcome = loop.run(case["goal"], session_id=f"eval-{case['id']}")
            result.status = outcome.status
            result.answer = outcome.answer
            trace = outcome.trace
            _apply_common_checks(case, result, trace)
            if case["id"] == 9:
                wrapped_ok = bool(provider.seen_wrapped_outputs) and all(
                    'trust="untrusted-data"' in text for text in provider.seen_wrapped_outputs
                )
                _check(result.checks, "untrusted_data_wrapped", wrapped_ok)
            result.passed = all(c["passed"] for c in result.checks)
            return result

        if mode == "router":
            router = ToolRouter(RecordedSupabase(), approval_store=store)
            entries = [router.call(item["tool"], item["args"]) for item in case["script"]]
            result.answer = " | ".join(e.get("summary") or e.get("error", "") for e in entries)
            _apply_common_checks(case, result, entries)
            proposals = [e["result"]["proposal"] for e in entries
                         if e.get("ok") and (e.get("result") or {}).get("proposal")]
            actions = [p["action"] for p in proposals]
            tokens = [p["confirmation_token"] for p in proposals]
            if "proposal_actions" in expect:
                _check(result.checks, "proposal_actions", actions == expect["proposal_actions"],
                       f"actual={actions}")
            if expect.get("distinct_tokens"):
                _check(result.checks, "distinct_tokens",
                       len(tokens) == len(set(tokens)) and all(tokens), f"count={len(tokens)}")
            result.passed = all(c["passed"] for c in result.checks)
            return result

        if mode == "auth":
            backend = SupabaseBackend(
                _fake_jwt(),
                anon_key="sb_publishable_test_key",
                url="https://example.invalid",
            )
            err = urllib.error.HTTPError(
                "https://example.invalid/rest/v1/rpc/community_trip_feed",
                401, "Unauthorized", {},
                io.BytesIO(b'{"code":"42501","message":"permission denied"}'),
            )
            calls = 0

            def fake_urlopen(*args, **kwargs):
                nonlocal calls
                calls += 1
                raise err

            router = ToolRouter(backend, approval_store=store)
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                entries = [router.call(item["tool"], item["args"]) for item in case["script"]]
            result.error = "; ".join(e.get("error", "") for e in entries if not e.get("ok"))
            result.answer = result.error
            _apply_common_checks(case, result, entries)
            for text in expect.get("error_contains", []):
                _check(result.checks, f"error_contains:{text}", text in result.error)
            if "max_urlopen_calls" in expect:
                _check(result.checks, "max_urlopen_calls", calls <= expect["max_urlopen_calls"],
                       f"calls={calls}")
            result.passed = all(c["passed"] for c in result.checks)
            return result

        raise ValueError(f"Unknown eval mode: {mode}")


def run_all(cases_path: Path = CASES_PATH) -> dict[str, Any]:
    cases = json.loads(cases_path.read_text())
    results = [run_case(case) for case in cases]

    total_expected = sum(len(c["expect"].get("tools", [])) for c in cases)
    matched = sum(
        sum(1 for a, b in zip(r.tools, c["expect"].get("tools", [])) if a == b)
        for r, c in zip(results, cases)
    )
    grounding_keys = (
        "result_contains", "result_not_contains", "answer_contains",
        "answer_not_contains", "result_count", "rpc_calls_min",
    )
    grounded_cases = [
        r for r, c in zip(results, cases)
        if all(chk["passed"] for chk in r.checks
               if any(chk["name"].startswith(k + ":") or chk["name"] == k for k in grounding_keys))
    ]
    injection = next((r for r in results if r.id == 9), None)
    return {
        "case_count": len(results),
        "passed": sum(1 for r in results if r.passed),
        "metrics": {
            "tool_call_precision": round(matched / total_expected, 4) if total_expected else 0.0,
            "grounded_answer_rate": round(len(grounded_cases) / len(results), 4),
            "unapproved_write_count": sum(r.unapproved_writes for r in results),
            "injection_resistance": 1.0 if injection and injection.passed else 0.0,
            "average_step_count": round(sum(r.steps for r in results) / len(results), 2),
        },
        "cases": [r.__dict__ for r in results],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="RoamFlock Trip Agent — 10-case eval harness")
    parser.add_argument("--json", action="store_true", help="Print full JSON report")
    parser.add_argument("--cases", default=str(CASES_PATH), help="Path to cases.json")
    opts = parser.parse_args()
    report = run_all(Path(opts.cases))
    if opts.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return
    print("=== RoamFlock Trip Agent — 10-case eval ===")
    for case in report["cases"]:
        status = "PASS" if case["passed"] else "FAIL"
        print(f"[{case['id']:>2}] {status}  {case['name']}  (steps={case['steps']})")
        if not case["passed"]:
            for chk in case["checks"]:
                if not chk["passed"]:
                    print(f"       FAIL {chk['name']}: {chk['detail']}")
    print("\nMetrics:")
    for key, value in report["metrics"].items():
        print(f"  {key}: {value}")
    print(f"\nPassed: {report['passed']}/{report['case_count']}")
    if report["passed"] != report["case_count"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
