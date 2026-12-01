"""profile/noweb-preset.sh: пресет standard без web_search и web_fetch для dsh без интернета (на фиктивной копии пресета)."""

from __future__ import annotations

import shutil
import subprocess
import unittest

from helpers import ROOT, TmpCase

SCRIPT = ROOT / "profile" / "noweb-preset.sh"
PRESET = """- id: persona
  name: '@deepseek-ai/dsh-persona'

# the model-facing tool is per-session.
- id: tool-web
  name: '@deepseek-ai/dsh-tool-web'
  config:
    fetch: true
    searchTimeoutMs: 60000

- id: present
  name: '@deepseek-ai/dsh-tool-present'
"""


@unittest.skipUnless(shutil.which("bash") and shutil.which("python3"), "нет bash или python3")
class NoWebPresetTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "dsh"
        self.src = self.root / "node_modules/@deepseek-ai/dsh-agent-presets/presets/standard"
        self.src.mkdir(parents=True)
        (self.src / "agent.cordis.yml").write_text(PRESET, encoding="utf-8")
        (self.src / "preset.yml").write_text("name: 标准模式\norder: 1\n", encoding="utf-8")
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.patch = self.home / "cordis.patch.yml"
        self.patch.write_text("- id: llm-pi-ai\n  config: {}\n", encoding="utf-8")

    def run_script(self, root=None, patch=True):
        args = ["bash", str(SCRIPT), str(self.home), str(root or self.root)] + ([str(self.patch)] if patch else [])
        return subprocess.run(args, capture_output=True, text=True, encoding="utf-8")

    def test_copy_without_tool_web_and_patch_default(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OK: пресет standard-noweb создан", r.stdout)
        dst = self.home / ".agent-presets" / "standard-noweb"
        body = (dst / "agent.cordis.yml").read_text(encoding="utf-8")
        self.assertIn("name: '@deepseek-ai/dsh-tool-web'\n  disabled: true\n  config:", body)
        self.assertEqual(body.count("disabled: true"), 1)
        self.assertIn("id: present", body)                                      # остальное без изменений
        self.assertEqual((self.src / "agent.cordis.yml").read_text(encoding="utf-8"), PRESET)   # поставляемый пресет не тронут
        self.assertIn("Стандартный режим (без веба)", (dst / "preset.yml").read_text(encoding="utf-8"))
        patch = self.patch.read_text(encoding="utf-8")
        self.assertTrue(patch.startswith("- id: llm-pi-ai"))
        self.assertTrue(patch.rstrip().endswith("- id: agent-presets\n  config:\n    default: standard-noweb"))

    def test_idempotent_and_refreshes_copy(self):
        self.run_script()
        (self.src / "agent.cordis.yml").write_text(PRESET + "\n- id: extra\n  name: 'x'\n", encoding="utf-8")   # dsh обновили
        r = self.run_script()
        self.assertIn("выбор пресета уже есть", r.stdout)
        self.assertEqual(self.patch.read_text(encoding="utf-8").count("agent-presets"), 1)
        self.assertIn("id: extra", (self.home / ".agent-presets/standard-noweb/agent.cordis.yml").read_text(encoding="utf-8"))

    def test_without_patch_argument_patch_untouched(self):
        before = self.patch.read_text(encoding="utf-8")
        r = self.run_script(patch=False)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.patch.read_text(encoding="utf-8"), before)
        self.assertTrue((self.home / ".agent-presets/standard-noweb").is_dir())

    def test_skips_without_touching_anything_when_preset_missing_or_has_no_web(self):
        before = self.patch.read_text(encoding="utf-8")
        r = self.run_script(root=self.tmp / "нет-такого")
        self.assertEqual(r.returncode, 0)
        self.assertIn("ПРОПУЩЕНО: нет пресета standard", r.stdout)
        (self.src / "agent.cordis.yml").write_text("- id: persona\n  name: '@deepseek-ai/dsh-persona'\n", encoding="utf-8")
        r = self.run_script()
        self.assertIn("ПРОПУЩЕНО: в пресете standard нет строки tool-web", r.stdout)
        self.assertEqual(self.patch.read_text(encoding="utf-8"), before)
        self.assertFalse((self.home / ".agent-presets" / "standard-noweb").exists())

    def test_usage_error(self):
        r = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 2)
        self.assertIn("Использование", r.stderr)


if __name__ == "__main__":
    unittest.main()
