import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from ai_factory.core.engine import AgenticEngine
from ai_factory.core.maintenance import copy_worktree_files
from ai_factory.core.system_tools import ToolContext, reset_tool_context, use_tool_context
from ai_factory.project_config import ProjectConfig
from ai_factory.providers.base import BaseLLMProvider


class FeatureOrchestrator:
    """
    End-to-end decoupled factory orchestrator:
    target repo + approved spec -> isolated git worktree -> AgenticEngine -> optional PR.
    """

    def __init__(
        self,
        provider: BaseLLMProvider,
        repo_root: str,
        review_provider: Optional[BaseLLMProvider] = None,
        max_iterations: int = 25,
        max_cost_usd: Optional[float] = None,
        ledger_repo_root: Optional[str] = None,
    ):
        self.provider = provider
        self.review_provider = review_provider or provider
        self.repo_root = Path(repo_root).resolve()
        self.config = ProjectConfig.load(str(self.repo_root))
        self.max_iterations = max_iterations
        self.max_cost_usd = max_cost_usd
        self.ledger_repo_root = str(Path(ledger_repo_root).resolve()) if ledger_repo_root else str(self.repo_root)

    def _derive_slug(self, spec_path: Path) -> str:
        stem = spec_path.stem.lower()
        return re.sub(r"[^a-z0-9]+", "-", stem).strip("-")[:32] or "feature"

    def _prepare_worktree(self, slug: str, auto_confirm: bool = False) -> Optional[Path]:
        wt_path = self.repo_root.parent / f"{self.repo_root.name}-wt-{slug}"
        if wt_path.exists():
            return wt_path

        if not auto_confirm:
            ans = input(f"👉 Create isolated worktree '{wt_path}' on branch 'feat/{slug}'? (y/n) [y]: ").strip().lower()
            if ans not in ("", "y", "yes", "s", "si", "sí"):
                return None

        branch_name = f"feat/{slug}"
        base_branch = self.config.worktree_base_branch
        proc = subprocess.run(
            ["git", "worktree", "add", "-b", branch_name, str(wt_path), base_branch],
            cwd=self.repo_root,
        )
        if proc.returncode != 0:
            return None
        if self.config.worktree_copy_files:
            copy_worktree_files(self.repo_root, wt_path, self.config.worktree_copy_files)
        return wt_path

    def _create_pr_prompt(self, spec_rel: str, slug: str, wt_path: Path, auto_confirm: bool = False) -> bool:
        if not shutil.which("gh"):
            print("ℹ️ GitHub CLI ('gh') is not installed. Skipping PR creation.")
            return False

        if not auto_confirm:
            ans = input(f"👉 Push branch 'feat/{slug}' and open a GitHub PR? (y/n) [n]: ").strip().lower()
            if ans not in ("y", "yes", "s", "si", "sí"):
                return False

        push_proc = subprocess.run(["git", "push", "-u", "origin", f"feat/{slug}"], cwd=wt_path)
        if push_proc.returncode != 0:
            return False

        pr_proc = subprocess.run(
            [
                "gh", "pr", "create",
                "--title", f"feat: {slug}",
                "--body", f"Automated implementation for `{spec_rel}` verified by ai-factory (Builder + BlindReviewer).",
            ],
            cwd=wt_path,
        )
        return pr_proc.returncode == 0

    def run(
        self,
        spec_file: str,
        slug: Optional[str] = None,
        use_worktree: bool = True,
        create_pr: bool = False,
        auto_confirm: bool = False,
    ) -> bool:
        spec_path = Path(spec_file) if os.path.isabs(spec_file) else self.repo_root / spec_file
        if not spec_path.exists():
            print(f"❌ Spec file not found: {spec_path}")
            return False

        resolved_slug = slug or self._derive_slug(spec_path)
        work_dir = self.repo_root

        if use_worktree:
            wt_path = self._prepare_worktree(resolved_slug, auto_confirm=auto_confirm)
            if wt_path is None:
                return False
            work_dir = wt_path

        spec_rel = os.path.relpath(spec_path, self.repo_root)
        goal = f"Fully implement and verify the specification in '{spec_rel}'."
        engine = AgenticEngine(
            provider=self.provider,
            config=self.config,
            review_provider=self.review_provider,
            max_iterations=self.max_iterations,
            max_cost_usd=self.max_cost_usd,
            ledger_repo_root=self.ledger_repo_root,
        )

        ctx_token = use_tool_context(ToolContext(workspace_root=str(work_dir)))
        try:
            success = engine.run(goal=goal, spec_file=str(spec_path), auto_approve=auto_confirm)
        finally:
            reset_tool_context(ctx_token)

        if not success:
            return False

        if create_pr:
            self._create_pr_prompt(spec_rel, resolved_slug, work_dir, auto_confirm=auto_confirm)
        return True
