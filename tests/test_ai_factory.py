import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from ai_factory import cli
from ai_factory.core.engine import AgenticEngine
from ai_factory.core.system_tools import set_workspace_root
from ai_factory.core.telemetry import RunLedger
from ai_factory.project_config import ProjectConfig
from ai_factory.providers.base import LLMResponse


class TestAiFactory(unittest.TestCase):
    def tearDown(self):
        set_workspace_root(None)

    def test_project_config_save_and_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = ProjectConfig.default_for_stack("HomeTutorPro", stack="android")
            cfg.save(tmpdir)
            loaded = ProjectConfig.load(tmpdir)
            self.assertEqual(loaded.name, "HomeTutorPro")
            self.assertEqual(loaded.build_cmd, "./gradlew compileDebugKotlin")
            self.assertIn("domain/", loaded.jit_rules)

    def test_engine_jit_rules_and_finops_ledger(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "AGENTS.md").write_text("# Root Constitution\n", encoding="utf-8")
            (Path(tmpdir) / ".agents" / "rules").mkdir(parents=True)
            (Path(tmpdir) / ".agents" / "rules" / "domain.md").write_text("# Domain Rules\n", encoding="utf-8")
            (Path(tmpdir) / ".agents" / "rules" / "presentation.md").write_text("# UI Rules\n", encoding="utf-8")

            spec_path = Path(tmpdir) / "spec.md"
            spec_path.write_text(
                "## 2. Alcance (Scope)\n- Modificar: `domain/Sample.kt`\n",
                encoding="utf-8",
            )

            cfg = ProjectConfig.default_for_stack("TestApp", stack="android")
            mock_provider = MagicMock()
            mock_provider.model = "gemini-3.1-flash-lite"
            mock_provider.chat.return_value = LLMResponse(
                content="Done",
                input_tokens=1200,
                output_tokens=150,
                cached_tokens=800,
                model="gemini-3.1-flash-lite",
            )

            set_workspace_root(tmpdir)
            engine = AgenticEngine(provider=mock_provider, config=cfg, enable_blind_review=False)
            prompt = engine._build_system_prompt(tmpdir, spec_path.read_text(encoding="utf-8"))
            self.assertIn("JUST-IN-TIME RULE (.agents/rules/domain.md)", prompt)
            self.assertNotIn("JUST-IN-TIME RULE (.agents/rules/presentation.md)", prompt)

            ok = engine.run(goal="Test goal", spec_file=str(spec_path), auto_approve=True)
            self.assertTrue(ok)

            summary = RunLedger(repo_root=tmpdir).summarize()
            self.assertEqual(summary["total_runs"], 1)
            self.assertEqual(summary["approved_runs"], 1)
            self.assertEqual(summary["total_input_tokens"], 1200)

    def test_cli_init_and_ledger(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            rc_init = cli.main(["init", "--repo", tmpdir, "--stack", "web"])
            self.assertEqual(rc_init, 0)
            self.assertTrue((Path(tmpdir) / ".agents" / "factory.json").exists())

            rc_ledger = cli.main(["ledger", "--repo", tmpdir])
            self.assertEqual(rc_ledger, 0)


if __name__ == "__main__":
    unittest.main()
