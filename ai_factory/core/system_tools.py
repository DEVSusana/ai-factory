import os
import re
import fnmatch
import subprocess
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Dict, Any, List, Optional, Tuple

IGNORED_DIRS = {
    ".git",
    ".gradle",
    ".idea",
    ".kotlin",
    ".kobweb",
    ".venv",
    ".venv_agente",
    ".agents",
    "__pycache__",
    "build",
    "node_modules",
    "public",
    "kotlin-js-store",
}
MAX_CMD_OUTPUT_CHARS = 4500

@dataclass
class ToolContext:
    """Isolated per-engine tool execution context (workspace root & allowed write scope)."""

    workspace_root: Optional[str] = None
    allowed_scope: Optional[List[str]] = None


_DEFAULT_CONTEXT = ToolContext()
_CONTEXT_VAR: ContextVar[ToolContext] = ContextVar("ai_factory_tool_context", default=_DEFAULT_CONTEXT)


def get_tool_context() -> ToolContext:
    """Returns the active ToolContext for the current execution context."""
    return _CONTEXT_VAR.get()


def use_tool_context(ctx: ToolContext):
    """Sets the active ToolContext and returns a reset token."""
    return _CONTEXT_VAR.set(ctx)


def reset_tool_context(token) -> None:
    """Restores the previous ToolContext using its token."""
    _CONTEXT_VAR.reset(token)


def set_workspace_root(path: Optional[str]) -> None:
    """Overrides the active workspace root (e.g. for isolated git worktrees)."""
    get_tool_context().workspace_root = os.path.abspath(path) if path else None


def get_workspace_root() -> str:
    """Returns the active target repository root, defaulting to current working directory."""
    return get_tool_context().workspace_root or os.getcwd()


def set_allowed_scope(paths: Optional[List[str]]) -> None:
    """Enforces write-time scope restrictions on patch_file and write_new_file."""
    get_tool_context().allowed_scope = list(paths) if paths else None


def get_allowed_scope() -> Optional[List[str]]:
    """Returns the active write-time allowed scope paths, if configured."""
    return get_tool_context().allowed_scope


def extract_allowed_scope_paths(spec_content: Optional[str]) -> List[str]:
    """
    Extracts allowed path prefixes/files from '## 2. Alcance (Scope)' of a spec contract,
    stopping before any 'PROHIBIDO' subsection.
    """
    if not spec_content:
        return []

    scope_match = re.search(
        r"##\s*2\.\s*Alcance.*?(?=\n##\s*\d+\.|\Z)",
        spec_content,
        re.DOTALL | re.IGNORECASE,
    )
    if not scope_match:
        return []

    scope_block = scope_match.group(0)
    allowed_block = re.split(r"PROHIBIDO", scope_block, maxsplit=1, flags=re.IGNORECASE)[0]
    raw_paths = re.findall(r"`([^`]+)`", allowed_block)

    cleaned: List[str] = []
    for path in raw_paths:
        p = path.strip()
        if p and "..." not in p and "<" not in p:
            cleaned.append(p.rstrip("*"))
    return cleaned


def is_path_in_scope(rel_path: str, allowed_paths: List[str]) -> bool:
    """Returns True if rel_path matches any allowed path or directory prefix (or if no scope is set)."""
    if not allowed_paths:
        return True
    normalized = os.path.normpath(rel_path).replace("\\", "/")
    for allowed in allowed_paths:
        clean = os.path.normpath(allowed).replace("\\", "/").rstrip("/")
        if clean and (normalized == clean or normalized.startswith(clean + "/")):
            return True
    return False


def _check_write_scope(path: str) -> Optional[str]:
    """Validates that a write target falls within the active spec scope."""
    allowed_scope = get_allowed_scope()
    if not allowed_scope:
        return None
    root = get_workspace_root()
    full_path = _resolve_path(path)
    rel_path = os.path.relpath(full_path, root).replace("\\", "/")
    if is_path_in_scope(rel_path, allowed_scope):
        return None
    allowed_str = ", ".join(allowed_scope)
    return (
        f"SCOPE VIOLATION: Refusing to modify '{rel_path}' because it is outside the spec's "
        f"allowed scope ({allowed_str})."
    )


