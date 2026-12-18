"""greenfield_ml: a hung train must fail its step, not block the run forever.

Found in a real run: an agent-written train.py using ElasticTransform with
DataLoader(num_workers=2) deadlocked in the forked workers and sat at 0% CPU;
with no `timeout:` the run waited indefinitely. Every train/eval command now
carries a timeout, and each eval is gated on its train step's exit code, so a
timed-out experiment leaves candidate_score at its nan sentinel (-> revert)
instead of scoring whatever checkpoint the hung train left behind.
"""
import os
from pathlib import Path

import pytest
import yaml

from saage.nodes import CommandNode

FLOW = Path(__file__).resolve().parent.parent / "flows" / "greenfield_ml" / "flow.yaml"


def _command_steps(steps):
    """Yield every command step, descending into loop bodies/actions/checks."""
    for s in steps:
        if s.get("type") == "command":
            yield s
        for key in ("body",):
            yield from _command_steps(s.get(key) or [])
        for key in ("action", "check", "poll", "status"):
            if isinstance(s.get(key), dict):
                yield from _command_steps([s[key]])


def _steps():
    return list(_command_steps(yaml.safe_load(FLOW.read_text())["workflow"]))


def test_every_train_and_eval_command_has_a_timeout():
    timed = [s for s in _steps() if "train.py" in s["run"] or "evaluate.py" in s["run"]]
    assert len(timed) == 6                      # train/evaluate, hc_train/hc_eval, final_train/final_test
    assert all(isinstance(s.get("timeout"), int) and s["timeout"] > 0 for s in timed)


@pytest.mark.parametrize("train_id, eval_id", [("train", "evaluate"), ("hc_train", "hc_eval"),
                                               ("final_train", "final_test")])
def test_each_eval_is_gated_on_its_train_exit(train_id, eval_id):
    run = {s["id"]: s for s in _steps()}[eval_id]["run"]
    assert run.startswith(f'test "{{{{ step_metrics.{train_id}.exit }}}}" = 0 && ')


@pytest.mark.skipif(os.name == "nt", reason="process-group timeout semantics are POSIX")
def test_a_timed_out_train_leaves_the_candidate_nan(tmp_path):
    steps = {s["id"]: s for s in _steps()}
    # a stale checkpoint score that the eval must NOT pick up after a hung train
    (tmp_path / "evaluate.py").write_text("print('Accuracy (val): 0.99')\n")
    (tmp_path / "eval_results.json").write_text('{"value": 0.99}')
    shared: dict = {"candidate_score": float("nan"), "python": "python3",
                    "flow_dir": str(FLOW.parent)}
    CommandNode("hc_train", "sleep 30", tmp_path, timeout=0.3).run(shared)
    assert shared["step_metrics"]["hc_train"]["exit"] == 124
    ev = steps["hc_eval"]
    CommandNode("hc_eval", ev["run"], tmp_path, captures=ev["set"]).run(shared)
    assert shared["results"]["hc_eval"]["exit"] != 0
    assert shared["candidate_score"] != shared["candidate_score"]      # still nan


def test_a_successful_train_still_reaches_the_eval(tmp_path):
    steps = {s["id"]: s for s in _steps()}
    (tmp_path / "evaluate.py").write_text("import sys\n")
    (tmp_path / "eval_results.json").write_text('{"value": 0.97}')
    shared: dict = {"candidate_score": float("nan"), "python": "python3",
                    "flow_dir": str(FLOW.parent)}
    CommandNode("hc_train", "true", tmp_path, timeout=30).run(shared)
    ev = steps["hc_eval"]
    CommandNode("hc_eval", ev["run"], tmp_path, captures=ev["set"]).run(shared)
    assert shared["candidate_score"] == 0.97
