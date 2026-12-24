import os
import shlex
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from models import ASTRA, ROLES, SOL, TERRA, discover, resolve


class CatalogTests(unittest.TestCase):
    def discover_with_cli(self, script):
        with tempfile.TemporaryDirectory() as directory:
            cli = Path(directory) / "fixture codex"
            fixture = Path(directory) / "fixture.py"
            fixture.write_text(textwrap.dedent(script), encoding="utf-8")
            cli.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(fixture))} "$@"\n',
                           encoding="utf-8")
            cli.chmod(0o700)
            return discover(os.fspath(cli))

    def test_paginated_catalog_and_notifications(self):
        actual = self.discover_with_cli("""
            import json
            import sys

            def model(id, effort, hidden=False):
                return {"id": id, "hidden": hidden,
                        "supportedReasoningEfforts": [{"reasoningEffort": effort}]}

            assert sys.argv[1:] == ["app-server"]
            for line in sys.stdin:
                request = json.loads(line)
                method = request["method"]
                if method == "initialized":
                    continue
                if method == "initialize":
                    result = {}
                elif "cursor" not in request["params"]:
                    assert method == "model/list"
                    result = {"data": [model("first", "high"), model("hidden", "low", True)],
                              "nextCursor": "next"}
                else:
                    assert request["params"]["cursor"] == "next"
                    result = {"data": [model("second", "low")], "nextCursor": None}
                print(json.dumps({"method": "test/notification"}), flush=True)
                print(json.dumps({"id": request["id"], "result": result}), flush=True)
        """)
        self.assertEqual(actual, {"first": ["high"], "second": ["low"]})

    def test_timeout(self):
        with patch("models.CATALOG_TIMEOUT", 0.1):
            with self.assertRaisesRegex(ValueError, "timed out during initialize"):
                self.discover_with_cli("import time\ntime.sleep(10)\n")

    def test_missing_cli(self):
        with self.assertRaisesRegex(ValueError, "Cannot start Codex CLI"):
            discover("/path/unavailable/codex")


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {model: ["low", "medium", "high"] for model in (ASTRA, SOL, TERRA)}

    def test_presets(self):
        self.assertEqual([x["model"] for x in resolve(self.catalog).values()],
                         [ASTRA, ASTRA, SOL, TERRA])
        self.assertEqual([x["model"] for x in resolve(self.catalog, "economy").values()],
                         [SOL, ASTRA, SOL, TERRA])
        self.assertEqual([x["effort"] for x in resolve(self.catalog, "quality").values()],
                         ["high", "high", "high", "medium"])

    def test_custom_requires_explicit_values(self):
        custom = {role: {"model": SOL, "effort": "medium"} for role in ROLES}
        self.assertEqual(resolve(self.catalog, "custom", overrides=custom), custom)
        with self.assertRaisesRegex(ValueError, "root.*required"):
            resolve(self.catalog, "custom")

    def test_unavailable_astra_requires_confirmation(self):
        previous_astra = "gpt-6.2-astra"
        self.catalog[previous_astra] = self.catalog.pop(ASTRA)
        with self.assertRaisesRegex(ValueError, f"root.*replacement: {previous_astra}/low"):
            resolve(self.catalog)
        self.assertEqual(resolve(self.catalog, accept_fallback=True)["root"],
                         {"model": previous_astra, "effort": "low"})

    def test_fallback_orders_versions_numerically(self):
        del self.catalog[ASTRA]
        self.catalog.update({"gpt-6.9-astra":["low"], "gpt-6.10-astra":["low"]})
        self.assertEqual(resolve(self.catalog,accept_fallback=True)["root"]["model"],"gpt-6.10-astra")

    def test_custom_fallback_uses_allowed_models(self):
        custom = {role: {"model": ASTRA, "effort": "high"} for role in ROLES}
        policy = {"allowed": [SOL], "max_threads": 1}
        with self.assertRaisesRegex(ValueError, f"excluded by policy.*{SOL}/high"):
            resolve(self.catalog, "custom", custom, policy)
        choices = resolve(self.catalog, "custom", custom, policy, accept_fallback=True)
        self.assertEqual(choices, {role: {"model": SOL, "effort": "high"} for role in ROLES})

    def test_unsupported_effort_and_policy_limit(self):
        with self.assertRaisesRegex(ValueError, f"unsupported.*{SOL}/low"):
            resolve(self.catalog, overrides={"sol": {"effort": "max"}})
        with self.assertRaisesRegex(ValueError, "max_threads"):
            resolve(self.catalog, policy={"max_threads": 0})


if __name__ == "__main__":
    unittest.main()
