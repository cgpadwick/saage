"""greenfield_ml's optional hooks for several loops sharing one record.

All three shared keys are empty by default, so a normal run is unchanged (each
hook step runs `true`). When set, before_propose_cmd runs first in every
hill-climb iteration, after_experiment_cmd runs after the baseline and after
every keep_or_revert with SAAGE_PHASE telling which, and board_file makes the
propose and proposal_critic skills read that file.
"""
import os
from pathlib import Path

import pytest
import yaml

from saage.nodes import CommandNode, render
from saage.skills import parse_skill

FLOW_DIR = Path(__file__).resolve().parent.parent / "flows" / "greenfield_ml"
posix_only = pytest.mark.skipif(os.name == "nt", reason="env-prefix syntax is POSIX sh")


def _spec():
    return yaml.safe_load((FLOW_DIR / "flow.yaml").read_text())


def _steps():
    top = _spec()["workflow"]
    body = next(s for s in top if s["id"] == "hillclimb")["body"]
    return top, body


def test_hooks_are_off_by_default():
    shared = _spec()["shared"]
    assert shared["before_propose_cmd"] == shared["after_experiment_cmd"] == shared["board_file"] == ""


def test_hook_steps_sit_where_they_should():
    top, body = _steps()
    top_ids, body_ids = [s["id"] for s in top], [s["id"] for s in body]
    assert top_ids.index("baseline_commit") < top_ids.index("after_baseline") < top_ids.index("hillclimb")
    assert body_ids[0] == "before_propose"
    assert body_ids[-1] == "after_experiment"
    assert body_ids.index("after_experiment") == body_ids.index("keep_or_revert") + 1


def test_off_hooks_render_to_a_no_op():
    top, body = _steps()
    runs = [s["run"] for s in top + body if s["id"] in ("after_baseline", "before_propose", "after_experiment")]
    assert [render(r, {"before_propose_cmd": "", "after_experiment_cmd": ""}) for r in runs] == ["true"] * 3


@posix_only
def test_after_hooks_run_the_command_with_the_phase(tmp_path):
    top, body = _steps()
    shared: dict = {"after_experiment_cmd": 'sh -c \'echo "$SAAGE_PHASE" >> phases.txt\''}
    for sid, steps in (("after_baseline", top), ("after_experiment", body)):
        step = next(s for s in steps if s["id"] == sid)
        CommandNode(sid, step["run"], tmp_path, timeout=step["timeout"]).run(shared)
    assert (tmp_path / "phases.txt").read_text().split() == ["baseline", "experiment"]


@posix_only
def test_before_propose_runs_the_command(tmp_path):
    _, body = _steps()
    step = body[0]
    CommandNode("before_propose", step["run"], tmp_path).run({"before_propose_cmd": "touch turn_taken"})
    assert (tmp_path / "turn_taken").exists()


@pytest.mark.parametrize("skill", ["propose", "proposal_critic"])
def test_skills_mention_the_board_file_only_when_set(skill):
    body = parse_skill(FLOW_DIR / skill / "skill.md").system
    assert "board.md" in render(body, {"board_file": "board.md"})
    assert "OTHER researchers" not in render(body, {"board_file": ""})
