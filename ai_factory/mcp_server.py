#!/usr/bin/env python3
"""
Lightweight stdio JSON-RPC 2.0 MCP Server for ai-factory.
Exposes factory config, JIT rule selection, scope checking, and FinOps ledger tools
to any MCP client (Antigravity, Claude Code, etc.) with zero external dependencies.
"""

import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List

from ai_factory.core.system_tools import extract_allowed_scope_paths, is_path_in_scope
from ai_factory.core.telemetry import RunLedger
from ai_factory.project_config import ProjectConfig

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "factory_get_config",
        "description": "Load .agents/factory.json configuration for a target repository.",
        "inputSchema": {
            "type": "object",
            "properties": {"repo": {"type": "string", "description": "Absolute path to repository"}},
            "required": ["repo"],
        },
    },
    {
        "name": "factory_select_jit_rules",
        "description": "Select Just-in-Time rule files for a repository given a spec text or path.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Absolute path to repository"},
                "spec_text": {"type": "string", "description": "Spec markdown content"},
            },
            "required": ["repo", "spec_text"],
        },
    },
    {
        "name": "factory_check_scope",
        "description": "Validate whether candidate file paths comply with a spec's ## 2. Alcance (Scope).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec_text": {"type": "string", "description": "Spec markdown content"},
                "files": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["spec_text", "files"],
        },
    },
    {
        "name": "factory_ledger_summary",
        "description": "Return FinOps telemetry summary (runs, approval rate, tokens, cost) for a repository.",
        "inputSchema": {
            "type": "object",
            "properties": {"repo": {"type": "string", "description": "Absolute path to repository"}},
            "required": ["repo"],
        },
    },
]


def handle_tool_call(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "factory_get_config":
        cfg = ProjectConfig.load(args["repo"])
        return asdict(cfg)

    if name == "factory_select_jit_rules":
        cfg = ProjectConfig.load(args["repo"])
        lower_spec = (args.get("spec_text") or "").lower()
        selected: List[str] = []
        for token, rule_paths in cfg.jit_rules.items():
            if token.lower() in lower_spec:
                selected.extend(rule_paths)
        if not selected:
            selected.extend(cfg.default_rules)
        return {"rules": list(dict.fromkeys(selected))}

    if name == "factory_check_scope":
        allowed = extract_allowed_scope_paths(args.get("spec_text", ""))
        files = args.get("files", [])
        violations = [f for f in files if not is_path_in_scope(f, allowed)] if allowed else []
        return {"allowed_paths": allowed, "violations": violations, "in_scope": len(violations) == 0}

    if name == "factory_ledger_summary":
        return RunLedger(repo_root=args["repo"]).summarize()

    raise ValueError(f"Unknown tool: {name}")


def process_request(req: Dict[str, Any]) -> Dict[str, Any] | None:
    method = req.get("method", "")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ai-factory", "version": "0.1.0"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}
    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        try:
            payload = handle_tool_call(tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": json.dumps(payload, indent=2)}]},
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"isError": True, "content": [{"type": "text", "text": str(e)}]},
            }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def serve_stdio() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        resp = process_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    return 0
