# AI Factory

Decoupled, model-agnostic **Spec-Driven AI Factory** for Android, Kotlin/Kobweb Web, and multi-vertical white-label products.

## Installation (Editable)

```bash
python3 -m pip install -e .
```

## Quick Start

```bash
# 1. Initialize .agents/factory.json in any product repository
ai-factory init --repo /path/to/HomeTutorPro --stack android

# 2. Run a spec in an isolated git worktree with Blind Review + FinOps telemetry
ai-factory run --repo /path/to/HomeTutorPro --spec specs/my_feature.md

# 3. Inspect FinOps telemetry ledger
ai-factory ledger --repo /path/to/HomeTutorPro
```
