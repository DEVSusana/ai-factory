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

    def test_blind_reviewer_uses_project_persona_and_untracked_diff(self):
        import subprocess
        from ai_factory.core.blind_reviewer import BlindReviewer

        with tempfile.TemporaryDirectory() as tmpdir:
            subprocess.run(["git", "init"], cwd=tmpdir, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmpdir, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=tmpdir, check=True, capture_output=True)
            cfg = ProjectConfig.default_for_stack("devsusana-portfolio", stack="web")
            cfg.save(tmpdir)
            subprocess.run(["git", "add", ".agents/factory.json"], cwd=tmpdir, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=tmpdir, check=True, capture_output=True)

            new_file = Path(tmpdir) / "components" / "Hero.kt"
            new_file.parent.mkdir(parents=True)
            new_file.write_text("package com.devsusana.portfolio\nfun Hero() {}\n", encoding="utf-8")

            mock_reviewer = MagicMock()
            mock_reviewer.model = "gemini-3.8-flash"
            mock_reviewer.chat.return_value = LLMResponse(
                content="VERDICT: PASS", input_tokens=200, output_tokens=20, model="gemini-3.8-flash"
            )

            reviewer = BlindReviewer(provider=mock_reviewer, repo_root=tmpdir, config=cfg)
            prompt = reviewer._build_system_prompt()
            self.assertIn("Senior Kotlin/Kobweb Web Engineer", prompt)
            self.assertNotIn("Android/AndroidX", prompt)

            result = reviewer.review(goal="Add Hero", spec_content="## 2. Alcance\n- `components/Hero.kt`")
            self.assertTrue(result.passed)
            self.assertEqual(result.input_tokens, 200)
            sent_prompt = mock_reviewer.chat.call_args.kwargs["messages"][0]["content"]
            self.assertIn("fun Hero() {}", sent_prompt)

    def test_engine_budget_guard_stall_detection_and_dry_run(self):
        from ai_factory.providers.base import ToolCall

        with tempfile.TemporaryDirectory() as tmpdir:
            spec_path = Path(tmpdir) / "spec.md"
            spec_path.write_text(
                "## 2. Alcance (Scope)\n- `components/Hero.kt`\n\n## 6. Comandos de verificación\n```bash\necho ok\n```\n",
                encoding="utf-8",
            )
            cfg = ProjectConfig.default_for_stack("Portfolio", stack="web")
            cfg.save(tmpdir)

            # 1. Budget cap test
            expensive_provider = MagicMock()
            expensive_provider.model = "claude-3-5-sonnet-20241022"
            expensive_provider.chat.return_value = LLMResponse(
                content="Still working",
                tool_calls=[ToolCall(id="1", name="list_files", args={})],
                input_tokens=100_000,
                output_tokens=10_000,
                model="claude-3-5-sonnet-20241022",
            )
            set_workspace_root(tmpdir)
            engine = AgenticEngine(
                provider=expensive_provider,
                config=cfg,
                enable_blind_review=False,
                max_cost_usd=0.05,
            )
            self.assertFalse(engine.run(goal="Test budget", spec_file=str(spec_path), auto_approve=True))
            records = RunLedger(repo_root=tmpdir).read_all()
            self.assertEqual(records[-1]["outcome"], "budget_exceeded")

            # 2. Stall detection test (3 identical tool calls)
            stall_provider = MagicMock()
            stall_provider.model = "gemini-3.1-flash-lite"
            stall_provider.chat.return_value = LLMResponse(
                content="",
                tool_calls=[ToolCall(id="1", name="list_files", args={"path": "."})],
                input_tokens=100,
                output_tokens=10,
                model="gemini-3.1-flash-lite",
            )
            stall_engine = AgenticEngine(
                provider=stall_provider,
                config=cfg,
                enable_blind_review=False,
                max_iterations=10,
            )
            self.assertFalse(stall_engine.run(goal="Test stall", spec_file=str(spec_path), auto_approve=True))
            records = RunLedger(repo_root=tmpdir).read_all()
            self.assertEqual(records[-1]["outcome"], "stalled")

            # 3. CLI dry-run test
            rc = cli.main(["dry-run", "--repo", tmpdir, "--spec", str(spec_path)])
            self.assertEqual(rc, 0)

    def test_spec_interviewer_and_pr_reviewer(self):
        import subprocess
        from ai_factory.core.interviewer import SpecInterviewer
        from ai_factory.core.pr_reviewer import PRReviewer

        with tempfile.TemporaryDirectory() as tmpdir:
            subprocess.run(["git", "init"], cwd=tmpdir, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmpdir, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=tmpdir, check=True, capture_output=True)

            cfg = ProjectConfig.default_for_stack("HomeTutorPro", stack="android")
            cfg.save(tmpdir)
            sample = Path(tmpdir) / "domain" / "Sample.kt"
            sample.parent.mkdir(parents=True)
            sample.write_text("package domain\nclass Sample\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=tmpdir, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "base"], cwd=tmpdir, check=True, capture_output=True)

            # 1. SpecInterviewer test
            mock_architect = MagicMock()
            mock_architect.chat.return_value = LLMResponse(
                content=(
                    "Any edge cases?\n"
                    "<!-- SPEC_START -->\n"
                    "# SPEC: Add Badge\n"
                    "- **Estado:** DRAFT\n"
                    "- **Rama / Worktree:** `feat/add_badge`\n\n"
                    "## 2. Alcance (Scope)\n- `domain/Sample.kt`\n"
                    "<!-- SPEC_END -->"
                )
            )
            interviewer = SpecInterviewer(provider=mock_architect, repo_root=tmpdir, config=cfg)
            rel_spec = interviewer.interview("Add badge", input_fn=lambda _: "OK")
            self.assertEqual(rel_spec, "specs/add_badge.md")
            saved_text = (Path(tmpdir) / rel_spec).read_text(encoding="utf-8")
            self.assertIn("**Estado:** APPROVED", saved_text)

            # 2. PRReviewer test
            sample.write_text("package domain\nclass Sample(val ok: Boolean = true)\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=tmpdir, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "feat"], cwd=tmpdir, check=True, capture_output=True)

            mock_rev = MagicMock()
            mock_rev.model = "gemini-3.8-flash"
            mock_rev.chat.return_value = LLMResponse(content="VERDICT: PASS\nLooks good.", model="gemini-3.8-flash")
            pr_rev = PRReviewer(provider=mock_rev, repo_root=tmpdir, config=cfg)
            res = pr_rev.review_pr(base_ref="HEAD~1", post_comment=False)
            self.assertTrue(res.passed)
            self.assertEqual(res.changed_files, ["domain/Sample.kt", "specs/add_badge.md"])

    def test_doctor_and_clean_worktrees(self):
        import subprocess
        from ai_factory.core.maintenance import clean_worktrees, run_doctor

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir) / "MyApp"
            repo.mkdir()
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)

            cfg = ProjectConfig(name="MyApp", build_cmd="python3 --version")
            cfg.save(str(repo))
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

            with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
                doc = run_doctor(str(repo), provider_name="gemini")
                self.assertTrue(doc["factory_json_exists"])
                self.assertTrue(doc["build_tool_ok"])
                self.assertFalse(doc["api_key_set"])
                self.assertFalse(doc["ok"])

            wt_path = Path(tmpdir) / "MyApp-wt-demo"
            subprocess.run(
                ["git", "worktree", "add", "-b", "feat/demo", str(wt_path), "HEAD"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            self.assertTrue(wt_path.exists())

            dry = clean_worktrees(str(repo), dry_run=True)
            self.assertEqual(len(dry["worktrees"]), 1)
            self.assertTrue(wt_path.exists())

            cleaned = clean_worktrees(str(repo), dry_run=False, delete_branches=True)
            self.assertEqual(len(cleaned["worktrees"]), 1)
            self.assertEqual(cleaned["deleted_branches"], ["feat/demo"])
            self.assertFalse(wt_path.exists())

    def test_repo_map_prioritizes_scope_and_extracts_symbols(self):
        from ai_factory.core.repo_map import build_repo_map

        with tempfile.TemporaryDirectory() as tmpdir:
            in_scope = Path(tmpdir) / "domain" / "TutorUseCase.kt"
            in_scope.parent.mkdir(parents=True)
            in_scope.write_text("package domain\nclass TutorUseCase {\n  fun execute() {}\n}\n", encoding="utf-8")

            other = Path(tmpdir) / "ui" / "HomeScreen.kt"
            other.parent.mkdir(parents=True)
            other.write_text("package ui\nfun HomeScreen() {}\n", encoding="utf-8")

            rmap = build_repo_map(tmpdir, spec_content="## 2. Alcance\n- `domain/`")
            self.assertIn("domain/TutorUseCase.kt (class TutorUseCase, fun execute)", rmap)
            self.assertIn("ui/HomeScreen.kt (fun HomeScreen)", rmap)
            self.assertLess(rmap.index("domain/TutorUseCase.kt"), rmap.index("ui/HomeScreen.kt"))

    def test_worktree_copy_files_and_telemetry_excluded_from_reviewer(self):
        import subprocess
        from ai_factory.core.blind_reviewer import BlindReviewer
        from ai_factory.core.maintenance import copy_worktree_files

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir) / "App"
            repo.mkdir()
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)

            (repo / ".gitignore").write_text("local.properties\n", encoding="utf-8")
            (repo / "local.properties").write_text("sdk.dir=/tmp/sdk\n", encoding="utf-8")
            (repo / ".agents" / ".telemetry").mkdir(parents=True)
            (repo / ".agents" / ".telemetry" / "runs.jsonl").write_text("{}\n", encoding="utf-8")
            subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

            wt = Path(tmpdir) / "App-wt-test"
            subprocess.run(["git", "worktree", "add", "-b", "feat/test", str(wt), "HEAD"], cwd=repo, check=True, capture_output=True)
            copied = copy_worktree_files(repo, wt, ["local.properties", "missing.json"])
            self.assertEqual(copied, ["local.properties"])
            self.assertTrue((wt / "local.properties").exists())

            reviewer = BlindReviewer(provider=MagicMock(), repo_root=str(repo))
            self.assertNotIn(".agents/.telemetry/runs.jsonl", reviewer._get_changed_files())

    def test_scope_boundary_command_truncation_and_list_files_exclusions(self):
        from ai_factory.core.system_tools import is_path_in_scope, list_files, run_command

        self.assertTrue(is_path_in_scope("app/src/Main.kt", ["app/src"]))
        self.assertFalse(is_path_in_scope("app/src_legacy/Main.kt", ["app/src"]))

        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "public").mkdir()
            (Path(tmpdir) / "public" / "site.js").write_text("js", encoding="utf-8")
            (Path(tmpdir) / "src").mkdir()
            (Path(tmpdir) / "src" / "App.kt").write_text("kt", encoding="utf-8")

            set_workspace_root(tmpdir)
            listed = list_files(".")
            self.assertIn("src/App.kt", listed)
            self.assertNotIn("public/site.js", listed)

            out = run_command('python3 -c "print(\'HEAD\'); print(\'x\' * 6000); print(\'TAIL_ERROR\')"')
            self.assertIn("HEAD", out)
            self.assertIn("TAIL_ERROR", out)
            self.assertIn("TRUNCATED FOR FINOPS", out)

    def test_tool_context_isolation_across_threads(self):
        from concurrent.futures import ThreadPoolExecutor
        from ai_factory.core.system_tools import (
            ToolContext,
            get_allowed_scope,
            get_workspace_root,
            reset_tool_context,
            use_tool_context,
        )

        def run_in_ctx(ws: str, scope: str):
            tok = use_tool_context(ToolContext(workspace_root=ws, allowed_scope=[scope]))
            try:
                return get_workspace_root(), get_allowed_scope()
            finally:
                reset_tool_context(tok)

        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(run_in_ctx, d1, "domain/")
                f2 = pool.submit(run_in_ctx, d2, "presentation/")
                r1_ws, r1_scope = f1.result()
                r2_ws, r2_scope = f2.result()

            self.assertEqual(r1_ws, os.path.realpath(d1) if os.path.realpath(d1) == r1_ws else os.path.abspath(d1))
            self.assertEqual(r1_scope, ["domain/"])
            self.assertEqual(r2_ws, os.path.realpath(d2) if os.path.realpath(d2) == r2_ws else os.path.abspath(d2))
            self.assertEqual(r2_scope, ["presentation/"])

    def test_web_preset_and_ledger_repo_root_persistence(self):
        cfg = ProjectConfig.default_for_stack("devsusana-portfolio", stack="web")
        self.assertEqual(cfg.worktree_copy_files, [])
        self.assertIn(".agents/rules/ui_kobweb.md", cfg.default_rules)
        self.assertNotIn(".agents/rules/seo.md", cfg.jit_rules.get("pages/", []))

        with tempfile.TemporaryDirectory() as main_repo, tempfile.TemporaryDirectory() as wt_dir:
            mock_provider = MagicMock()
            mock_provider.model = "gemini-3.1-flash-lite"
            mock_provider.chat.return_value = LLMResponse(
                content="Done",
                input_tokens=500,
                output_tokens=50,
                model="gemini-3.1-flash-lite",
            )
            set_workspace_root(wt_dir)
            engine = AgenticEngine(
                provider=mock_provider,
                config=cfg,
                enable_blind_review=False,
                ledger_repo_root=main_repo,
            )
            self.assertTrue(engine.run(goal="Worktree ledger test", auto_approve=True))
            self.assertEqual(RunLedger(repo_root=main_repo).summarize()["total_runs"], 1)
            self.assertEqual(RunLedger(repo_root=wt_dir).summarize()["total_runs"], 0)


if __name__ == "__main__":
    unittest.main()
