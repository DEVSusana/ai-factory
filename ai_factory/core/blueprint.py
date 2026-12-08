import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

from ai_factory.core.swarm import SwarmOrchestrator
from ai_factory.project_config import ProjectConfig
from ai_factory.providers.base import BaseLLMProvider


@dataclass
class DecomposedSpec:
    """Single disjoint spec produced by BlueprintDecomposer."""

    slug: str
    title: str
    objective: str
    allowed_paths: List[str]
    forbidden_paths: List[str] = field(default_factory=list)
    acceptance_criteria: List[str] = field(default_factory=list)
    verification_commands: List[str] = field(default_factory=list)

    def to_markdown(self) -> str:
        allowed_md = "\n".join(f"  - `{p}`" for p in self.allowed_paths) or "  - `src/`"
        forbidden_md = "\n".join(f"  - `{p}`" for p in self.forbidden_paths) or "  - `AGENTS.md`"
        ac_md = "\n".join(f"- {ac}" for ac in self.acceptance_criteria) or "- Implementation compiles and passes tests."
        cmds_md = "\n".join(self.verification_commands) or "# Add verification command"
        return (
            f"# SPEC: {self.title}\n\n"
            f"**Estado:** APPROVED\n\n"
            f"## 1. Objetivo\n{self.objective}\n\n"
            f"## 2. Alcance (Scope)\n"
            f"- **Modificar / Crear:**\n{allowed_md}\n"
            f"- **PROHIBIDO modificar:**\n{forbidden_md}\n\n"
            f"## 3. Criterios de aceptación\n{ac_md}\n\n"
            f"## 6. Comandos de verificación\n```bash\n{cmds_md}\n```\n"
        )


class BlueprintDecomposer:
    """
    Decomposes a high-level Blueprint (e.g. a new white-label guild or multi-layer feature)
    into N disjoint specs with non-overlapping Scopes ready for SwarmOrchestrator.
    """

    def __init__(self, provider: BaseLLMProvider, repo_root: str):
        self.provider = provider
        self.repo_root = Path(repo_root).resolve()
        self.config = ProjectConfig.load(str(self.repo_root))

    def _parse_json_array(self, raw_text: str) -> List[Dict[str, Any]]:
        cleaned = raw_text.strip()
        fenced = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", cleaned, re.DOTALL)
        if fenced:
            cleaned = fenced.group(1)
        data = json.loads(cleaned)
        if not isinstance(data, list):
            raise ValueError("Blueprint decomposer expected a JSON array of spec objects.")
        return data

    def decompose(self, blueprint_text: str, output_dir: str = "specs/generated") -> List[Path]:
        """Generates disjoint spec files from a blueprint and validates zero scope overlap."""
        default_cmds = [c for c in (self.config.build_cmd, self.config.test_cmd) if c]
        prompt = (
            f"You are a Staff Architect decomposing a Blueprint for '{self.config.name}'.\n"
            "Return ONLY a JSON array of independent tasks with DISJOINT file/directory scopes "
            "(no two tasks may share or prefix-overlap any path in allowed_paths).\n"
            "Each item must have keys: slug, title, objective, allowed_paths (list), "
            "forbidden_paths (list), acceptance_criteria (list), verification_commands (list).\n\n"
            f"BLUEPRINT:\n{blueprint_text}"
        )
        response = self.provider.chat(
            messages=[{"role": "user", "content": prompt}],
            tools=[],
            system_prompt="Output valid JSON only.",
        )
        items = self._parse_json_array(response.content)

        out_root = Path(output_dir) if Path(output_dir).is_absolute() else self.repo_root / output_dir
        out_root.mkdir(parents=True, exist_ok=True)

        written_paths: List[Path] = []
        for idx, item in enumerate(items, start=1):
            slug = re.sub(r"[^a-z0-9]+", "-", str(item.get("slug", f"part-{idx}")).lower()).strip("-") or f"part-{idx}"
            spec = DecomposedSpec(
                slug=slug,
                title=str(item.get("title", slug)),
                objective=str(item.get("objective", "")),
                allowed_paths=list(item.get("allowed_paths") or []),
                forbidden_paths=list(item.get("forbidden_paths") or ["AGENTS.md"]),
                acceptance_criteria=list(item.get("acceptance_criteria") or []),
                verification_commands=list(item.get("verification_commands") or default_cmds),
            )
            dest = out_root / f"{slug}.md"
            dest.write_text(spec.to_markdown(), encoding="utf-8")
            written_paths.append(dest)

        swarm = SwarmOrchestrator(repo_root=str(self.repo_root))
        overlaps = swarm.detect_scope_overlaps([str(p) for p in written_paths])
        if overlaps:
            details = "\n".join(f"  - {o}" for o in overlaps)
            raise ValueError(f"Generated specs have overlapping Scopes:\n{details}")

        return written_paths
