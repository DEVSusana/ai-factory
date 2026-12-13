import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from ai_factory.core.maintenance import copy_worktree_files
from ai_factory.core.system_tools import extract_allowed_scope_paths
from ai_factory.project_config import ProjectConfig


@dataclass
class SwarmWorkerResult:
    """Outcome of a single swarm worker executing a spec in an isolated worktree."""

    spec_file: str
    slug: str
    worktree_path: str
    passed: bool
    message: str


class SwarmOrchestrator:
    """
    Parallel Swarm Coordinator for ai-factory:
    1. Validates that all target specs have disjoint ## 2. Alcance (Scope) paths.
    2. Creates one sibling git worktree per spec from config.worktree_base_branch.
    3. Runs each worker in its own isolated subprocess/worktree up to max_workers concurrently.
    """

    def __init__(self, repo_root: str, max_workers: int = 2):
        self.repo_root = Path(repo_root).resolve()
        self.config = ProjectConfig.load(str(self.repo_root))
        self.max_workers = max(1, max_workers)

    def _derive_slug(self, spec_path: Path) -> str:
        return re.sub(r"[^a-z0-9]+", "-", spec_path.stem.lower()).strip("-")[:32] or "feature"

    def detect_scope_overlaps(self, spec_files: List[str]) -> List[str]:
        """Returns overlap descriptions if any two specs share Scope path prefixes."""
        scopes: Dict[str, List[str]] = {}
        for spec in spec_files:
            p = Path(spec) if Path(spec).is_absolute() else self.repo_root / spec
            if p.exists():
                scopes[spec] = extract_allowed_scope_paths(p.read_text(encoding="utf-8"))

        overlaps: List[str] = []
        spec_list = list(scopes.keys())
        for i in range(len(spec_list)):
            for j in range(i + 1, len(spec_list)):
                s1, s2 = spec_list[i], spec_list[j]
                for p1 in scopes[s1]:
                    for p2 in scopes[s2]:
                        if p1 == p2 or p1.startswith(p2) or p2.startswith(p1):
                            overlaps.append(f"{s1} ({p1}) <-> {s2} ({p2})")
        return overlaps

    def _run_worker(
        self,
        spec_file: str,
        provider_name: str,
        reviewer_provider: Optional[str],
        create_pr: bool,
    ) -> SwarmWorkerResult:
        spec_path = Path(spec_file) if Path(spec_file).is_absolute() else self.repo_root / spec_file
        if not spec_path.exists():
            return SwarmWorkerResult(spec_file, "", "", False, f"Spec not found: {spec_file}")

        slug = self._derive_slug(spec_path)
        wt_path = self.repo_root.parent / f"{self.repo_root.name}-wt-{slug}"

        if not wt_path.exists():
            wt_proc = subprocess.run(
                ["git", "worktree", "add", "-b", f"feat/{slug}", str(wt_path), self.config.worktree_base_branch],
                cwd=self.repo_root,
                capture_output=True,
                text=True,
            )
            if wt_proc.returncode != 0:
                return SwarmWorkerResult(
                    spec_file, slug, str(wt_path), False, f"Worktree creation failed: {wt_proc.stderr.strip()}"
                )
            if self.config.worktree_copy_files:
                copy_worktree_files(self.repo_root, wt_path, self.config.worktree_copy_files)

        cmd = [
            sys.executable,
            "-m",
            "ai_factory.cli",
            "run",
            "--repo",
            str(wt_path),
            "--ledger-repo",
            str(self.repo_root),
            "--spec",
            str(spec_path.resolve()),
            "--provider",
            provider_name,
            "--no-worktree",
            "--auto",
        ]
        if reviewer_provider:
            cmd.extend(["--reviewer-provider", reviewer_provider])
        if create_pr:
            cmd.append("--pr")

        proc = subprocess.run(cmd, cwd=wt_path, capture_output=True, text=True)
        return SwarmWorkerResult(
            spec_file=spec_file,
            slug=slug,
            worktree_path=str(wt_path),
            passed=proc.returncode == 0,
            message=f"worktree={wt_path.name}, exit={proc.returncode}",
        )

    def run(
        self,
        spec_files: List[str],
        provider_name: str = "gemini",
        reviewer_provider: Optional[str] = None,
        create_pr: bool = False,
    ) -> List[SwarmWorkerResult]:
        """Validates disjoint scopes and executes specs concurrently up to max_workers."""
        overlaps = self.detect_scope_overlaps(spec_files)
        if overlaps:
            details = "\n".join(f"  - {o}" for o in overlaps)
            raise ValueError(f"Scope overlap detected; cannot run safely in parallel:\n{details}")

        results: List[SwarmWorkerResult] = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futures = {
                pool.submit(self._run_worker, spec, provider_name, reviewer_provider, create_pr): spec
                for spec in spec_files
            }
            for fut in as_completed(futures):
                results.append(fut.result())
        return results
