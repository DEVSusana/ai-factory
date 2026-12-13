import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List


@dataclass
class ProjectConfig:
    """Per-repository contract loaded from `<repo>/.agents/factory.json`."""

    name: str
    persona: str = "Senior Staff Software Engineer"
    build_cmd: str = ""
    test_cmd: str = ""
    jit_rules: Dict[str, List[str]] = field(default_factory=dict)
    default_rules: List[str] = field(default_factory=list)
    review_rules: List[str] = field(default_factory=list)
    worktree_base_branch: str = "develop"
    worktree_copy_files: List[str] = field(default_factory=list)

    @classmethod
    def load(cls, repo_root: str) -> "ProjectConfig":
        root = Path(repo_root)
        config_path = root / ".agents" / "factory.json"
        if not config_path.exists():
            return cls(name=root.name)

        data = json.loads(config_path.read_text(encoding="utf-8"))
        return cls(
            name=data.get("name", root.name),
            persona=data.get("persona", "Senior Staff Software Engineer"),
            build_cmd=data.get("build_cmd", ""),
            test_cmd=data.get("test_cmd", ""),
            jit_rules=data.get("jit_rules", {}),
            default_rules=data.get("default_rules", []),
            review_rules=data.get("review_rules", []),
            worktree_base_branch=data.get("worktree_base_branch", "develop"),
            worktree_copy_files=data.get("worktree_copy_files", []),
        )

    @classmethod
    def default_for_stack(cls, repo_name: str, stack: str = "generic") -> "ProjectConfig":
        if stack == "android":
            return cls(
                name=repo_name,
                persona="Senior Android Staff Engineer",
                build_cmd="./gradlew compileDebugKotlin",
                test_cmd="./gradlew test",
                jit_rules={
                    "domain/": [".agents/rules/domain.md", "BUSINESS_RULES.md"],
                    "usecase": [".agents/rules/domain.md", "BUSINESS_RULES.md"],
                    "data/": [".agents/rules/data.md"],
                    "room": [".agents/rules/data.md"],
                    "presentation/": [".agents/rules/presentation.md"],
                    "compose": [".agents/rules/presentation.md"],
                    "test/": [".agents/rules/testing.md"],
                },
                default_rules=["BUSINESS_RULES.md"],
                review_rules=[
                    "Flag Android/AndroidX imports in domain/, GlobalScope usage, hardcoded secrets, or missing unit tests for new logic."
                ],
                worktree_base_branch="develop",
                worktree_copy_files=["local.properties", "app/google-services.json"],
            )
        if stack == "web":
            return cls(
                name=repo_name,
                persona="Senior Kotlin/Kobweb Web Engineer",
                build_cmd="./gradlew kobwebExport",
                test_cmd="",
                jit_rules={
                    "components/": [".agents/rules/ui_kobweb.md"],
                    "pages/": [".agents/rules/ui_kobweb.md"],
                    "styles/": [".agents/rules/ui_kobweb.md"],
                    "markdown/": [".agents/rules/blog_markdown.md"],
                },
                default_rules=[".agents/rules/ui_kobweb.md"],
                review_rules=[
                    "Flag unescaped raw HTML, broken internal links, hardcoded secrets, or Kobweb/Silk styling violations."
                ],
                worktree_base_branch="develop",
                worktree_copy_files=[],
            )
        return cls(name=repo_name)

    def save(self, repo_root: str) -> Path:
        config_path = Path(repo_root) / ".agents" / "factory.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return config_path
