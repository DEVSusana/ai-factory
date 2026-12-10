import json
import os
import subprocess
import urllib.request
from pathlib import Path
from typing import List, Optional, Tuple

from ai_factory.core.blind_reviewer import BlindReviewer, MAX_DIFF_CHARS, ReviewResult
from ai_factory.project_config import ProjectConfig
from ai_factory.providers.base import BaseLLMProvider


EXCLUDE_PREFIXES = (
    "build/",
    ".gradle/",
    ".kotlin/",
    ".kobweb/",
    "node_modules/",
    "public/",
    ".agents/.telemetry/",
)
EXCLUDE_SUFFIXES = (".map", ".lock")


class PRReviewer:
    """
    CI-ready Pull Request reviewer powered by ProjectConfig + BlindReviewer.
    Uses GitHub's REST API via urllib when GITHUB_TOKEN and PR event context are present,
    requiring zero external GitHub SDK dependencies.
    """

    def __init__(
        self,
        provider: BaseLLMProvider,
        repo_root: str,
        config: Optional[ProjectConfig] = None,
    ):
        self.provider = provider
        self.repo_root = Path(repo_root).resolve()
        self.config = config or ProjectConfig.load(str(self.repo_root))

    def _resolve_base_ref(self, base_ref: Optional[str] = None) -> str:
        if base_ref:
            return base_ref
        gh_base = os.environ.get("GITHUB_BASE_REF", "").strip()
        if gh_base:
            return f"origin/{gh_base}"
        return "HEAD~1"

    def _get_pr_diff_and_files(self, base_ref: str) -> Tuple[List[str], str]:
        try:
            files_out = subprocess.check_output(
                ["git", "diff", "--name-only", f"{base_ref}...HEAD"],
                cwd=self.repo_root,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        except Exception:
            files_out = subprocess.check_output(
                ["git", "diff", "--name-only", "HEAD"],
                cwd=self.repo_root,
                stderr=subprocess.DEVNULL,
                text=True,
            )

        files = [
            line.strip()
            for line in files_out.splitlines()
            if line.strip()
            and not line.strip().startswith(EXCLUDE_PREFIXES)
            and not line.strip().endswith(EXCLUDE_SUFFIXES)
        ]
        if not files:
            return [], ""

        try:
            diff = subprocess.check_output(
                ["git", "diff", f"{base_ref}...HEAD", "--"] + files,
                cwd=self.repo_root,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        except Exception:
            diff = subprocess.check_output(
                ["git", "diff", "HEAD", "--"] + files,
                cwd=self.repo_root,
                stderr=subprocess.DEVNULL,
                text=True,
            )

        if len(diff) > MAX_DIFF_CHARS:
            diff = diff[:MAX_DIFF_CHARS] + "\n\n... [DIFF TRUNCATED DUE TO SIZE] ..."
        return files, diff

    def _extract_pr_number(self) -> Optional[int]:
        event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
        if event_path and os.path.exists(event_path):
            try:
                payload = json.loads(Path(event_path).read_text(encoding="utf-8"))
                pr_num = payload.get("pull_request", {}).get("number")
                if pr_num:
                    return int(pr_num)
            except Exception:
                pass
        return None

    def post_pr_comment(self, body: str) -> bool:
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
        pr_number = self._extract_pr_number()
        if not (token and repo and pr_number):
            return False

        url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments"
        req = urllib.request.Request(
            url,
            data=json.dumps({"body": body}).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "ai-factory-pr-reviewer",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return 200 <= resp.status < 300

    def review_pr(
        self,
        base_ref: Optional[str] = None,
        post_comment: bool = True,
    ) -> ReviewResult:
        resolved_base = self._resolve_base_ref(base_ref)
        files, diff = self._get_pr_diff_and_files(resolved_base)
        if not files and not diff.strip():
            return ReviewResult(
                passed=True,
                verdict="PASS",
                report="VERDICT: PASS\n\nNo reviewable file changes detected in PR.",
                changed_files=[],
            )

        reviewer = BlindReviewer(provider=self.provider, repo_root=str(self.repo_root), config=self.config)
        result = reviewer.review(
            goal=f"Review Pull Request diff for '{self.config.name}' against {resolved_base}.",
            spec_content=None,
            git_diff=diff,
            changed_files=files,
            verification_commands=[],
        )

        status_icon = "✅" if result.passed else "⚠️"
        comment_body = (
            f"## 🤖 AI Factory PR Review ({self.config.name}) {status_icon}\n\n"
            f"**Persona:** `{self.config.persona}` | **Model:** `{result.model or getattr(self.provider, 'model', '')}`\n\n"
            f"{result.report}\n"
        )

        if post_comment:
            try:
                self.post_pr_comment(comment_body)
            except Exception as e:
                print(f"⚠️ Failed to post PR comment: {e}")

        return result
