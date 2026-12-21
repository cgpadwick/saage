#!/usr/bin/env python3
"""Print the SHA-256 of the workspace's evaluate.py (deterministic — no LLM).

Run once, right after the baseline is committed, so the flow can remember which
evaluator every later experiment must be scored with (`lock_evaluator`).
Prints `EVALUATOR_SHA=<hex>`, or a diagnostic with no `EVALUATOR_SHA=` token
when evaluate.py is missing, so the flow's `set:` capture leaves the sentinel.

Runs in the workspace (the command's cwd).
"""
from __future__ import annotations

import hashlib
from pathlib import Path


def sha(path: str = "evaluate.py") -> str | None:
    p = Path(path)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


if __name__ == "__main__":
    digest = sha()
    print(f"EVALUATOR_SHA={digest}" if digest else "EVALUATOR_SHA_MISSING: evaluate.py not found")
