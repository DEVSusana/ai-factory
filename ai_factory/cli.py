import argparse
import json
import os
import sys
from pathlib import Path

from ai_factory.core.orchestrator import FeatureOrchestrator
from ai_factory.core.telemetry import RunLedger
from ai_factory.project_config import ProjectConfig


def _build_provider(provider_name: str):
    if provider_name == "claude":
        from ai_factory.providers.anthropic_provider import AnthropicProvider
        return AnthropicProvider()
    from ai_factory.providers.gemini_provider import GeminiProvider
    return GeminiProvider()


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
    run_p.add_argument("--no-worktree", action="store_true", help="Run directly in repo instead of git worktree")
    run_p.add_argument("--pr", action="store_true", help="Offer GitHub PR creation after approval")
    run_p.add_argument("--auto", action="store_true", help="Auto-confirm prompts")

    ledger_p = sub.add_parser("ledger", help="Show FinOps telemetry summary for a repository")
    ledger_p.add_argument("--repo", default=".", help="Path to target repository")

    args = parser.parse_args(argv)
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
        provider = _build_provider(args.provider)
        orchestrator = FeatureOrchestrator(provider=provider, repo_root=repo_root)
        ok = orchestrator.run(
            spec_file=args.spec,
            use_worktree=not args.no_worktree,
            create_pr=args.pr,
            auto_confirm=args.auto,
        )
        return 0 if ok else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
