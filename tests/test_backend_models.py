"""Per-backend model listings for the member model picker; no real CLIs are run."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server.agents import models


class BackendModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-models-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runs = self.root / "runs.txt"
        models._cache.clear()
        self.addCleanup(models._cache.clear)

    def cli(self, name, body):
        script_body = f"import sys\nopen({str(self.runs)!r}, 'a').write({name!r} + '\\n')\n{body}\n"
        if sys.platform == "win32":
            py_file = self.root / f"{name}_stub.py"
            py_file.write_text(script_body, encoding="utf-8")
            cmd_file = self.root / f"{name}.cmd"
            cmd_file.write_text(f'@echo off\r\n"{sys.executable}" "{py_file}" %*\r\n', encoding="utf-8")
            return SimpleNamespace(executable=str(cmd_file))
        path = self.root / name
        path.write_text(f"#!{sys.executable}\n" + script_body, encoding="utf-8")
        path.chmod(0o755)
        return SimpleNamespace(executable=str(path))

    async def test_codex_catalog_keeps_listed_models_in_priority_order(self):
        cli = self.cli("codex", "import json; print(json.dumps({'models': ["
                        "{'slug': 'hidden', 'display_name': 'Hidden', 'visibility': 'hidden', 'priority': 0},"
                        "{'slug': 'gpt-b', 'display_name': 'GPT B', 'visibility': 'list', 'priority': 2},"
                        "{'slug': 'gpt-a', 'display_name': 'GPT A', 'visibility': 'list', 'priority': 1}]}))")
        rows, error = await models.list_cli_models("codex", cli)
        self.assertEqual(error, "")
        self.assertEqual(rows, [{"id": "gpt-a", "label": "GPT A"}, {"id": "gpt-b", "label": "GPT B"}])

    async def test_pi_table_cursor_dashes_and_agy_tabs_are_parsed(self):
        pi = self.cli("pi", "print('provider   model        context')\n"
                           "print('anthropic  claude-x     1M')\n"
                           "print('NewAPI     glm-y        1M')")
        rows, _ = await models.list_cli_models("pi", pi)
        self.assertEqual([r["id"] for r in rows], ["anthropic/claude-x", "NewAPI/glm-y"])
        self.assertEqual(rows[0]["label"], "claude-x · anthropic")

        cursor = self.cli("agent", "print('Available models\\n')\n"
                                 "print('auto - Auto (current, default)\\n')\n"
                                 "print('grok-4.7-low - Grok 4.7 Low\\u200b\\n')")
        rows, _ = await models.list_cli_models("cursor", cursor)
        self.assertEqual(rows, [{"id": "auto", "label": "Auto (current, default)"}, {"id": "grok-4.7-low", "label": "Grok 4.7 Low"}])

        agy = self.cli("agy", "print('Fetching available models...\\n')\n"
                             "print('gemini-4-neon-high\\tGemini 4 Neon (High)\\n')\n"
                             "print('claude-opus-5-5-low\\tClaude Opus 5.5 (Low)\\n')")
        rows, _ = await models.list_cli_models("agy", agy)
        self.assertEqual(rows, [{"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)"}, {"id": "claude-opus-5-5-low", "label": "Claude Opus 5.5 (Low)"}])

    async def test_claude_offers_aliases_and_the_newest_pinned_ids_from_the_binary(self):
        binary = self.root / "claude"
        binary.write_text("claude-opus-4-1-20250805 claude-opus-4-8 claude-opus-5-5 claude-sonnet-5-5 claude-haiku-5-5 "
                          "claude-fable-5-1 claude-fable-5-2 claude-3-5-sonnet", encoding="utf-8")
        rows, error = await models.list_cli_models("claude", SimpleNamespace(executable=str(binary)))
        self.assertEqual(error, "")
        self.assertEqual([r["id"] for r in rows], [
            "fable", "opus", "sonnet", "haiku",
            "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
        ])
        self.assertEqual(rows[-1]["label"], "Haiku 5.5")

    async def test_kimi_reads_model_aliases_from_its_own_config(self):
        home = self.root / "home"
        (home / ".kimi-code").mkdir(parents=True)
        (home / ".kimi-code" / "config.toml").write_text(
            'default_model = "kimi/k3"\n[providers.kimi]\napi_key = "secret-must-not-leak"\n'
            '[models."kimi/k3"]\ndisplay_name = "Kimi K3"\n[models."kimi/kimi-for-coding"]\ndisplay_name = "Kimi For Coding"\n',
            encoding="utf-8")
        with patch.dict(os.environ, {"HOME": str(home)}):
            rows, error = await models.list_cli_models("kimi")
        self.assertEqual(error, "")
        self.assertEqual(rows, [{"id": "kimi/k3", "label": "Kimi K3"}, {"id": "kimi/kimi-for-coding", "label": "Kimi For Coding"}])
        self.assertNotIn("secret", str(rows))

    async def test_failures_are_reported_not_raised_and_results_are_cached(self):
        broken = self.cli("codex", "print('not json')")
        rows, error = await models.list_cli_models("codex", broken)
        self.assertEqual(rows, [])
        self.assertIn("JSONDecodeError", error)
        self.assertEqual(await models.list_cli_models("jiuwenswarm"), ([], ""))
        self.assertEqual(await models.list_cli_models("adapter"), ([], ""))

        for backend in ("codex", "claude", "pi", "cursor", "agy"):
            rows, error = await models.list_cli_models(backend, SimpleNamespace(executable=""))
            self.assertEqual((rows, error), ([], "CLI 尚未检测完成或未安装"))

        good = self.cli("agy", "print('m-1\\tModel 1\\n')")
        first, _ = await models.list_cli_models("agy", good)
        second, _ = await models.list_cli_models("agy", good)
        self.assertEqual(first, second)
        self.assertEqual(self.runs.read_text().split(), ["codex", "agy"])  # the cached call did not re-run the CLI


if __name__ == "__main__":
    unittest.main()
