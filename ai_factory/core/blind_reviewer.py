import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from ai_factory.core.system_tools import (
    extract_allowed_scope_paths,
    get_workspace_root,
    is_path_in_scope,
)
from ai_factory.project_config import ProjectConfig
from ai_factory.providers.base import BaseLLMProvider

MAX_DIFF_CHARS = 18000
MAX_CMD_OUTPUT_CHARS = 4000


@dataclass
class ReviewResult:
    """Structured verdict returned by the independent Blind Reviewer."""

    passed: bool
    verdict: str
    report: str
    changed_files: List[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    model: str = ""


class BlindReviewer:
    """
    Independent, read-only Blind Reviewer agent.
    Evaluates the Builder's git diff against the approved spec in a completely fresh
    context (no Builder reasoning history and no file-editing tools), after running
    deterministic scope and verification-command checks.
    """

    def __init__(
        self,
        provider: BaseLLMProvider,
        repo_root: Optional[str] = None,
        config: Optional[ProjectConfig] = None,
    ):
        self.provider = provider
        self.repo_root = os.path.abspath(repo_root) if repo_root else get_workspace_root()
        self.config = config or ProjectConfig.load(self.repo_root)

    def _get_changed_files(self) -> List[str]:
        """Returns modified, added, or untracked relative file paths from git status."""
        try:
            output = subprocess.check_output(
                ["git", "status", "--porcelain", "-uall"],
                cwd=self.repo_root,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            files = []
            for line in output.splitlines():
                if line.strip() and len(line) >= 4:
                    rel = line[3:].strip().strip('"')
                    if not rel.startswith(".agents/.telemetry/"):
                        files.append(rel)
            return files
        except Exception:
            return []

    def _format_untracked_diffs(self) -> str:
        """Formats untracked files as unified diffs so newly created files are visible to the reviewer."""
        try:
            output = subprocess.check_output(
                ["git", "ls-files", "--others", "--exclude-standard"],
                cwd=self.repo_root,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        except Exception:
            return ""

        blocks: List[str] = []
        for rel_path in [line.strip() for line in output.splitlines() if line.strip()]:
            if rel_path.startswith(".agents/.telemetry/"):
                continue
            full_path = os.path.join(self.repo_root, rel_path)
            if not os.path.isfile(full_path):
                continue
            try:
                with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.read().splitlines()
                added = "\n".join(f"+{line}" for line in lines)
                blocks.append(
                    f"diff --git a/{rel_path} b/{rel_path}\n"
                    f"new file mode 100644\n"
                    f"--- /dev/null\n"
                    f"+++ b/{rel_path}\n"
                    f"@@ -0,0 +1,{len(lines)} @@\n{added}"
                )
            except Exception:
                continue
        return "\n".join(blocks)

    def _get_git_diff(self) -> str:
        """Captures current working-tree, staged, and untracked file diffs against HEAD."""
        try:
            diff = subprocess.check_output(
                ["git", "diff", "HEAD"],
                cwd=self.repo_root,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            untracked = self._format_untracked_diffs()
            combined = "\n".join(part for part in (diff.strip(), untracked.strip()) if part)
            if len(combined) > MAX_DIFF_CHARS:
                return combined[:MAX_DIFF_CHARS] + "\n\n... [DIFF TRUNCATED DUE TO SIZE] ..."
            return combined
        except Exception as e:
            return f"ERROR capturing git diff: {e}"

    def _extract_allowed_scope_paths(self, spec_content: Optional[str]) -> List[str]:
        """Extracts allowed path prefixes/files from '## 2. Alcance (Scope)' of a spec contract."""
        return extract_allowed_scope_paths(spec_content)

    def _check_scope_violations(self, changed_files: List[str], allowed_paths: List[str]) -> List[str]:
        """Returns changed files that fall outside the spec's allowed path prefixes."""
        if not allowed_paths:
            return []
        return [changed for changed in changed_files if not is_path_in_scope(changed, allowed_paths)]

    def _extract_verification_commands(self, spec_content: Optional[str]) -> List[str]:
        """Extracts shell commands from the '## 6. Comandos de verificación' code block."""
        if not spec_content:
            return []

        section_match = re.search(
            r"##\s*6\.\s*Comandos de verificaci[oó]n.*?(?=\n##\s*\d+\.|\Z)",
            spec_content,
            re.DOTALL | re.IGNORECASE,
        )
        if not section_match:
            return []

        code_match = re.search(r"```(?:bash|sh)?\n(.*?)```", section_match.group(0), re.DOTALL)
        if not code_match:
            return []

        commands = []
        for line in code_match.group(1).splitlines():
            cmd = line.strip()
            if cmd and not cmd.startswith("#") and "<" not in cmd:
                commands.append(cmd)
        return commands

    def _run_verification_commands(self, commands: List[str]) -> Tuple[bool, str]:
        """Runs verification commands deterministically and returns (all_passed, formatted_log)."""
        if not commands:
            return True, "No deterministic verification commands specified in spec."

        logs = []
        for cmd in commands:
            try:
                proc = subprocess.run(
                    cmd,
                    shell=True,
                    cwd=self.repo_root,
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
                combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
                if len(combined) > MAX_CMD_OUTPUT_CHARS:
                    combined = "... [OUTPUT TRUNCATED] ...\n" + combined[-MAX_CMD_OUTPUT_CHARS:]
                logs.append(f"$ {cmd} -> exit {proc.returncode}\n{combined}")
                if proc.returncode != 0:
                    return False, "\n\n".join(logs)
            except Exception as e:
                logs.append(f"$ {cmd} -> ERROR: {e}")
                return False, "\n\n".join(logs)

        return True, "\n\n".join(logs)

    def _build_system_prompt(self) -> str:
        rules_lines = self.config.review_rules or [
            "Check Architecture & Safety: flag hardcoded secrets, unsafe patterns, and missing tests for new logic."
        ]
        project_rules_block = " ".join(rules_lines)
        return f"""You are an independent, strict {self.config.persona} acting as a Blind Reviewer for '{self.config.name}'.
You did NOT write this code and you have NO access to the Builder's reasoning.
Your ONLY job is to verify whether the actual git diff strictly satisfies the specification and engineering standards.

### REVIEW RULES (NON-NEGOTIABLE):
1. Check every Acceptance Criterion (AC) in the spec against the actual diff. If an AC is missing or only partially implemented, verdict MUST be FAIL.
2. Check Scope compliance: if the spec lists allowed/forbidden files, flag any unauthorized file modifications as FAIL.
3. Check Architecture & Safety: {project_rules_block}
4. Do NOT be lenient. Never assume something works if it is not visible in the diff.

### MANDATORY OUTPUT FORMAT:
Start your response with EXACTLY one of these two lines:
VERDICT: PASS
or
VERDICT: FAIL

Then provide:
- **Changed Files Check:** (in scope / out of scope)
- **Acceptance Criteria Check:** (status per AC)
- **Findings / Required Fixes:** (concrete list if FAIL, or "None" if PASS)
"""

    def review(
        self,
        goal: str,
        spec_content: Optional[str] = None,
        git_diff: Optional[str] = None,
        changed_files: Optional[List[str]] = None,
        verification_commands: Optional[List[str]] = None,
    ) -> ReviewResult:
        """
        Runs deterministic scope & verification checks, then an isolated zero-tool LLM review.
        """
        files = changed_files if changed_files is not None else self._get_changed_files()
        diff = git_diff if git_diff is not None else self._get_git_diff()

        if not files and not diff.strip():
            return ReviewResult(
                passed=False,
                verdict="FAIL",
                report="VERDICT: FAIL\n\nNo modified or added files were detected in the workspace.",
                changed_files=[],
            )

        # 1. Deterministic Scope Check
        allowed_paths = self._extract_allowed_scope_paths(spec_content)
        violations = self._check_scope_violations(files, allowed_paths)
        if violations:
            violation_list = "\n".join(f"  - {v}" for v in violations)
            return ReviewResult(
                passed=False,
                verdict="FAIL",
                report=(
                    "VERDICT: FAIL\n\n"
                    "- **Changed Files Check:** SCOPE VIOLATION detected outside spec.\n"
                    f"- **Out-of-scope files:**\n{violation_list}\n"
                    "- **Findings / Required Fixes:** Revert or remove changes outside the approved Scope."
                ),
                changed_files=files,
            )

        # 2. Deterministic Verification Commands
        cmds = (
            verification_commands
            if verification_commands is not None
            else self._extract_verification_commands(spec_content)
        )
        if cmds:
            print(f"🧪 BlindReviewer: running {len(cmds)} verification command(s)...", flush=True)
        cmds_passed, cmds_log = self._run_verification_commands(cmds)
        if not cmds_passed:
            return ReviewResult(
                passed=False,
                verdict="FAIL",
                report=(
                    "VERDICT: FAIL\n\n"
                    "- **Verification Commands:** Deterministic checks FAILED.\n"
                    f"```\n{cmds_log}\n```"
                ),
                changed_files=files,
            )

        spec_section = spec_content if spec_content else f"Direct Goal (no formal spec file): {goal}"
        files_list = "\n".join(f"- {f}" for f in files) if files else "- (none detected)"

        user_prompt = (
            f"### SPECIFICATION / GOAL:\n{spec_section}\n\n"
            f"### CHANGED FILES ({len(files)}):\n{files_list}\n\n"
            f"### DETERMINISTIC VERIFICATION OUTPUT:\n{cmds_log}\n\n"
            f"### GIT DIFF:\n```diff\n{diff}\n```\n"
        )

        reviewer_model = getattr(self.provider, "model", "reviewer")
        print(f"⚖️ BlindReviewer: requesting LLM verdict ({reviewer_model})...", flush=True)
        response = self.provider.chat(
            messages=[{"role": "user", "content": user_prompt}],
            tools=[],
            system_prompt=self._build_system_prompt(),
        )

        report = (response.content or "").strip()
        first_line = report.splitlines()[0].strip().upper() if report else ""
        passed = "VERDICT: PASS" in first_line

        return ReviewResult(
            passed=passed,
            verdict="PASS" if passed else "FAIL",
            report=report,
            changed_files=files,
            input_tokens=int(getattr(response, "input_tokens", 0) or 0),
            output_tokens=int(getattr(response, "output_tokens", 0) or 0),
            cached_tokens=int(getattr(response, "cached_tokens", 0) or 0),
            model=getattr(response, "model", "") or getattr(self.provider, "model", ""),
        )
