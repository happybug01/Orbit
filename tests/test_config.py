"""Tests de la configuration : valeurs par défaut et migration des réglages."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from orbit.config import Store


class SettingsMigrationTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="orbit-config-test-"))
        self.home = self.folder / "home"
        self.home.mkdir(parents=True)

    def tearDown(self):
        import shutil

        shutil.rmtree(self.folder, ignore_errors=True)

    def _write(self, payload: dict) -> None:
        (self.home / "config.json").write_text(json.dumps(payload))

    def test_new_settings_are_fast_by_default(self):
        store = Store(self.home)
        self.assertEqual(store.settings["screen_fps"], 15.0)
        self.assertEqual(store.settings["screen_max_width"], 960)

    def test_old_defaults_are_migrated_once(self):
        self._write({"settings": {"screen_fps": 2.5, "screen_max_width": 1024}})
        store = Store(self.home)
        self.assertEqual(store.settings["screen_fps"], 15.0)
        self.assertEqual(store.settings["screen_max_width"], 960)
        self.assertEqual(store._config.get("settings_migrated"), 2)

    def test_explicit_choice_is_kept(self):
        self._write({"settings_migrated": 2,
                     "settings": {"screen_fps": 4.0, "screen_max_width": 800}})
        store = Store(self.home)
        self.assertEqual(store.settings["screen_fps"], 4.0)
        self.assertEqual(store.settings["screen_max_width"], 800)
