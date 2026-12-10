import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ai_factory.project_config import ProjectConfig
from ai_factory.providers.base import BaseLLMProvider


APPROVAL_KEYWORDS = {
    "ok",
    "approved",
    "approve",
    "yes",
    "y",
    "done",
    "aprobado",
    "aprobar",
    "sí",
    "si",
    "listo",
}


class SpecInterviewer:
    """
    Optional interactive Specification Interview Engine (Phase 1: Think and Agree).
    Dialogues with the developer to turn an idea into an approved spec contract in `specs/`.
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
        self.specs_dir = self.repo_root / "specs"
        self.specs_dir.mkdir(parents=True, exist_ok=True)

    def _load_guidelines(self) -> str:
        sections: List[str] = []
        candidates = ["AGENTS.md"] + list(self.config.default_rules)
        for rel in dict.fromkeys(candidates):
            p = self.repo_root / rel
            if p.exists():
                sections.append(f"### {rel}:\n{p.read_text(encoding='utf-8')}")
        return "\n\n".join(sections)

    def _load_template(self) -> str:
        template_path = self.specs_dir / "_TEMPLATE.md"
        if template_path.exists():
            return template_path.read_text(encoding="utf-8")
        verify_cmd = self.config.build_cmd or "# Add verification command"
        return (
            "# SPEC: [Short title]\n"
            "- **Estado:** DRAFT | APPROVED\n"
            "- **Rama / Worktree:** `feat/<slug>`\n\n"
            "## 1. Objetivo\n...\n\n"
            "## 2. Alcance (Scope)\n- **Modificar / Crear:**\n  - `path/to/file`\n"
            "- **PROHIBIDO modificar:**\n  - `AGENTS.md`\n\n"
            "## 3. Criterios de aceptación\n- [ ] **AC1:** ...\n\n"
            f"## 6. Comandos de verificación\n```bash\n{verify_cmd}\n```\n"
        )

    def _build_interviewer_prompt(self) -> str:
        template = self._load_template()
        return f"""You are a {self.config.persona} for '{self.config.name}' conducting a Spec Planning Interview.
Your goal is to help the developer convert their feature idea into a crystal-clear, unambiguous Technical Specification (.md) contract.

{self._load_guidelines()}

### MANDATORY SPEC CONTRACT TEMPLATE:
```markdown
{template}
```

### YOUR INTERVIEW PROTOCOL:
1. Analyze the feature idea against the project's architecture and rules.
2. Ask 2-3 precise questions per turn focusing on exact Scope paths (`## 2. Alcance`), edge cases, acceptance criteria, and verification commands (`## 6. Comandos de verificación`).
3. Put conversational questions OUTSIDE the spec markers, and ALWAYS wrap the updated draft between `<!-- SPEC_START -->` and `<!-- SPEC_END -->`.
4. Keep `Estado: DRAFT` until the developer explicitly approves (e.g. 'OK', 'Approved', 'Sí').
"""

    def _extract_clean_spec(self, latest_reply: str, messages: List[Dict[str, Any]], system_prompt: str) -> str:
        match = re.search(r"<!--\s*SPEC_START\s*-->(.*?)<!--\s*SPEC_END\s*-->", latest_reply, re.DOTALL)
        if match:
            clean_spec = match.group(1).strip()
        else:
            consolidation_messages = list(messages) + [
                {"role": "assistant", "content": latest_reply},
                {
                    "role": "user",
                    "content": (
                        "The spec is approved. Output ONLY the final clean Markdown specification following the template, "
                        "with no greetings or extra commentary."
                    ),
                },
            ]
            try:
                response = self.provider.chat(
                    messages=consolidation_messages,
                    tools=[],
                    system_prompt=system_prompt,
                )
                clean_spec = (response.content or "").strip()
            except Exception:
                clean_spec = latest_reply.strip()

        clean_spec = re.sub(
            r"(\*\*Estado:\*\*\s*)(DRAFT\s*\|\s*APPROVED|DRAFT)",
            r"\1APPROVED",
            clean_spec,
            flags=re.IGNORECASE,
        )
        return clean_spec

    def _build_spec_slug(self, clean_spec: str, initial_idea: str, max_len: int = 45) -> str:
        candidate = ""
        branch_match = re.search(r"feat/([a-zA-Z0-9_-]+)", clean_spec)
        if branch_match and "<" not in branch_match.group(1):
            candidate = branch_match.group(1)
        else:
            title_match = re.search(r"^#\s*(?:SPEC(?:IFICATION)?:\s*)?(.+)$", clean_spec, re.MULTILINE)
            if title_match and "[" not in title_match.group(1):
                candidate = title_match.group(1)

        if not candidate.strip():
            candidate = initial_idea

        ascii_text = unicodedata.normalize("NFKD", candidate).encode("ascii", "ignore").decode("ascii").lower()
        slug = re.sub(r"[^a-z0-9]+", "_", ascii_text).strip("_")
        if len(slug) > max_len:
            truncated = slug[:max_len]
            if "_" in truncated:
                truncated = truncated.rsplit("_", 1)[0]
            slug = truncated.strip("_")
        return slug or "feature_spec"

    def interview(
        self,
        initial_idea: str,
        input_fn: Callable[[str], str] = input,
    ) -> str:
        """Runs the interactive interview loop and returns the relative path to the saved spec."""
        system_prompt = self._build_interviewer_prompt()
        messages: List[Dict[str, Any]] = [
            {
                "role": "user",
                "content": f"I want to define the technical specification for: '{initial_idea}'",
            }
        ]

        print(f"\n🧠 [SPEC INTERVIEW: {self.config.name}] Idea: {initial_idea}")
        print("Type 'OK' / 'APPROVED' when satisfied, or answer the questions to refine.\n")

        latest_spec_draft = ""
        turn = 1

        while True:
            print(f"⏳ [Turn {turn}] Architect is analyzing...")
            try:
                response = self.provider.chat(messages=messages, tools=[], system_prompt=system_prompt)
            except Exception as e:
                print(f"❌ Error connecting to model: {e}")
                return ""

            agent_reply = response.content or ""
            latest_spec_draft = agent_reply
            print(f"\n🤖 [ARCHITECT]\n{agent_reply}\n")

            try:
                user_feedback = input_fn("👉 Your response (or 'OK' to approve): ").strip()
                while not user_feedback:
                    user_feedback = input_fn("👉 Please enter a response: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nInterview cancelled.")
                return ""

            if user_feedback.lower() in APPROVAL_KEYWORDS:
                break

            messages.append({"role": "assistant", "content": agent_reply})
            messages.append({"role": "user", "content": user_feedback})
            turn += 1

        clean_spec = self._extract_clean_spec(latest_spec_draft, messages, system_prompt)
        slug = self._build_spec_slug(clean_spec, initial_idea)
        spec_path = self.specs_dir / f"{slug}.md"

        if clean_spec.lstrip().startswith("# "):
            spec_path.write_text(f"{clean_spec}\n", encoding="utf-8")
        else:
            spec_path.write_text(f"# SPEC: {initial_idea}\n\n{clean_spec}\n", encoding="utf-8")

        rel_path = os.path.relpath(spec_path, self.repo_root)
        print(f"\n✅ Spec saved to: {rel_path}")
        print(f"   Preflight ($0): ai-factory dry-run --repo {self.repo_root} --spec {rel_path}")
        print(f"   Execute:        ai-factory run --repo {self.repo_root} --spec {rel_path}\n")
        return rel_path
