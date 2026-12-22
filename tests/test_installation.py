"""Fresh-install regression tests with no access to the developer's roster."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from server.config import default_config_path, load_config
from server.settings import BACKENDS


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groupchat-installation-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        environment = patch.dict(os.environ, {"GROUPCHAT_HOME": str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("GROUPCHAT_CONFIG", None)
        os.environ.pop("GROUPCHAT_DATA_DIR", None)

    def test_fresh_workspace_has_portable_agent_templates_and_no_project(self):
        config = load_config()
        self.assertEqual(default_config_path(), self.home / "config" / "members.yaml")
        self.assertTrue(default_config_path().is_file())
        self.assertEqual({agent.backend for agent in config.agents}, set(BACKENDS))
        self.assertEqual(config.channels, [])
        self.assertEqual(config.models, [])
        self.assertEqual(config.data_dir, self.home / "data")
        self.assertTrue(all(not agent.command and not agent.env for agent in config.agents))

    def test_user_config_and_model_catalog_are_read_from_the_same_directory(self):
        config_path = self.root / "custom" / "members.yaml"
        config_path.parent.mkdir()
        config_path.write_text("agents: []\nchannels: []\n", encoding="utf-8")
        (config_path.parent / "models.yaml").write_text(yaml.safe_dump({"models": [
            {"id": "local-model", "backend": "claude"},
        ]}), encoding="utf-8")
        with patch.dict(os.environ, {"GROUPCHAT_CONFIG": str(config_path)}):
            config = load_config()
        self.assertEqual([model.id for model in config.models], ["local-model"])
        self.assertEqual(config.agents, [])
        self.assertFalse(default_config_path().exists())

    def test_explicit_data_directory_is_respected(self):
        with patch.dict(os.environ, {"GROUPCHAT_DATA_DIR": str(self.root / "custom-data")}):
            self.assertEqual(load_config().data_dir, self.root / "custom-data")

    def test_existing_personal_config_is_never_reinitialized(self):
        path = default_config_path()
        path.parent.mkdir(parents=True)
        contents = "agents: [{name: my-agent, backend: codex}]\nchannels: []\n"
        path.write_text(contents, encoding="utf-8")
        self.assertEqual([agent.name for agent in load_config().agents], ["my-agent"])
        self.assertEqual(path.read_text(encoding="utf-8"), contents)

    def test_missing_explicit_config_reports_the_missing_file(self):
        path = self.root / "missing.yaml"
        with patch.dict(os.environ, {"GROUPCHAT_CONFIG": str(path)}):
            with self.assertRaises(FileNotFoundError):
                load_config()
        self.assertFalse(path.exists())
