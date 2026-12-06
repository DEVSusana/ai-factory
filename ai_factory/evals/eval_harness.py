import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

from ai_factory.core.blind_reviewer import BlindReviewer

DEFAULT_CASES_PATH = Path(__file__).resolve().parent / "default_cases.json"


def run_eval_suite(cases_path: Optional[Path] = None) -> Dict[str, Any]:
    """Executes deterministic harness evaluation cases and returns a scorecard."""
    path = Path(cases_path) if cases_path else DEFAULT_CASES_PATH
    cases: List[Dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    results = []

    for case in cases:
        mock_provider = MagicMock()
        mock_provider.chat.return_value = SimpleNamespace(content=case["mock_llm_verdict"])
        reviewer = BlindReviewer(provider=mock_provider, repo_root=str(path.parent))

        exit_code = case.get("mock_cmd_exit_code", 0)
        with patch("ai_factory.core.blind_reviewer.subprocess.run") as mock_run:
            mock_run.return_value = SimpleNamespace(
                returncode=exit_code,
                stdout="BUILD SUCCESSFUL" if exit_code == 0 else "",
                stderr="" if exit_code == 0 else "Verification failed",
            )
            review_result = reviewer.review(
                goal=case["goal"],
                spec_content=case["spec_content"],
                git_diff=case["git_diff"],
                changed_files=case["changed_files"],
            )

        llm_called = mock_provider.chat.called
        ok = (review_result.passed == case["expected_passed"]) and (llm_called == case["expected_llm_called"])
        results.append({"id": case["id"], "ok": ok, "passed": review_result.passed, "llm_called": llm_called})

    passed_count = sum(1 for r in results if r["ok"])
    total = len(results)
    return {
        "passed": passed_count,
        "total": total,
        "pass_rate": round((passed_count / total) * 100, 1) if total else 0.0,
        "results": results,
    }
