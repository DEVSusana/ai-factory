import os
import time
from typing import Any, Dict, List, Optional

from ai_factory.core.blind_reviewer import BlindReviewer
from ai_factory.core.interactive import (
    INTERACTIVE_TOOLS,
    execute_interactive_tool,
    show_diff_and_confirm,
)
from ai_factory.core.system_tools import (
    SYSTEM_TOOLS,
    execute_system_tool,
    extract_allowed_scope_paths,
    get_workspace_root,
    set_allowed_scope,
)
from ai_factory.core.telemetry import RunLedger, RunRecord
from ai_factory.project_config import ProjectConfig
from ai_factory.providers.base import BaseLLMProvider


class AgenticEngine:
    """
    Model-agnostic Spec-Driven ReAct engine parameterized by ProjectConfig.
    Operates on any target repository with cache-stable prefix + JIT rules,
    write-time scope enforcement, BlindReviewer verification, and FinOps telemetry.
    """

    def __init__(
        self,
        provider: BaseLLMProvider,
        config: ProjectConfig,
        review_provider: Optional[BaseLLMProvider] = None,
        max_iterations: int = 30,
        enable_blind_review: bool = True,
        max_review_rounds: int = 1,
    ):
        self.provider = provider
        self.config = config
        self.review_provider = review_provider or provider
        self.max_iterations = max_iterations
        self.enable_blind_review = enable_blind_review
        self.max_review_rounds = max_review_rounds
        self.tools = SYSTEM_TOOLS + INTERACTIVE_TOOLS

    def _load_project_guidelines(self, workspace_root: str) -> str:
        agents_md = os.path.join(workspace_root, "AGENTS.md")
        if os.path.exists(agents_md):
            with open(agents_md, "r", encoding="utf-8") as f:
                return f"### PROJECT CONSTITUTION (AGENTS.md):\n{f.read()}"
        return ""

    def _select_jit_rule_files(self, spec_content: Optional[str] = None) -> List[str]:
        if not spec_content:
            all_configured = [p for paths in self.config.jit_rules.values() for p in paths]
            return list(dict.fromkeys(self.config.default_rules + all_configured))

        lower_spec = spec_content.lower()
        selected: List[str] = []
        for token, rule_paths in self.config.jit_rules.items():
            if token.lower() in lower_spec:
                selected.extend(rule_paths)

        if not selected:
            selected.extend(self.config.default_rules)

        return list(dict.fromkeys(selected))

    def _load_jit_rules(self, workspace_root: str, spec_content: Optional[str] = None) -> str:
        sections = []
        for rel_path in self._select_jit_rule_files(spec_content):
            full_path = os.path.join(workspace_root, rel_path)
            if os.path.exists(full_path):
                with open(full_path, "r", encoding="utf-8") as f:
                    sections.append(f"### JUST-IN-TIME RULE ({rel_path}):\n{f.read()}")
        return "\n\n".join(sections)

    def _build_system_prompt(self, workspace_root: str, spec_content: Optional[str] = None) -> str:
        verify_lines = []
        if self.config.build_cmd:
            verify_lines.append(f"   - **BUILD CHECK:** Run `{self.config.build_cmd}` using `run_command`.")
        if self.config.test_cmd:
            verify_lines.append(f"   - **TESTS:** Run `{self.config.test_cmd}` using `run_command`.")
        verify_block = "\n".join(verify_lines) if verify_lines else "   - **VERIFY:** Run the project's verification commands from the spec."

        base_prompt = f"""You are a {self.config.persona} operating as an autonomous development agent on '{self.config.name}'.

{self._load_project_guidelines(workspace_root)}

### STRICT AGENTIC OPERATING PROTOCOL:
1. **Spec-Driven & ReAct Execution:** Inspect files before editing, apply minimal changes, and verify.
2. **SURGICAL PRECISION:** Never rewrite whole files when refactoring or fixing; use `patch_file` for targeted edits.
3. **HONESTY & NO GUESSWORK:** Call `ask_human` immediately if requirements are ambiguous.
4. **VERIFICATION:**
{verify_block}
5. **TERMINATION:** Once verified, stop calling tools and summarize your changes and verification results.
"""
        jit_rules = self._load_jit_rules(workspace_root, spec_content)
        if jit_rules:
            base_prompt += f"\n\n{jit_rules}"
        if spec_content:
            base_prompt += f"\n\n### ACTIVE FEATURE SPECIFICATION:\n{spec_content}"
        return base_prompt

    def _dispatch_tool(self, name: str, args: Dict[str, Any]) -> str:
        if any(t["name"] == name for t in SYSTEM_TOOLS):
            return execute_system_tool(name, args)
        if any(t["name"] == name for t in INTERACTIVE_TOOLS):
            return execute_interactive_tool(name, args)
        return f"ERROR: Tool '{name}' is not registered."

    def run(self, goal: str, spec_file: Optional[str] = None, auto_approve: bool = False) -> bool:
        workspace_root = get_workspace_root()
        spec_content = None
        if spec_file:
            full_spec_path = spec_file if os.path.isabs(spec_file) else os.path.join(workspace_root, spec_file)
            if os.path.exists(full_spec_path):
                with open(full_spec_path, "r", encoding="utf-8") as f:
                    spec_content = f.read()

        set_allowed_scope(extract_allowed_scope_paths(spec_content))
        record = RunRecord(
            project=self.config.name,
            goal=goal,
            spec_file=spec_file,
            model=getattr(self.provider, "model", ""),
        )
        start_time = time.monotonic()
        try:
            return self._run_loop(
                goal=goal,
                spec_content=spec_content,
                workspace_root=workspace_root,
                record=record,
                auto_approve=auto_approve,
            )
        finally:
            record.duration_sec = round(time.monotonic() - start_time, 2)
            try:
                RunLedger(repo_root=workspace_root).append(record)
                print(record.format_summary_line())
            except Exception:
                pass
            set_allowed_scope(None)

    def _run_loop(
        self,
        goal: str,
        spec_content: Optional[str],
        workspace_root: str,
        record: RunRecord,
        auto_approve: bool = False,
    ) -> bool:
        system_prompt = self._build_system_prompt(workspace_root, spec_content)
        messages: List[Dict[str, Any]] = [{"role": "user", "content": goal}]
        iteration = 0
        review_round = 0

        while iteration < self.max_iterations:
            try:
                response = self.provider.chat(messages=messages, tools=self.tools, system_prompt=system_prompt)
                record.record_response(response)
            except Exception as e:
                print(f"❌ Error in LLM call: {e}")
                record.iterations = iteration
                record.outcome = "error"
                return False

            if not response.has_tool_calls:
                if self.enable_blind_review:
                    reviewer = BlindReviewer(provider=self.review_provider, repo_root=workspace_root)
                    review_result = reviewer.review(goal=goal, spec_content=spec_content)
                    record.blind_review_passed = review_result.passed
                    print(f"\n{review_result.report}\n")
                    if not review_result.passed:
                        if review_round < self.max_review_rounds:
                            review_round += 1
                            messages.append({"role": "assistant", "content": response.content or ""})
                            messages.append({
                                "role": "user",
                                "content": f"Blind Reviewer rejected your diff. Fix ONLY these issues:\n\n{review_result.report}",
                            })
                            iteration += 1
                            continue
                        record.iterations = iteration + 1
                        record.outcome = "blind_review_failed"
                        return False

                approved = True if auto_approve else show_diff_and_confirm()
                record.iterations = iteration + 1
                record.outcome = "approved" if approved else "rejected"
                return approved

            messages.append({
                "role": "assistant",
                "content": response.content,
                "tool_calls": [{"id": tc.id, "name": tc.name, "args": tc.args} for tc in response.tool_calls],
                "raw": response.raw,
            })

            tool_responses = []
            for tc in response.tool_calls:
                record.tool_calls += 1
                tool_output = self._dispatch_tool(tc.name, tc.args)
                tool_responses.append({"tool_call_id": tc.id, "tool_name": tc.name, "content": tool_output})

            messages.append({"role": "tool_results", "tools": tool_responses})
            iteration += 1

        record.iterations = iteration
        record.outcome = "max_iterations"
        return False
