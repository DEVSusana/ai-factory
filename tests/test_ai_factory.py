import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ai_factory import cli
from ai_factory.core.blueprint import BlueprintDecomposer
from ai_factory.core.engine import AgenticEngine
from ai_factory.core.swarm import SwarmOrchestrator
from ai_factory.core.system_tools import set_workspace_root
from ai_factory.core.telemetry import RunLedger
from ai_factory.evals.eval_harness import run_eval_suite
from ai_factory.mcp_server import process_request
from ai_factory.project_config import ProjectConfig
from ai_factory.providers.base import LLMResponse
from ai_factory.providers.router import ModelRouter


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

    def test_model_router_resolves_builder_vs_reviewer_tiers(self):
        self.assertEqual(ModelRouter.resolve_model("gemini", "builder"), "gemini-3.1-flash-lite")
        self.assertEqual(ModelRouter.resolve_model("gemini", "reviewer"), "gemini-3.8-flash")
        self.assertEqual(ModelRouter.resolve_model("claude", "fast"), "claude-3-5-haiku-20241022")

    def test_mcp_server_tools_and_eval_harness(self):
        init_resp = process_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "ai-factory")

        list_resp = process_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = [t["name"] for t in list_resp["result"]["tools"]]
        self.assertIn("factory_check_scope", tool_names)

        scope_resp = process_request({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "factory_check_scope",
                "arguments": {
                    "spec_text": "## 2. Alcance\n- `domain/Sample.kt`",
                    "files": ["domain/Sample.kt", "AGENTS.md"],
                },
            },
        })
        self.assertIn("AGENTS.md", scope_resp["result"]["content"][0]["text"])

        scorecard = run_eval_suite()
        self.assertEqual(scorecard["passed"], scorecard["total"])
        self.assertEqual(cli.main(["eval"]), 0)

    def test_swarm_detects_scope_overlap_and_allows_disjoint_specs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            s1 = Path(tmpdir) / "s1.md"
            s2 = Path(tmpdir) / "s2.md"
            s3 = Path(tmpdir) / "s3.md"
            s1.write_text("## 2. Alcance\n- `domain/A.kt`", encoding="utf-8")
            s2.write_text("## 2. Alcance\n- `domain/`", encoding="utf-8")
            s3.write_text("## 2. Alcance\n- `presentation/B.kt`", encoding="utf-8")

            swarm = SwarmOrchestrator(repo_root=tmpdir, max_workers=2)
            overlaps = swarm.detect_scope_overlaps([str(s1), str(s2)])
            self.assertEqual(len(overlaps), 1)
            self.assertEqual(swarm.detect_scope_overlaps([str(s1), str(s3)]), [])

    def test_blueprint_decomposer_and_live_eval_mode(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            mock_planner = MagicMock()
            mock_planner.chat.return_value = LLMResponse(
                content=(
                    '[{"slug": "domain-physio", "title": "Physio Domain", '
                    '"objective": "Add physio session rules", "allowed_paths": ["domain/"], '
                    '"forbidden_paths": ["presentation/"], "acceptance_criteria": ["Compiles"]}, '
                    '{"slug": "ui-physio", "title": "Physio UI", '
                    '"objective": "Add physio labels", "allowed_paths": ["presentation/"], '
                    '"forbidden_paths": ["domain/"], "acceptance_criteria": ["Preview renders"]}]'
                )
            )
            decomposer = BlueprintDecomposer(provider=mock_planner, repo_root=tmpdir)
            specs = decomposer.decompose("Create white-label PhysioPro guild")
            self.assertEqual(len(specs), 2)
            self.assertTrue(all(p.exists() for p in specs))

        fake_live = MagicMock()
        fake_live.model = "gemini-3.8-flash"
        fake_live.chat.return_value = LLMResponse(content="VERDICT: PASS", input_tokens=50, output_tokens=5)
        with patch("ai_factory.evals.eval_harness.ModelRouter.build_provider", return_value=fake_live):
            scorecard = run_eval_suite(live=True, provider_name="gemini")
            self.assertEqual(scorecard["mode"], "live")
            self.assertEqual(scorecard["passed"], scorecard["total"])
            self.assertEqual(scorecard["input_tokens"], 50)


if __name__ == "__main__":
    unittest.main()
