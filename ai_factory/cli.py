import argparse
import json
import sys
from pathlib import Path

from ai_factory.core.blueprint import BlueprintDecomposer
from ai_factory.core.engine import AgenticEngine
from ai_factory.core.interviewer import SpecInterviewer
from ai_factory.core.maintenance import clean_worktrees, run_doctor
from ai_factory.core.orchestrator import FeatureOrchestrator
from ai_factory.core.pr_reviewer import PRReviewer
from ai_factory.core.swarm import SwarmOrchestrator
from ai_factory.core.system_tools import set_workspace_root
from ai_factory.core.telemetry import RunLedger
from ai_factory.evals.eval_harness import run_eval_suite
from ai_factory.mcp_server import serve_stdio
from ai_factory.project_config import ProjectConfig
from ai_factory.providers.router import ModelRouter


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ai-factory", description="Decoupled Spec-Driven AI Factory CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="Scaffold .agents/factory.json in a target repository")
    init_p.add_argument("--repo", default=".", help="Path to target repository")
    init_p.add_argument("--stack", choices=["android", "web", "generic"], default="generic")

    run_p = sub.add_parser("run", help="Run a spec against a target repository")
    run_p.add_argument("--repo", default=".", help="Path to target repository")
    run_p.add_argument("--spec", required=True, help="Path to spec markdown file")
    run_p.add_argument("--provider", choices=["gemini", "claude"], default="gemini")
    run_p.add_argument("--reviewer-provider", choices=["gemini", "claude"], default=None)
    run_p.add_argument("--no-worktree", action="store_true", help="Run directly in repo instead of git worktree")
    run_p.add_argument("--pr", action="store_true", help="Offer GitHub PR creation after approval")
    run_p.add_argument("--auto", action="store_true", help="Auto-confirm prompts")
    run_p.add_argument("--max-cost-usd", type=float, default=None, help="FinOps budget cap in USD")
    run_p.add_argument(
        "--ledger-repo",
        default=None,
        help="Optional repository root where FinOps telemetry ledger is stored (defaults to --repo)",
    )

    dry_p = sub.add_parser("dry-run", help="Zero-cost preflight: inspect JIT rules, scope, and estimated base tokens")
    dry_p.add_argument("--repo", default=".", help="Path to target repository")
    dry_p.add_argument("--spec", required=True, help="Path to spec markdown file")
    dry_p.add_argument("--provider", choices=["gemini", "claude"], default="gemini")
    dry_p.add_argument("--reviewer-provider", choices=["gemini", "claude"], default=None)
    dry_p.add_argument("--max-cost-usd", type=float, default=None, help="Optional budget cap to display")

    int_p = sub.add_parser("interview", help="Interactively interview and generate an approved spec in specs/")
    int_p.add_argument("--repo", default=".", help="Path to target repository")
    int_p.add_argument("--goal", default=None, help="Initial feature idea")
    int_p.add_argument("--provider", choices=["gemini", "claude"], default="gemini")

    pr_p = sub.add_parser("pr-review", help="Review a PR diff using BlindReviewer and optionally post a GitHub PR comment")
    pr_p.add_argument("--repo", default=".", help="Path to target repository")
    pr_p.add_argument("--base", default=None, help="Base git ref (defaults to origin/$GITHUB_BASE_REF or HEAD~1)")
    pr_p.add_argument("--provider", choices=["gemini", "claude"], default="gemini")
    pr_p.add_argument("--strict", action="store_true", help="Exit with code 1 if reviewer verdict is FAIL")
    pr_p.add_argument("--no-comment", action="store_true", help="Do not post comment to GitHub PR API")

    doc_p = sub.add_parser("doctor", help="Zero-cost preflight: check git, factory.json, API key, and model IDs")
    doc_p.add_argument("--repo", default=".", help="Path to target repository")
    doc_p.add_argument("--provider", choices=["gemini", "claude"], default="gemini")

    clean_p = sub.add_parser("clean", help="Remove sibling *-wt-* git worktrees and prune stale worktree metadata")
    clean_p.add_argument("--repo", default=".", help="Path to target repository")
    clean_p.add_argument("--dry-run", action="store_true", help="List worktrees that would be removed without deleting")
    clean_p.add_argument("--delete-branches", action="store_true", help="Also delete associated feat/* branches")

    ledger_p = sub.add_parser("ledger", help="Show FinOps telemetry summary for a repository")
    ledger_p.add_argument("--repo", default=".", help="Path to target repository")

    eval_p = sub.add_parser("eval", help="Run harness eval suite (deterministic by default, or --live)")
    eval_p.add_argument("--cases", default=None, help="Optional path to custom eval cases JSON")
    eval_p.add_argument("--live", action="store_true", help="Run against real ModelRouter reviewer model")
    eval_p.add_argument("--provider", choices=["gemini", "claude"], default="gemini")

    bp_p = sub.add_parser("blueprint", help="Decompose a Blueprint into disjoint specs (and optionally run swarm)")
    bp_p.add_argument("--repo", default=".", help="Path to target repository")
    bp_p.add_argument("--blueprint", required=True, help="Path to blueprint markdown/json file")
    bp_p.add_argument("--out-dir", default="specs/generated", help="Output directory for generated specs")
    bp_p.add_argument("--provider", choices=["gemini", "claude"], default="gemini")
    bp_p.add_argument("--execute", action="store_true", help="Immediately execute generated specs via SwarmOrchestrator")
    bp_p.add_argument("--workers", type=int, default=2, help="Max concurrent swarm workers if --execute is set")

    swarm_p = sub.add_parser("swarm", help="Run multiple disjoint specs concurrently in isolated git worktrees")
    swarm_p.add_argument("--repo", default=".", help="Path to target repository")
    swarm_p.add_argument("--specs", nargs="+", required=True, help="List of spec markdown files")
    swarm_p.add_argument("--workers", type=int, default=2, help="Max concurrent workers")
    swarm_p.add_argument("--provider", choices=["gemini", "claude"], default="gemini")
    swarm_p.add_argument("--reviewer-provider", choices=["gemini", "claude"], default=None)
    swarm_p.add_argument("--pr", action="store_true", help="Open GitHub PR for passing workers")

    sub.add_parser("mcp", help="Run stdio JSON-RPC 2.0 MCP server for Antigravity/IDE clients")

    args = parser.parse_args(argv)

    if args.command == "mcp":
        return serve_stdio()

    if args.command == "eval":
        scorecard = run_eval_suite(
            Path(args.cases) if args.cases else None,
            live=args.live,
            provider_name=args.provider,
        )
        print(json.dumps(scorecard, indent=2))
        return 0 if scorecard["passed"] == scorecard["total"] else 1

    repo_root = str(Path(args.repo).resolve())

    if args.command == "init":
        cfg = ProjectConfig.default_for_stack(Path(repo_root).name, stack=args.stack)
        out_path = cfg.save(repo_root)
        print(f"✅ Created {out_path}")
        return 0

    if args.command == "ledger":
        summary = RunLedger(repo_root=repo_root).summarize()
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "interview":
        idea = args.goal or input("💡 Feature idea: ").strip()
        if not idea:
            print("❌ Feature idea cannot be empty.")
            return 1
        architect = ModelRouter.build_provider(args.provider, role="builder")
        interviewer = SpecInterviewer(provider=architect, repo_root=repo_root)
        saved_rel = interviewer.interview(initial_idea=idea)
        return 0 if saved_rel else 1

    if args.command == "pr-review":
        reviewer_llm = ModelRouter.build_provider(args.provider, role="reviewer")
        pr_rev = PRReviewer(provider=reviewer_llm, repo_root=repo_root)
        result = pr_rev.review_pr(base_ref=args.base, post_comment=not args.no_comment)
        print(result.report)
        if args.strict and not result.passed:
            return 1
        return 0

    if args.command == "doctor":
        report = run_doctor(repo_root=repo_root, provider_name=args.provider)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["ok"] else 1

    if args.command == "clean":
        report = clean_worktrees(repo_root=repo_root, dry_run=args.dry_run, delete_branches=args.delete_branches)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    if args.command == "dry-run":
        cfg = ProjectConfig.load(repo_root)
        builder = ModelRouter.build_provider(args.provider, role="builder")
        reviewer = ModelRouter.build_provider(args.reviewer_provider or args.provider, role="reviewer")
        engine = AgenticEngine(
            provider=builder,
            config=cfg,
            review_provider=reviewer,
            max_cost_usd=args.max_cost_usd,
        )
        set_workspace_root(repo_root)
        try:
            summary = engine.dry_run(goal=f"Implement {args.spec}", spec_file=args.spec)
        finally:
            set_workspace_root(None)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    if args.command == "run":
        builder = ModelRouter.build_provider(args.provider, role="builder")
        reviewer = ModelRouter.build_provider(args.reviewer_provider or args.provider, role="reviewer")
        orchestrator = FeatureOrchestrator(
            provider=builder,
            review_provider=reviewer,
            repo_root=repo_root,
            max_cost_usd=args.max_cost_usd,
            ledger_repo_root=args.ledger_repo,
        )
        ok = orchestrator.run(
            spec_file=args.spec,
            use_worktree=not args.no_worktree,
            create_pr=args.pr,
            auto_confirm=args.auto,
        )
        return 0 if ok else 1

    if args.command == "swarm":
        swarm = SwarmOrchestrator(repo_root=repo_root, max_workers=args.workers)
        results = swarm.run(
            spec_files=args.specs,
            provider_name=args.provider,
            reviewer_provider=args.reviewer_provider,
            create_pr=args.pr,
        )
        for r in results:
            icon = "✅" if r.passed else "❌"
            print(f"{icon} {r.spec_file} ({r.message})")
        return 0 if all(r.passed for r in results) else 1

    if args.command == "blueprint":
        bp_path = Path(args.blueprint) if Path(args.blueprint).is_absolute() else Path(repo_root) / args.blueprint
        planner = ModelRouter.build_provider(args.provider, role="reviewer")
        decomposer = BlueprintDecomposer(provider=planner, repo_root=repo_root)
        spec_paths = decomposer.decompose(bp_path.read_text(encoding="utf-8"), output_dir=args.out_dir)
        for sp in spec_paths:
            print(f"📄 Generated disjoint spec: {sp}")
        if args.execute:
            swarm = SwarmOrchestrator(repo_root=repo_root, max_workers=args.workers)
            results = swarm.run(spec_files=[str(p) for p in spec_paths], provider_name=args.provider)
            return 0 if all(r.passed for r in results) else 1
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
