import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

from ai_factory.core.blind_reviewer import BlindReviewer
from ai_factory.core.telemetry import estimate_cost_usd
from ai_factory.providers.router import ModelRouter

DEFAULT_CASES_PATH = Path(__file__).resolve().parent / "default_cases.json"


def run_eval_suite(
    cases_path: Optional[Path] = None,
    live: bool = False,
    provider_name: str = "gemini",
) -> Dict[str, Any]:
    """
    Executes harness evaluation cases.
    - live=False (default): deterministic $0 check with mocked LLM & build commands.
    - live=True: calls real ModelRouter reviewer model and tracks tokens, cost, and latency.
    """
    path = Path(cases_path) if cases_path else DEFAULT_CASES_PATH
    cases: List[Dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    results = []
    total_in = 0
    total_out = 0
    model_used = "mock"
    start_time = time.monotonic()

    live_provider = ModelRouter.build_provider(provider_name, role="reviewer") if live else None
    if live_provider is not None:
        model_used = getattr(live_provider, "model", provider_name)

    for case in cases:
        if live and live_provider is not None:
            provider = live_provider
            # Wrap chat to count tokens without altering behavior
            orig_chat = provider.chat
            token_box = {"in": 0, "out": 0, "called": False}

            def tracked_chat(*args, **kwargs):
                token_box["called"] = True
                resp = orig_chat(*args, **kwargs)
                token_box["in"] += int(getattr(resp, "input_tokens", 0) or 0)
                token_box["out"] += int(getattr(resp, "output_tokens", 0) or 0)
                return resp

            provider_proxy = SimpleNamespace(chat=tracked_chat)
            reviewer = BlindReviewer(provider=provider_proxy, repo_root=str(path.parent))
        else:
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

        if live and live_provider is not None:
            llm_called = token_box["called"]
            total_in += token_box["in"]
            total_out += token_box["out"]
        else:
            llm_called = mock_provider.chat.called

        ok = (review_result.passed == case["expected_passed"]) and (llm_called == case["expected_llm_called"])
        results.append({"id": case["id"], "ok": ok, "passed": review_result.passed, "llm_called": llm_called})

    passed_count = sum(1 for r in results if r["ok"])
    total = len(results)
    return {
        "mode": "live" if live else "deterministic",
        "model": model_used,
        "passed": passed_count,
        "total": total,
        "pass_rate": round((passed_count / total) * 100, 1) if total else 0.0,
        "input_tokens": total_in,
        "output_tokens": total_out,
        "estimated_cost_usd": estimate_cost_usd(model_used, total_in, total_out) if live else 0.0,
        "duration_sec": round(time.monotonic() - start_time, 2),
        "results": results,
    }
