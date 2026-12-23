import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

import panel_install


class PanelInstallation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.contents = b'panel executable'
        self.url = 'https://example.invalid/plexus-panel'
        checksum = hashlib.sha256(self.contents).hexdigest()

        self.enterContext(patch.dict(os.environ, {'CODEX_HOME': str(self.home)}))
        self.enterContext(patch.object(panel_install, 'VERSION', '1.0.0'))
        self.target = self.enterContext(
            patch.object(panel_install, 'target', return_value='Linux-x64')
        )
        self.asset = self.enterContext(
            patch.object(panel_install, 'release_asset', return_value=(self.url, checksum))
        )
        self.download = self.enterContext(
            patch.object(panel_install, 'download', side_effect=self.write_download)
        )

    def write_download(self, url, path):
        self.assertEqual(url, self.url)
        self.assertIsInstance(path, Path)
        path.write_bytes(self.contents)

    def test_reuses_installed_version_without_network(self):
        installed = panel_install.ensure()
        self.assertIsInstance(installed, Path)
        self.assertTrue(installed.is_relative_to(self.home))
        self.assertEqual(installed.read_bytes(), self.contents)
        self.asset.assert_called_once_with('1.0.0', 'Linux-x64')
        self.download.assert_called_once()

        self.asset.reset_mock()
        self.download.reset_mock()
        self.assertEqual(panel_install.ensure(), installed)
        self.asset.assert_not_called()
        self.download.assert_not_called()

    def test_downloads_new_version(self):
        original = panel_install.ensure()
        self.assertIsInstance(original, Path)
        self.contents = b'updated panel executable'
        checksum = hashlib.sha256(self.contents).hexdigest()
        self.asset.return_value = (self.url, checksum)
        self.asset.reset_mock()
        self.download.reset_mock()

        with patch.object(panel_install, 'VERSION', '1.1.0'):
            updated = panel_install.ensure()

        self.assertIsInstance(updated, Path)
        self.assertEqual(updated.read_bytes(), self.contents)
        self.asset.assert_called_once_with('1.1.0', 'Linux-x64')
        self.download.assert_called_once()

    def test_rejects_mismatched_hash_and_retries(self):
        expected = self.contents
        self.contents = b'unexpected download'
        self.assertIsNone(panel_install.ensure())
        self.download.assert_called_once()

        self.contents = expected
        installed = panel_install.ensure()
        self.assertIsInstance(installed, Path)
        self.assertEqual(installed.read_bytes(), expected)
        self.assertEqual(self.download.call_count, 2)

    def test_returns_none_on_network_error(self):
        self.download.side_effect = URLError('offline')
        self.assertIsNone(panel_install.ensure())
        self.download.assert_called_once()

    def test_skips_unsupported_platform(self):
        self.target.return_value = None
        self.assertIsNone(panel_install.ensure())
        self.asset.assert_not_called()
        self.download.assert_not_called()


class PanelTarget(unittest.TestCase):
    def test_platform_mapping(self):
        for system, machine, expected in (
            ('Windows', 'AMD64', 'Windows-x64'),
            ('Linux', 'x86_64', 'Linux-x64'),
            ('Darwin', 'arm64', 'macOS-arm64'),
            ('Darwin', 'x86_64', None),
            ('FreeBSD', 'x86_64', None),
        ):
            with self.subTest(system=system, machine=machine):
                self.assertEqual(panel_install.target(system, machine), expected)
