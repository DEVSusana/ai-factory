import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List

from ai_factory.project_config import ProjectConfig
from ai_factory.providers.router import ModelRouter


def run_doctor(repo_root: str, provider_name: str = "gemini") -> Dict[str, Any]:
    """
    Zero-cost environment & model preflight check:
    verifies git, repository contract, build tool presence, API key, and model availability.
    """
    root = Path(repo_root).resolve()
    cfg_path = root / ".agents" / "factory.json"
    cfg = ProjectConfig.load(str(root))

    checks: Dict[str, Any] = {
        "repo": str(root),
        "repo_exists": root.is_dir(),
        "factory_json_exists": cfg_path.exists(),
        "project": cfg.name,
        "git_installed": bool(shutil.which("git")),
        "build_cmd": cfg.build_cmd,
        "build_tool_ok": True,
        "provider": provider_name,
        "builder_model": ModelRouter.resolve_model(provider_name, "builder"),
        "reviewer_model": ModelRouter.resolve_model(provider_name, "reviewer"),
        "api_key_set": False,
        "models_verified": None,
        "missing_models": [],
        "ok": True,
    }

    if cfg.build_cmd:
        cmd_bin = cfg.build_cmd.strip().split()[0]
        if cmd_bin.startswith("./"):
            checks["build_tool_ok"] = (root / cmd_bin[2:]).exists()
        else:
            checks["build_tool_ok"] = bool(shutil.which(cmd_bin))

    env_var = "ANTHROPIC_API_KEY" if provider_name == "claude" else "GEMINI_API_KEY"
    api_key = os.environ.get(env_var, "").strip()
    checks["api_key_set"] = bool(api_key)

    if provider_name == "gemini" and api_key:
        try:
            from google import genai

            client = genai.Client(api_key=api_key)
            available = set()
            for m in client.models.list():
                name = getattr(m, "name", "") or ""
                available.add(name.removeprefix("models/"))
            targets = [checks["builder_model"], checks["reviewer_model"]]
            missing = [t for t in dict.fromkeys(targets) if t not in available]
            checks["models_verified"] = len(missing) == 0
            checks["missing_models"] = missing
        except Exception as e:
            checks["models_verified"] = False
            checks["models_error"] = str(e)

    checks["ok"] = bool(
        checks["repo_exists"]
        and checks["git_installed"]
        and checks["build_tool_ok"]
        and checks["api_key_set"]
        and (checks["models_verified"] is not False)
    )
    return checks


def clean_worktrees(
    repo_root: str,
    dry_run: bool = False,
    delete_branches: bool = False,
) -> Dict[str, Any]:
    """Removes sibling `<repo>-wt-*` git worktrees and prunes stale metadata."""
    root = Path(repo_root).resolve()
    prefix = f"{root.name}-wt-"
    removed: List[str] = []
    deleted_branches: List[str] = []

    try:
        proc = subprocess.run(
            ["git", "worktree", "list", "--porcelain"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
        worktree_entries: List[Dict[str, str]] = []
        current: Dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if not line.strip():
                if current:
                    worktree_entries.append(current)
                    current = {}
                continue
            if line.startswith("worktree "):
                current["path"] = line.split(" ", 1)[1].strip()
            elif line.startswith("branch "):
                current["branch"] = line.split(" ", 1)[1].strip().removeprefix("refs/heads/")
        if current:
            worktree_entries.append(current)
    except Exception:
        worktree_entries = []

    for entry in worktree_entries:
        wt_path = Path(entry.get("path", ""))
        if not wt_path.name.startswith(prefix):
            continue
        removed.append(str(wt_path))
        branch = entry.get("branch", "")
        if not dry_run:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt_path)], cwd=root, capture_output=True)
            if delete_branches and branch.startswith("feat/"):
                del_proc = subprocess.run(["git", "branch", "-D", branch], cwd=root, capture_output=True)
                if del_proc.returncode == 0:
                    deleted_branches.append(branch)

    if not dry_run:
        subprocess.run(["git", "worktree", "prune"], cwd=root, capture_output=True)

    return {
        "repo": str(root),
        "dry_run": dry_run,
        "worktrees": removed,
        "deleted_branches": deleted_branches,
    }


def copy_worktree_files(repo_root: Path, wt_path: Path, rel_paths: List[str]) -> List[str]:
    """Copies gitignored local files (e.g. local.properties, google-services.json) into a new worktree."""
    copied: List[str] = []
    for rel in rel_paths:
        src = repo_root / rel
        if not src.is_file():
            continue
        dst = wt_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(rel)
    return copied
