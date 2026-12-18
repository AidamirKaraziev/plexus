import contextlib
import io
import json
from pathlib import Path
import tempfile
import tomllib
import unittest

from install import install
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
