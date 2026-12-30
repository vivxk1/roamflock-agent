"""M3 tests: user-JWT-only live backend, one-time approval tokens, idempotency."""

from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_loop import SessionStore
from agent_tools import ToolError, ToolRouter
from supabase_client import SupabaseBackend


def fake_jwt(role: str = "authenticated") -> str:
    def segment(obj: dict) -> str:
        raw = json.dumps(obj).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{segment({'alg': 'HS256'})}.{segment({'role': role, 'sub': 'user-1'})}.signature"


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class M3BackendTests(unittest.TestCase):
    def test_requires_user_jwt_and_rejects_privileged_keys(self) -> None:
        env = {
            "ROAMFLOCK_SUPABASE_ANON_KEY": "sb_publishable_test_key",
            "ROAMFLOCK_USER_JWT": "",
        }
        with mock.patch.dict("os.environ", env, clear=False):
            with self.assertRaisesRegex(ToolError, "ROAMFLOCK_USER_JWT is required"):
                SupabaseBackend()
        env["ROAMFLOCK_USER_JWT"] = "sb_secret_privileged_key"
        with mock.patch.dict("os.environ", env, clear=False):
            with self.assertRaisesRegex(ToolError, "Refusing privileged key"):
                SupabaseBackend()
        env["ROAMFLOCK_USER_JWT"] = fake_jwt("service_role")
        with mock.patch.dict("os.environ", env, clear=False):
            with self.assertRaisesRegex(ToolError, "Refusing service_role JWT"):
                SupabaseBackend()

    def test_allowlist_blocks_unknown_rpcs_without_network(self) -> None:
        backend = SupabaseBackend(fake_jwt(), anon_key="sb_publishable_test_key")
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaisesRegex(ToolError, "RPC not allowed"):
                backend.rpc("delete_everything", {})
            urlopen.assert_not_called()

    def test_rpc_sends_user_jwt_and_never_service_role(self) -> None:
        backend = SupabaseBackend(fake_jwt(), anon_key="sb_publishable_test_key")
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(b'[]')) as urlopen:
            rows = backend.rpc("community_trip_feed", {"p_joined": False, "p_search": "", "p_offset": 0})
            self.assertEqual(rows, [])
            req = urlopen.call_args.args[0]
            self.assertEqual(req.get_header("Authorization"), "Bearer " + backend.user_jwt)
            self.assertEqual(req.get_header("Apikey"), "sb_publishable_test_key")
            self.assertIn("/rest/v1/rpc/community_trip_feed", req.full_url)

    def test_auth_failure_maps_to_clean_error_with_no_retry(self) -> None:
        import urllib.error

        backend = SupabaseBackend(fake_jwt(), anon_key="sb_publishable_test_key")
        err = urllib.error.HTTPError(
            "https://example.test/rpc", 401, "Unauthorized", {},
            io.BytesIO(b'{"code":"42501","message":"permission denied"}'),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err) as urlopen:
            with self.assertRaisesRegex(ToolError, "authorization failed"):
                backend.rpc("community_trip_preview", {"p_trip": "00000000-0000-0000-0000-000000000000"})
            self.assertEqual(urlopen.call_count, 1)

    def test_preferences_rpc_returns_empty_without_inventing_data(self) -> None:
        backend = SupabaseBackend(fake_jwt(), anon_key="sb_publishable_test_key")
        with mock.patch("urllib.request.urlopen") as urlopen:
            self.assertEqual(backend.rpc("get_my_trip_preferences"), {})
            urlopen.assert_not_called()


class M3ApprovalFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SessionStore(Path(self.tmp.name) / "state.sqlite3")
        self.backend = SupabaseBackend(fake_jwt(), anon_key="sb_publishable_test_key")
        self.trip_id = "22222222-2222-4222-8222-000000000001"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _proposal(self, action: str = "join_trip") -> dict:
        return {
            "action": action,
            "trip_id": self.trip_id,
            "trip_name": "Kochi Backwaters",
            "consequences": "test",
            "confirmation_token": "token123",
            "needs_approval": True,
            "executed": False,
        }

    def test_approved_live_write_calls_mapped_rpc_once_and_is_idempotent(self) -> None:
        self.store.save_pending("token123", self._proposal())
        # A fresh router (simulating a separate CLI invocation) finds the pending token.
        router = ToolRouter(self.backend, approval_store=self.store)
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(b"")) as urlopen:
            denied = router.call("execute_pending_action", {"confirmation_token": "token123", "approved": False})
            self.assertFalse(denied["ok"])
            urlopen.assert_not_called()

            approved = router.call("execute_pending_action", {"confirmation_token": "token123", "approved": True})
            self.assertTrue(approved["ok"])
            self.assertTrue(approved["result"]["executed"])
            self.assertEqual(approved["result"]["mode"], "live")
            self.assertEqual(urlopen.call_count, 1)
            req = urlopen.call_args.args[0]
            self.assertIn("/rest/v1/rpc/set_trip_membership", req.full_url)
            self.assertEqual(
                json.loads(req.data),
                {"p_trip": self.trip_id, "p_join": True},
            )

            # Replay with the same one-time token must not write again.
            replay = router.call("execute_pending_action", {"confirmation_token": "token123", "approved": True})
            self.assertTrue(replay["ok"])
            self.assertTrue(replay["result"]["idempotent_replay"])
            self.assertEqual(urlopen.call_count, 1)

        self.assertIsNone(self.store.get_pending("token123"))
        self.assertIsNotNone(self.store.get_execution("token123"))

    def test_commit_proposal_maps_to_set_trip_commitment(self) -> None:
        self.store.save_pending("committok", self._proposal("commit_attendance"))
        router = ToolRouter(self.backend, approval_store=self.store)
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(b"")) as urlopen:
            result = router.call("execute_pending_action", {"confirmation_token": "committok", "approved": True})
            self.assertTrue(result["result"]["executed"])
            req = urlopen.call_args.args[0]
            self.assertIn("/rest/v1/rpc/set_trip_commitment", req.full_url)
            self.assertEqual(json.loads(req.data), {"p_trip": self.trip_id, "p_commit": True})

    def test_failed_write_keeps_pending_action_for_retry(self) -> None:
        import urllib.error

        self.store.save_pending("retrytok", self._proposal())
        router = ToolRouter(self.backend, approval_store=self.store)
        err = urllib.error.HTTPError(
            "https://example.test/rpc", 400, "Bad Request", {},
            io.BytesIO(b'{"message":"This trip is full."}'),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err):
            result = router.call("execute_pending_action", {"confirmation_token": "retrytok", "approved": True})
            self.assertFalse(result["ok"])
            self.assertIn("This trip is full.", result["error"])
        self.assertIsNotNone(self.store.get_pending("retrytok"))
        self.assertIsNone(self.store.get_execution("retrytok"))


class M3CliTests(unittest.TestCase):
    def test_approve_requires_live_flag(self) -> None:
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, str(root / "cli.py"), "--approve", "token123"],
            capture_output=True,
            text=True,
            cwd=root,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("--live", proc.stdout)


if __name__ == "__main__":
    unittest.main()
