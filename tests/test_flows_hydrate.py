"""Every flow under flows/ must hydrate (offline schema + skill-wiring check).

`build_flow` parses flow.yaml, loads the skill.md files, validates step types,
and wires the loop graph — without running any command or importing helper
scripts. So this is a cheap, network-free guard that catches a broken flow.yaml,
a renamed/missing skill, or a bad loop wiring in CI, for heavy application flows
(greenfield_ml, kaggle_solver) that have no end-to-end test.
"""
from pathlib import Path

import pytest

from saage.hydrate import build_flow

ROOT = Path(__file__).resolve().parent.parent
# both the core demos (flows/) and the application flows (contrib/) must hydrate
_FLOW_YAMLS = sorted(
    p
    for base in ("flows", "contrib")
    if (ROOT / base).is_dir()
    for p in (ROOT / base).iterdir()
    if (p / "flow.yaml").is_file()
)


@pytest.mark.parametrize("flow_dir", _FLOW_YAMLS, ids=lambda p: p.name)
def test_flow_hydrates(flow_dir, tmp_path):
    # provider=object() skips real provider construction; tmp workspace avoids
    # touching the flow dir.
    build_flow(flow_dir / "flow.yaml", provider=object(), workspace=str(tmp_path))


def test_greenfield_propose_names_the_selection_metric_as_validation():
    # best_score is VALIDATION accuracy (the hill-climb selection metric); the
    # held-out TEST split is read once at the end. Calling it "test accuracy" in
    # the proposer's prompt invites test-set reasoning the flow is built to avoid.
    skill = (ROOT / "flows" / "greenfield_ml" / "propose" / "skill.md").read_text()
    assert "test accuracy" not in skill.lower()
    assert "VALIDATION accuracy: {{ best_score }}" in skill
