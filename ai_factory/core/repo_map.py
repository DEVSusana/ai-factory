import os
import re
from pathlib import Path
from typing import List, Optional

from ai_factory.core.system_tools import IGNORED_DIRS, extract_allowed_scope_paths, is_path_in_scope

SOURCE_EXTS = {".kt", ".kts", ".java", ".py"}

SYMBOL_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|open|abstract|sealed|data|value|suspend|inline)\s+)*"
    r"(class|interface|object|enum\s+class|fun|def|typealias)\s+([A-Za-z_][A-Za-z0-9_]*)"
)


def _extract_symbols(file_path: Path, max_symbols: int = 8) -> List[str]:
    if file_path.suffix not in SOURCE_EXTS:
        return []
    symbols: List[str] = []
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                m = SYMBOL_RE.match(line)
                if m:
                    symbols.append(f"{m.group(1)} {m.group(2)}")
                    if len(symbols) >= max_symbols:
                        break
    except Exception:
        return []
    return symbols


def build_repo_map(
    workspace_root: str,
    spec_content: Optional[str] = None,
    max_files: int = 80,
    max_chars: int = 4000,
) -> str:
    """
    Builds a compact, zero-LLM repository map (paths + top-level symbols)
    prioritizing files inside the active spec's Scope.
    """
    root = Path(workspace_root).resolve()
    if not root.is_dir():
        return ""

    allowed_scope = extract_allowed_scope_paths(spec_content)
    in_scope_files: List[Path] = []
    other_files: List[Path] = []

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS and not d.startswith("."))
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if fpath.suffix not in SOURCE_EXTS:
                continue
            rel = fpath.relative_to(root).as_posix()
            if allowed_scope and is_path_in_scope(rel, allowed_scope):
                in_scope_files.append(fpath)
            else:
                other_files.append(fpath)

    ordered = (in_scope_files + other_files)[:max_files]
    if not ordered:
        return ""

    lines: List[str] = []
    total_chars = 0
    for fpath in ordered:
        rel = fpath.relative_to(root).as_posix()
        syms = _extract_symbols(fpath)
        entry = f"- {rel}" + (f" ({', '.join(syms)})" if syms else "")
        if total_chars + len(entry) + 1 > max_chars:
            lines.append("... [REPO MAP TRUNCATED] ...")
            break
        lines.append(entry)
        total_chars += len(entry) + 1

    return "\n".join(lines)
