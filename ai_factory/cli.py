import argparse
import json
import sys
from pathlib import Path

from ai_factory.core.blueprint import BlueprintDecomposer
from ai_factory.core.orchestrator import FeatureOrchestrator
from ai_factory.core.swarm import SwarmOrchestrator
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

    if args.command == "run":
        builder = ModelRouter.build_provider(args.provider, role="builder")
        reviewer = ModelRouter.build_provider(args.reviewer_provider or args.provider, role="reviewer")
        orchestrator = FeatureOrchestrator(provider=builder, review_provider=reviewer, repo_root=repo_root)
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
