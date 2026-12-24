import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name('install.py')


class Installation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / 'Проект с пробелами'
        self.config = self.root / '.codex/config.toml'
        self.config.parent.mkdir(parents=True)
        self.rules = self.root / 'AGENTS.md'

    def invoke(self, *args, status=0):
        proc = subprocess.run([sys.executable, SCRIPT, self.root, *args], capture_output=True)
        self.assertEqual(proc.returncode, status, proc.stderr)

    def test_import_twice(self):
        self.invoke('--check', status=2)
        self.invoke()
        self.invoke()
        self.invoke('--check')
        self.assertEqual(self.rules.read_text().count('<!-- plexus-codex '), 1)
        for role, version in [('astra','6.3'), ('sol','6.2'), ('terra','6.1')]:
            agent = tomllib.loads((self.config.parent / 'agents' / (role+'.toml')).read_text())
            self.assertEqual((agent['name'], agent['model'], agent['model_reasoning_effort']),
                             (role, f'gpt-{version}-{role}', 'medium' if role == 'sol' else 'low'))

    def test_preserve(self):
        self.rules.write_bytes(b'Local rules\r\n')
        self.config.write_text('[features]\ndefault_mode_request_user_input=true\n')
        self.invoke()
        self.assertTrue(self.rules.read_bytes().startswith(b'Local rules\r\n'))
        self.assertTrue(tomllib.loads(self.config.read_text())['features']['default_mode_request_user_input'])
        self.invoke('--check')

    def test_conflict_before_writes(self):
        agent = self.config.parent / 'agents/terra.toml'
        agent.parent.mkdir()
        agent.write_text('name="mine"')
        self.invoke(status=2)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.rules.exists())
        self.assertEqual(agent.read_text(), 'name="mine"')

    def test_local_edit(self):
        self.invoke()
        self.rules.write_text(self.rules.read_text().replace('Руководитель', 'Other'))
        self.invoke(status=2)
        self.assertIn('Other', self.rules.read_text())
