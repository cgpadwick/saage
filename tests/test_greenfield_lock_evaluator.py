"""greenfield_ml's lock_evaluator wiring: the baseline evaluator's hash is
recorded once and handed to keep_or_revert, and the skills say so only when
locking is on."""
import subprocess
import sys
from pathlib import Path

import yaml

from saage.nodes import render
from saage.skills import parse_skill

FLOW_DIR = Path(__file__).resolve().parent.parent / "flows" / "greenfield_ml"


def _top_steps():
    return yaml.safe_load((FLOW_DIR / "flow.yaml").read_text())["workflow"]


def test_lock_is_off_by_default_and_recorded_right_after_the_baseline_commit():
    spec = yaml.safe_load((FLOW_DIR / "flow.yaml").read_text())
    assert spec["shared"]["lock_evaluator"] is False
    ids = [s["id"] for s in _top_steps()]
    assert ids.index("lock_eval") == ids.index("baseline_commit") + 1


def test_evaluator_sha_prints_the_hash_or_no_token(tmp_path):
    script = FLOW_DIR / "evaluator_sha.py"
    missing = subprocess.run([sys.executable, str(script)], cwd=tmp_path, capture_output=True, text=True)
    assert "EVALUATOR_SHA=" not in missing.stdout
    (tmp_path / "evaluate.py").write_text("x = 1\n")
    out = subprocess.run([sys.executable, str(script)], cwd=tmp_path, capture_output=True, text=True).stdout
    import hashlib
    assert out.strip() == "EVALUATOR_SHA=" + hashlib.sha256(b"x = 1\n").hexdigest()


def test_keep_or_revert_receives_the_lock_and_the_hash():
    hill = next(s for s in _top_steps() if s["id"] == "hillclimb")
    run = next(s for s in hill["body"] if s["id"] == "keep_or_revert")["run"]
    assert '--lock-evaluator "{{ lock_evaluator }}"' in run
    assert '--evaluator-sha "{{ evaluator_sha }}"' in run


def test_skills_mention_the_lock_only_when_it_is_on():
    for name in ("implement", "propose"):
        body = parse_skill(FLOW_DIR / name / "skill.md").system
        assert "LOCKED" in render(body, {"lock_evaluator": True})
        assert "LOCKED" not in render(body, {"lock_evaluator": False})
