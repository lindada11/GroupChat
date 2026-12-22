"""Account and quota probes stay bounded and never expose CLI raw output."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from server.harness_accounts import inspect_harness_accounts


class FakeInstallations:
    def __init__(self):
        self.rows = {
            "codex": SimpleNamespace(status="available", argv_prefix=["codex"]),
            "agy": SimpleNamespace(status="available", argv_prefix=["agy"]),
        }

    def get(self, backend):
        return self.rows.get(backend)


class HarnessAccountTests(unittest.IsolatedAsyncioTestCase):
    async def test_codex_auth_mode_is_reported_without_guessing_plan(self):
        async def run(argv):
            if argv == ["codex", "login", "status"]:
                return 0, "", "Logged in using ChatGPT\n"
            self.assertEqual(argv, ["agy", "usage", "--json"])
            return 0, "{\"status\":\"SUCCESS\",\"command\":{\"data\":{\"groups\":[]}}}", ""

        with patch("server.harness_accounts._run_command", run):
            rows = await inspect_harness_accounts(FakeInstallations())

        codex = next(row for row in rows if row["backend"] == "codex")
        self.assertEqual(codex["status"], "authenticated")
        self.assertEqual(codex["auth_mode"], "ChatGPT")
        self.assertFalse(codex["plan"]["known"])
        self.assertEqual(codex["quota"], [])

    async def test_antigravity_usage_returns_quota_buckets(self):
        async def run(argv):
            if argv == ["agy", "usage", "--json"]:
                return 0, (
                '{"status":"SUCCESS","command":{"data":{"groups":['
                '{"name":"Gemini Models","buckets":['
                '{"name":"Weekly Limit Remaining","window":"weekly",'
                '"remaining_fraction":0.8,"reset_time":"2026-12-21T05:10:39Z"}'
                ']}'
                ']}}}'
                ), ""
            self.assertEqual(argv, ["codex", "login", "status"])
            return 0, "Logged in using ChatGPT\n", ""

        with patch("server.harness_accounts._run_command", run):
            rows = await inspect_harness_accounts(FakeInstallations())

        agy = next(row for row in rows if row["backend"] == "agy")
        self.assertEqual(agy["status"], "authenticated")
        self.assertEqual(agy["quota"][0]["group"], "Gemini Models")
        self.assertEqual(agy["quota"][0]["remaining_percent"], 80.0)
        self.assertEqual(agy["plan"]["known"], False)
