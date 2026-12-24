import contextlib
import io
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from install import DEFAULT_ROUTES, LEGACY_ROUTES, install
from models import ASTRA, SOL, TERRA
from state import VERSION

CATALOG = {m:["low","medium","high"] for m in (ASTRA,SOL,TERRA)}


class Profiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.settings = self.root / ".codex/plexus.json"
        self.cfg = self.root / ".codex/config.toml"
        self.policy = self.root / ".codex/plexus-policy.json"

    def run_setup(self, **options):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            install(self.root, **options)
        return output.getvalue()

    def test_preview_and_upgrade(self):
        args = dict(catalog=CATALOG,profile="quality",budget=9000)
        preview = json.loads(self.run_setup(**args,preview=True))
        self.assertEqual(len(preview["changes"]),6)
        self.assertFalse(self.cfg.exists())
        self.run_setup(**args)
        pinned = json.loads(self.settings.read_text())
        self.assertEqual(pinned["roles"]["sol"]["effort"],"high")
        pinned["version"] = "2.12.0"
        self.settings.write_text(json.dumps(pinned))
        self.run_setup(catalog=CATALOG)
        self.assertEqual(json.loads(self.settings.read_text()),dict(pinned,version=VERSION))
        self.run_setup(check=True)

    def test_policy_limits(self):
        self.policy.parent.mkdir()
        self.policy.write_text(json.dumps({"allowed":list(CATALOG),"max_threads":1,"max_budget":1000}))
        with self.assertRaisesRegex(ValueError,"1000"):
            self.run_setup(catalog=CATALOG,budget=1001)
        self.assertFalse(self.cfg.exists())
        self.run_setup(catalog=CATALOG)
        self.assertEqual(tomllib.loads(self.cfg.read_text())["agents"]["max_concurrent_threads_per_session"],1)
        self.assertEqual(json.loads(self.settings.read_text())["budget"],1000)
        self.policy.write_text(json.dumps({"allowed":[SOL]}))
        with self.assertRaisesRegex(ValueError,"policy"):
            self.run_setup(catalog=CATALOG)

    def test_approved_fallback_persists(self):
        catalog = {SOL:["low"], TERRA:["low"], "gpt-6.2-astra":["low"]}
        with self.assertRaisesRegex(ValueError,"6.2-astra"):
            self.run_setup(catalog=catalog)
        self.assertFalse(self.settings.exists())
        self.run_setup(catalog=catalog,accept=True)
        self.assertEqual(tomllib.loads(self.cfg.read_text())["model"],"gpt-6.2-astra")
        self.run_setup(catalog={**catalog,**CATALOG},check=True)

    def test_custom_and_mcp(self):
        overrides = {role:{"model":SOL,"effort":"medium"} for role in ["root","astra","sol","terra"]}
        self.run_setup(catalog=CATALOG,profile="custom",overrides=overrides,mcp=True)
        cfg = tomllib.loads(self.cfg.read_text())
        self.assertEqual(cfg["model"],SOL)
        self.assertEqual(cfg["mcp_servers"]["plexus_panel"]["args"][-1],"--mcp")
        self.run_setup(check=True)
        self.run_setup(mcp=False)
        self.assertNotIn("mcp_servers",tomllib.loads(self.cfg.read_text()))

    def test_routes_across_projects_and_reset(self):
        routes = dict(DEFAULT_ROUTES, delphi=dict(role="sol", effort="high"),
                      code=dict(role="sol", effort="low"),
                      plan=dict(role="root", effort="medium"))
        self.run_setup(catalog=CATALOG, profile="economy", routes=routes)
        agents = self.cfg.parent / "agents"
        def choices(name):
            agent = tomllib.loads((agents / f"{name}.toml").read_text())
            return agent["name"], agent["model"], agent["model_reasoning_effort"]

        self.assertEqual(choices("sol"), ("sol", SOL, "low"))
        self.assertEqual(choices("sol_high"), ("sol_high", SOL, "high"))
        self.assertEqual(choices("root_medium"), ("root_medium", SOL, "medium"))
        rules = self.root / "AGENTS.md"
        self.assertIn("Delphi-кода: `sol_high`", rules.read_text())
        self.assertIn("тестирование: `sol`", rules.read_text())
        self.run_setup(check=True, catalog=CATALOG)

        self.run_setup(catalog=CATALOG, profile="balanced",
                       overrides={"sol": {"effort": "high"}})
        self.assertEqual(choices("sol_low"), ("sol_low", SOL, "low"))
        self.assertEqual(choices("sol"), ("sol", SOL, "high"))
        self.assertIn("справочников: `sol`", rules.read_text())
        self.assertIn("тестирование: `sol_low`", rules.read_text())
        self.assertEqual(json.loads(self.settings.read_text())["routes"], routes)

        second = self.root / "second"
        second.mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            install(second, catalog=CATALOG, profile="quality", routes=routes)
        second_settings = second / ".codex/plexus.json"
        second_before = second_settings.read_bytes()
        self.run_setup(catalog=CATALOG, profile="balanced", routes=DEFAULT_ROUTES)
        self.assertEqual(choices("sol"), ("sol", SOL, "medium"))
        self.assertFalse((agents / "sol_low.toml").exists())
        self.assertFalse((agents / "root_medium.toml").exists())
        self.assertEqual(json.loads(self.settings.read_text())["routes"], DEFAULT_ROUTES)
        self.assertEqual(second_settings.read_bytes(), second_before)
        with contextlib.redirect_stdout(io.StringIO()):
            install(second, check=True, catalog=CATALOG)
        self.run_setup(check=True)

    def test_legacy_roles_and_delphi_are_preserved(self):
        self.run_setup(overrides={"sol": {"effort": "low"}})
        old = json.loads(self.settings.read_text())
        del old["routes"]
        self.settings.write_text(json.dumps(old))
        self.run_setup(catalog=CATALOG)
        settings = json.loads(self.settings.read_text())
        self.assertEqual(settings["roles"], old["roles"])
        self.assertEqual(settings["routes"], LEGACY_ROUTES)
        self.assertIn("Delphi-кода: `root`", (self.root / "AGENTS.md").read_text())
        self.run_setup(check=True)

    def test_invalid_routes_do_not_write(self):
        for routes in ({}, dict(DEFAULT_ROUTES, typo={"role": "sol", "effort": None}),
                       dict(DEFAULT_ROUTES, delphi={"role": "unknown", "effort": None}),
                       dict(DEFAULT_ROUTES, delphi={"role": "sol", "effort": []}),
                       dict(DEFAULT_ROUTES, delphi={"role": "sol"})):
            with self.subTest(routes=routes), self.assertRaises(ValueError):
                self.run_setup(routes=routes, catalog=CATALOG)
        with self.assertRaisesRegex(ValueError, "delphi.*high"):
            self.run_setup(routes=dict(DEFAULT_ROUTES, delphi=dict(role="sol", effort="high")),
                           catalog={**CATALOG, SOL: ["medium"]}, accept=True)
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.cfg.exists())

    def test_frozen_install_preserves_mcp_command(self):
        self.run_setup(catalog=CATALOG, mcp=True)
        before = tomllib.loads(self.cfg.read_text())["mcp_servers"]
        with patch("install.sys.frozen", True, create=True), patch("install.sys.executable", "/PlexusPanel"):
            self.run_setup(catalog=CATALOG, profile="quality")
        self.assertEqual(tomllib.loads(self.cfg.read_text())["mcp_servers"], before)
