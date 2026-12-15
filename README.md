<h1 align="center">AI Factory</h1>

<p align="center">
  <strong>Decoupled, model-agnostic Spec-Driven AI Factory</strong><br>
  Android · Kotlin/Kobweb Web · Multi-Vertical White-Label Products
</p>

<p align="center">
  <a href="./docs/ARCHITECTURE_AND_GUIDE.md">
    <img src="https://img.shields.io/badge/Docs-Architecture%20%26%20Guide%20(ES)-3B82F6?style=for-the-badge&labelColor=0D1117" alt="Architecture and Guide">
  </a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-161B22?style=for-the-badge&logo=python&logoColor=60A5FA" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/Protocol-MCP%20(JSON--RPC%202.0)-161B22?style=for-the-badge&logoColor=60A5FA" alt="MCP Server">
</p>

---

> **Documentación completa en español (arquitectura, módulos, flujos y checklist de pruebas):** [docs/ARCHITECTURE_AND_GUIDE.md](docs/ARCHITECTURE_AND_GUIDE.md)

---

### Installation (Editable)

```bash
python3 -m pip install -e .
```

---

### Repository Contract (`.agents/factory.json`)

Each target product repository defines its stack contract in `.agents/factory.json`:

- `name`: Project name.
- `persona`: Role used by both the Builder (`AgenticEngine`) and the `BlindReviewer`.
- `build_cmd` / `test_cmd`: Deterministic verification commands.
- `jit_rules`: Keyword-to-rule-file map loaded Just-in-Time from the spec.
- `default_rules`: Fallback rules (e.g. `BUSINESS_RULES.md`).
- `review_rules`: Stack-specific review rules enforced by `BlindReviewer`.
- `worktree_base_branch`: Base branch for isolated feature worktrees (default `develop`).

---

### CLI Commands

```bash
# 1. Initialize .agents/factory.json in any product repository
ai-factory init --repo /path/to/HomeTutorPro --stack android

# 2. (Optional) Interactive Spec Interview -> saves approved spec in specs/
ai-factory interview --repo /path/to/HomeTutorPro --goal "Add badge to warning card"

# 3. Zero-cost preflight ($0.00): inspect JIT rules, scope, commands & base tokens
ai-factory dry-run --repo /path/to/HomeTutorPro --spec specs/my_feature.md --max-cost-usd 0.10

# 4. Run a spec in an isolated git worktree with Blind Review + FinOps budget cap
ai-factory run --repo /path/to/HomeTutorPro --spec specs/my_feature.md --max-cost-usd 0.10

# 5. Run multiple disjoint specs in parallel worktrees
ai-factory swarm --repo /path/to/HomeTutorPro --specs specs/a.md specs/b.md --workers 2

# 6. Decompose a high-level blueprint into disjoint specs
ai-factory blueprint --repo /path/to/HomeTutorPro --blueprint blueprint.md

# 7. CI Pull Request review (used by GitHub Actions with GITHUB_TOKEN)
ai-factory pr-review --repo . --provider gemini

# 8. Inspect FinOps telemetry ledger (.agents/.telemetry/runs.jsonl)
ai-factory ledger --repo /path/to/HomeTutorPro

# 9. Run deterministic BlindReviewer evals (or --live)
ai-factory eval

# 10. Preflight environment, git, build tool, API key, and model IDs
ai-factory doctor --repo /path/to/HomeTutorPro --provider gemini

# 11. Clean up orphaned sibling *-wt-* git worktrees
ai-factory clean --repo /path/to/HomeTutorPro --delete-branches

# 12. Start stdio JSON-RPC 2.0 MCP server for Antigravity / IDE clients
ai-factory mcp
```

---

<p align="center">
  <sub>Spec-Driven AI Factory — JIT context · Blind Review · Worktree Orchestration · FinOps Telemetry</sub>
</p>
