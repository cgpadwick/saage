#!/usr/bin/env python3
"""Keep or revert a hill-climb experiment (deterministic — no LLM).

Compares the candidate score to the current best, honoring the metric direction.
  improved  -> git-commit the change, advance best, reset the failure counter.
  not improved -> git checkout/clean back to the last kept commit (preserving the
                  research log, which `git clean` would otherwise wipe), and
                  increment the failure counter.

Prints `RESULT=... BEST_SCORE=... FAILURES=...` so the flow can capture the new
best score and failure count back into the shared store. Runs in the workspace
(the command's cwd), so git operates on the workspace repo.

The per-experiment ledger (experiments.jsonl) anchors each row to the ACTUAL
change: `files_changed` (the implement step's footprint, captured before the
commit/revert) and, for kept experiments, `commit_sha` (`git rev-parse HEAD`).
That makes the record reflect what was *done*, not just the *proposal* — so a
no-op or divergent implement (empty files_changed, or a sha == parent) is
visible instead of being silently logged as a real experiment.

Invoked by the flow's keep_or_revert command:
    python3 "{flow_dir}/keep_or_revert.py" --candidate {candidate_score} \
        --best {best_score} --failures {consecutive_failures} \
        --lower-is-better {lower_is_better}
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess

# harness bookkeeping / generated outputs — not part of an experiment's code
# footprint (eval_results.json is the eval's output, not a change the agent made)
_LEDGER_FILES = {"research_log.md", "experiments.jsonl", "eval_results.json"}


def git(*args: str) -> None:
    # -c identity keeps commits working even without global git config
    subprocess.run(["git", "-c", "user.email=saage@local", "-c", "user.name=saage", *args],
                   check=False)


def git_out(*args: str) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    return r.stdout.strip()


def _changed_files() -> list[str]:
    """The experiment's code footprint = working-tree changes vs the last kept
    commit, minus harness bookkeeping. Captured BEFORE commit/revert so a
    reverted experiment still records what it tried. Uses `diff --name-only`
    (tracked edits) + `ls-files --others` (new files) for clean paths."""
    tracked = git_out("diff", "--name-only", "HEAD").splitlines()
    untracked = git_out("ls-files", "--others", "--exclude-standard").splitlines()
    files = set()
    for path in tracked + untracked:
        path = path.strip()
        if not path or path in _LEDGER_FILES or path.startswith("proposals/"):
            continue
        files.add(path)
    return sorted(files)


def main() -> None:
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--candidate", type=float, required=True)
    ap.add_argument("--best", type=float, required=True)
    ap.add_argument("--failures", type=int, default=0)
    ap.add_argument("--lower-is-better", default="false")
    # lock_evaluator: the SHA-256 of evaluate.py recorded after the baseline. When
    # locking is on and evaluate.py no longer matches, the candidate's score came
    # from a different evaluator, so it is refused (reverted) whatever it says.
    ap.add_argument("--lock-evaluator", default="false")
    ap.add_argument("--evaluator-sha", default="")
    args = ap.parse_args()

    cand, best, fails = args.candidate, args.best, args.failures
    lower_is_better = str(args.lower_is_better).lower() == "true"
    # strict inequality: a tie (cand == best) counts as NOT improved, so an
    # experiment that merely reproduces the current best is reverted and the
    # plateau counter advances rather than churning an equal-score commit.
    improved = (cand < best) if lower_is_better else (cand > best)
    evaluator_changed = (str(args.lock_evaluator).lower() == "true"
                         and bool(args.evaluator_sha)
                         and _evaluator_sha() != args.evaluator_sha)
    if evaluator_changed:
        improved = False

    # capture the implement footprint, the proposal, and its one-paragraph
    # summary BEFORE we commit or revert — a revert's `git clean` wipes the
    # untracked proposals/ dir
    files_changed = _changed_files()
    proposal = _read_proposal()
    summary = _read_summary()

    if improved:
        git("add", "-A")
        git("commit", "-m", f"keep score {cand}")
        commit_sha = git_out("rev-parse", "HEAD") or None
        best, fails, status = cand, 0, "keep"
    else:
        # preserve the research log across the revert (git clean would wipe it)
        saved = open("research_log.md").read() if os.path.exists("research_log.md") else ""
        git("checkout", "--", ".")
        git("clean", "-fd")
        if saved:
            open("research_log.md", "w").write(saved)
        commit_sha = None                       # reverted: nothing committed
        fails, status = fails + 1, "revert"

    # Two records, two audiences:
    #  - research_log.md: the proposer's working memory — a ONE-paragraph summary
    #    + what changed + outcome. Kept terse so re-reading it every iteration
    #    does not blow the proposer's context.
    #  - experiments.jsonl: the human record / report.html — full proposal text,
    #    summary, files, commit. Not read by the proposer, so size is fine.
    _record_experiment(cand, best, improved, commit_sha, files_changed,
                       proposal, summary, evaluator_changed)

    print(f"RESULT={status} BEST_SCORE={best} FAILURES={fails}"
          + (" EVALUATOR_CHANGED=1" if evaluator_changed else ""))


def _evaluator_sha() -> str | None:
    """SHA-256 of evaluate.py as it stands now (None if it was deleted)."""
    import hashlib
    return (hashlib.sha256(open("evaluate.py", "rb").read()).hexdigest()
            if os.path.exists("evaluate.py") else None)


def _read_proposal() -> str:
    p = "proposals/latest.md"
    return open(p).read().strip() if os.path.exists(p) else ""


def _read_summary() -> str:
    """The summarize agent's one-paragraph digest of the proposal."""
    p = "proposals/summary.md"
    return open(p).read().strip() if os.path.exists(p) else ""