def _resolve_path(path: str) -> str:
    """Safely resolves the path relative to the active workspace root."""
    if os.path.isabs(path):
        return path
    return os.path.abspath(os.path.join(get_workspace_root(), path))


def read_file(path: str, start_line: Optional[int] = None, end_line: Optional[int] = None) -> str:
    """
    Reads file content with optional line number range support (1-indexed).
    """
    full_path = _resolve_path(path)
    if not os.path.exists(full_path):
        return f"ERROR: File not found at '{path}'."

    try:
        with open(full_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

        total_lines = len(lines)
        if start_line is not None or end_line is not None:
            s = max(1, start_line or 1) - 1
            e = min(total_lines, end_line or total_lines)
            selected_lines = lines[s:e]
            header = f"=== File: {path} (Lines {s+1}-{e} of {total_lines}) ===\n"
            numbered_content = "".join([f"{i+s+1:4d}: {line}" for i, line in enumerate(selected_lines)])
            return header + numbered_content
        else:
            header = f"=== File: {path} ({total_lines} lines) ===\n"
            numbered_content = "".join([f"{i+1:4d}: {line}" for i, line in enumerate(lines)])
            return header + numbered_content
    except Exception as e:
        return f"ERROR: Could not read file '{path}': {str(e)}"


def patch_file(path: str, search: str, replace: str) -> str:
    """
    Applies surgical precision patching (Search & Replace) to an existing file.
    Guarantees that the 'search' block exists exactly once.
    """
    scope_error = _check_write_scope(path)
    if scope_error:
        return scope_error

    full_path = _resolve_path(path)
    if not os.path.exists(full_path):
        return f"ERROR: File not found at '{path}'."

    if not search:
        return "ERROR: 'search' block cannot be empty."

    try:
        with open(full_path, "r", encoding="utf-8") as f:
            content = f.read()

        occurrences = content.count(search)
        if occurrences == 0:
            return (
                f"ERROR: Target block not found in '{path}'. "
                "Ensure exact whitespace, indentation, and punctuation match the source file."
            )
        elif occurrences > 1:
            return (
                f"ERROR: Target block found {occurrences} times in '{path}'. "
                "Expand the search block to include more surrounding context so it is strictly unique."
            )

        new_content = content.replace(search, replace, 1)
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(new_content)

        return f"SUCCESS: Surgical patch successfully applied to '{path}'."
    except Exception as e:
        return f"ERROR: Could not patch file '{path}': {str(e)}"


def write_new_file(path: str, content: str) -> str:
    """
    Creates a new file with the specified content. Fails if the file already exists to prevent accidental overwrites.
    """
    scope_error = _check_write_scope(path)
    if scope_error:
        return scope_error

    full_path = _resolve_path(path)
    if os.path.exists(full_path):
        return f"ERROR: File already exists at '{path}'. Use 'patch_file' to modify existing files."

    try:
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(content)
        return f"SUCCESS: Created new file at '{path}'."
    except Exception as e:
        return f"ERROR: Could not create file '{path}': {str(e)}"


def run_command(command: str) -> str:
    """
    Runs a shell command in the project root directory (useful for Gradle, git, etc.).
    """
    try:
        workspace_root = get_workspace_root()
        # If invoking gradlew, ensure executable path
        gradle_bin = "./gradlew" if os.name != "nt" else "gradlew.bat"
        if command.startswith("./gradlew") or command.startswith("gradlew"):
            parts = command.split()
            parts[0] = os.path.join(workspace_root, gradle_bin)
            exec_cmd = " ".join(parts)
        else:
            exec_cmd = command

        result = subprocess.run(
            exec_cmd,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=workspace_root,
            timeout=300
        )

        output = ((result.stdout or "") + ("\n" + result.stderr if result.stderr else "")).strip()
        if len(output) > MAX_CMD_OUTPUT_CHARS:
            output = output[:500] + "\n\n... [OUTPUT TRUNCATED FOR FINOPS] ...\n\n" + output[-4000:]
        status = "SUCCESS" if result.returncode == 0 else f"FAILED (Exit Code {result.returncode})"
        return f"=== Command: {command} [{status}] ===\n{output}"
    except subprocess.TimeoutExpired:
        return f"ERROR: Command '{command}' timed out after 300 seconds."
    except Exception as e:
        return f"ERROR: Failed executing command '{command}': {str(e)}"


def list_files(directory: str = ".", pattern: Optional[str] = None) -> str:
    """
    Lists files and directories recursively or matching a pattern from the specified directory.
    """
    full_dir = _resolve_path(directory)
    if not os.path.exists(full_dir):
        return f"ERROR: Directory '{directory}' not found."

    results = []
    workspace_root = get_workspace_root()
    for root, dirs, files in os.walk(full_dir):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        rel_root = os.path.relpath(root, workspace_root)
        for f in files:
            if pattern and not fnmatch.fnmatch(f, pattern):
                continue
            rel_file = os.path.normpath(os.path.join(rel_root, f))
            results.append(rel_file)

    if not results:
        return f"No files matched in '{directory}' with pattern '{pattern or '*'}'."

    # Cap to maximum 150 files to prevent overflow
    clipped = results[:150]
    out = "\n".join(clipped)
    if len(results) > 150:
        out += f"\n... and {len(results) - 150} more files."
    return out


# System tool definitions for the LLM (Universal JSON Schema)
SYSTEM_TOOLS = [
    {
        "name": "read_file",
        "description": "Reads file contents with line numbers. Use start_line and end_line to inspect specific sections without loading entire files.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path to file from project root"},
                "start_line": {"type": "integer", "description": "Optional start line number (1-based)"},
                "end_line": {"type": "integer", "description": "Optional end line number (inclusive)"}
            },
            "required": ["path"]
        }
    },
    {
        "name": "patch_file",
        "description": "Surgically replaces an exact block of code inside an existing file. Must provide exact text including indentation and whitespace. Only changes the target block.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path to file"},
                "search": {"type": "string", "description": "Exact text block to replace. Must exist uniquely in the file."},
                "replace": {"type": "string", "description": "New replacement code block."}
            },
            "required": ["path", "search", "replace"]
        }
    },
    {
        "name": "write_new_file",
        "description": "Creates a new file with the specified content. Fails if the file already exists.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path for the new file"},
                "content": {"type": "string", "description": "Full content of the new file"}
            },
            "required": ["path", "content"]
        }
    },
    {
        "name": "run_command",
        "description": "Runs a shell command in project root. Use for gradle builds ('./gradlew compileDebugKotlin'), running tests ('./gradlew test'), or git inspection.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Command line to execute (e.g. './gradlew testDebugUnitTest')"}
            },
            "required": ["command"]
        }
    },
    {
        "name": "list_files",
        "description": "Lists files in a project directory matching an optional glob pattern (e.g. '*.kt', '*UseCase*').",
        "parameters": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Directory relative to project root. Defaults to '.'"},
                "pattern": {"type": "string", "description": "Glob filter pattern (e.g. '*Schedule*')"}
            }
        }
    }
]


def execute_system_tool(name: str, args: Dict[str, Any]) -> str:
    """Dispatches execution for system tools."""
    if name == "read_file":
        return read_file(args.get("path", ""), args.get("start_line"), args.get("end_line"))
    elif name == "patch_file":
        return patch_file(args.get("path", ""), args.get("search", ""), args.get("replace", ""))
    elif name == "write_new_file":
        return write_new_file(args.get("path", ""), args.get("content", ""))
    elif name == "run_command":
        return run_command(args.get("command", ""))
    elif name == "list_files":
        return list_files(args.get("directory", "."), args.get("pattern"))
    else:
        return f"ERROR: System tool '{name}' not found."
