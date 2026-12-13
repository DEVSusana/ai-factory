import json
import os
import time
from typing import Any, Dict, List, Optional

from ai_factory.core.blind_reviewer import BlindReviewer
from ai_factory.core.interactive import (
    INTERACTIVE_TOOLS,
    execute_interactive_tool,
    show_diff_and_confirm,
)
from ai_factory.core.repo_map import build_repo_map
from ai_factory.core.system_tools import (
    SYSTEM_TOOLS,
    ToolContext,
    execute_system_tool,
    extract_allowed_scope_paths,
    get_workspace_root,
    reset_tool_context,
    use_tool_context,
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
        max_cost_usd: Optional[float] = None,
        ledger_repo_root: Optional[str] = None,
    ):
        self.provider = provider
        self.config = config
        self.review_provider = review_provider or provider
        self.max_iterations = max_iterations
        self.enable_blind_review = enable_blind_review
        self.max_review_rounds = max_review_rounds
        self.max_cost_usd = max_cost_usd
        self.ledger_repo_root = ledger_repo_root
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
        repo_map = build_repo_map(workspace_root, spec_content=spec_content)
        if repo_map:
            base_prompt += f"\n\n### REPOSITORY MAP (paths & symbols):\n{repo_map}"
        if spec_content:
            base_prompt += f"\n\n### ACTIVE FEATURE SPECIFICATION:\n{spec_content}"
        return base_prompt

    def _dispatch_tool(self, name: str, args: Dict[str, Any]) -> str:
        if any(t["name"] == name for t in SYSTEM_TOOLS):
            return execute_system_tool(name, args)
        if any(t["name"] == name for t in INTERACTIVE_TOOLS):
            return execute_interactive_tool(name, args)
        return f"ERROR: Tool '{name}' is not registered."

    def _compact_tool_results(self, messages: List[Dict[str, Any]], keep_recent: int = 2, max_chars: int = 800) -> None:
        """Truncates verbose tool outputs in older turns to prevent quadratic token growth."""
        tool_indices = [i for i, m in enumerate(messages) if m.get("role") == "tool_results"]
        for idx in tool_indices[:-keep_recent] if len(tool_indices) > keep_recent else []:
            for tr in messages[idx].get("tools", []):
                content = str(tr.get("content", ""))
                if len(content) > max_chars:
                    tr["content"] = (
                        content[:200]
                        + "\n... [TRUNCATED OLD TOOL OUTPUT FOR FINOPS] ...\n"
                        + content[-(max_chars - 200):]
                    )

    def dry_run(self, goal: str, spec_file: Optional[str] = None) -> Dict[str, Any]:
        """Zero-cost preflight: resolves prompt, JIT rules, scope, and estimated base tokens without calling an LLM."""
        workspace_root = get_workspace_root()
        spec_content = None
        if spec_file:
            full_spec_path = spec_file if os.path.isabs(spec_file) else os.path.join(workspace_root, spec_file)
            if os.path.exists(full_spec_path):
                with open(full_spec_path, "r", encoding="utf-8") as f:
                    spec_content = f.read()

        system_prompt = self._build_system_prompt(workspace_root, spec_content)
        jit_files = self._select_jit_rule_files(spec_content)
        allowed_scope = extract_allowed_scope_paths(spec_content)
        reviewer = BlindReviewer(provider=self.review_provider, repo_root=workspace_root, config=self.config)
        verification_cmds = reviewer._extract_verification_commands(spec_content)
        estimated_base_tokens = (len(system_prompt) + len(goal)) // 4

        return {
            "project": self.config.name,
            "persona": self.config.persona,
            "builder_model": getattr(self.provider, "model", ""),
            "reviewer_model": getattr(self.review_provider, "model", ""),
            "jit_rules_selected": jit_files,
            "allowed_scope": allowed_scope,
            "verification_commands": verification_cmds,
            "review_rules": self.config.review_rules,
            "estimated_base_input_tokens": estimated_base_tokens,
            "max_cost_usd": self.max_cost_usd,
        }

    def run(self, goal: str, spec_file: Optional[str] = None, auto_approve: bool = False) -> bool:
        workspace_root = get_workspace_root()
        spec_content = None
        if spec_file:
            full_spec_path = spec_file if os.path.isabs(spec_file) else os.path.join(workspace_root, spec_file)
            if os.path.exists(full_spec_path):
                with open(full_spec_path, "r", encoding="utf-8") as f:
                    spec_content = f.read()

        ctx = ToolContext(
            workspace_root=workspace_root,
            allowed_scope=extract_allowed_scope_paths(spec_content) or None,
        )
        ctx_token = use_tool_context(ctx)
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
                RunLedger(repo_root=self.ledger_repo_root or workspace_root).append(record)
                print(record.format_summary_line())
            except Exception:
                pass
            reset_tool_context(ctx_token)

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
        last_tool_sig: Optional[str] = None
        repeat_count = 0

        while iteration < self.max_iterations:
            self._compact_tool_results(messages)
            builder_model = getattr(self.provider, "model", "builder")
            print(f"🤖 [Iter {iteration + 1}/{self.max_iterations}] Calling {builder_model}...", flush=True)
            try:
                response = self.provider.chat(messages=messages, tools=self.tools, system_prompt=system_prompt)
                record.record_response(response)
            except Exception as e:
                print(f"❌ Error in LLM call: {e}")
                record.iterations = iteration
                record.outcome = "error"
                return False

            if self.max_cost_usd is not None and record.estimated_cost_usd >= self.max_cost_usd:
                print(f"🛑 FinOps budget limit reached (${record.estimated_cost_usd:.4f} >= ${self.max_cost_usd:.4f}). Stopping.")
                record.iterations = iteration + 1
                record.outcome = "budget_exceeded"
                return False

            if not response.has_tool_calls:
                if self.enable_blind_review:
                    reviewer_model = getattr(self.review_provider, "model", "reviewer")
                    print(f"🔍 Running BlindReviewer ({reviewer_model})...", flush=True)
                    reviewer = BlindReviewer(provider=self.review_provider, repo_root=workspace_root, config=self.config)
                    review_result = reviewer.review(goal=goal, spec_content=spec_content)
                    record.record_response(review_result)
                    record.blind_review_passed = review_result.passed
                    print(f"\n{review_result.report}\n")
                    if self.max_cost_usd is not None and record.estimated_cost_usd >= self.max_cost_usd:
                        print(f"🛑 FinOps budget limit reached after review (${record.estimated_cost_usd:.4f} >= ${self.max_cost_usd:.4f}).")
                        record.iterations = iteration + 1
                        record.outcome = "budget_exceeded"
                        return False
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

            tool_sig = json.dumps(
                [{"name": tc.name, "args": tc.args} for tc in response.tool_calls],
                sort_keys=True,
                default=str,
            )
            if tool_sig == last_tool_sig:
                repeat_count += 1
                if repeat_count >= 3:
                    print("🛑 Stall detected: identical tool calls repeated 3 times. Stopping.")
                    record.iterations = iteration + 1
                    record.outcome = "stalled"
                    return False
            else:
                last_tool_sig = tool_sig
                repeat_count = 1

            messages.append({
                "role": "assistant",
                "content": response.content,
                "tool_calls": [{"id": tc.id, "name": tc.name, "args": tc.args} for tc in response.tool_calls],
                "raw": response.raw,
            })

            tool_responses = []
            for tc in response.tool_calls:
                record.tool_calls += 1
                target_arg = tc.args.get("path") or tc.args.get("command") or tc.args.get("directory") or ""
                target_preview = f" {str(target_arg)[:80]}" if target_arg else ""
                print(f"🔧 [{tc.name}]{target_preview}", flush=True)
                tool_output = self._dispatch_tool(tc.name, tc.args)
                tool_responses.append({"tool_call_id": tc.id, "tool_name": tc.name, "content": tool_output})

            messages.append({"role": "tool_results", "tools": tool_responses})
            iteration += 1

        record.iterations = iteration
        record.outcome = "max_iterations"
        return False