def _append_research_log(step: int, candidate: float, best: float, kept: bool,
                         commit_sha: str | None, files_changed: list[str],
                         summary: str, evaluator_changed: bool = False) -> None:
    """Append the terse entry the next propose/critic agent reads: a one-paragraph
    change summary + the files actually changed + the outcome. The summary (not
    the full proposal) keeps this log small enough to re-read every iteration."""
    result = "KEPT ✅" if kept else "reverted ❌"
    files = ", ".join(files_changed) or "none"
    sha = (commit_sha or "")[:8]
    body = summary or "(no summary written)"
    with open("research_log.md", "a") as f:
        f.write(
            f"\n## Experiment {step} — {result} "
            f"(candidate={_fmt(candidate)}, best={_fmt(best)})\n"
            f"- changed: {files}\n"
            + (f"- commit: {sha}\n" if sha else "")
            + ("- REFUSED: evaluate.py was changed, and the evaluator is locked "
               "after the baseline; the score is not comparable\n"
               if evaluator_changed else "")
            + f"\n{body}\n"
        )


def _fmt(x: float) -> str:
    """Render a score for the research log; a nan (crashed train/eval) reads n/a."""
    return "n/a" if (isinstance(x, float) and math.isnan(x)) else f"{x:.4f}"


def _record_experiment(candidate: float, best: float, kept: bool,
                       commit_sha: str | None, files_changed: list[str],
                       proposal: str, summary: str,
                       evaluator_changed: bool = False) -> None:
    rows = []
    if os.path.exists("experiments.jsonl"):
        with open("experiments.jsonl") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    step = len(rows) + 1
    # parent_step = the most recent KEPT step (the experiment this one branched
    # off), so the report can render the experiment tree. 0 = the baseline.
    parent_step = next((r["step"] for r in reversed(rows) if r.get("kept")), 0)
    _append_research_log(step, candidate, best, kept, commit_sha,
                         files_changed, summary, evaluator_changed)
    with open("experiments.jsonl", "a") as f:
        f.write(json.dumps({
            "step": step,
            "parent_step": parent_step,
            # nan (crashed train/eval) -> null, so experiments.jsonl stays valid
            # strict JSON for the report agent + any downstream reader
            "candidate": None if math.isnan(candidate) else candidate,
            "best": None if math.isnan(best) else best,
            "kept": kept,
            "commit_sha": commit_sha,
            "files_changed": files_changed,
            "evaluator_changed": evaluator_changed,
            "summary": summary,
            "proposal": proposal,
        }) + "\n")


if __name__ == "__main__":
    main()
