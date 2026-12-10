"""Lists the frontend keeps its own copy of, checked against the backend's.

Each pair has a reason to be duplicated (the UI needs it without a round trip),
so instead of serving it from the API these tests fail the moment the two copies
disagree.
"""

from __future__ import annotations

import re
from pathlib import Path

from job_applier.ai import scoring
from job_applier.filters.rules import US_STATE_CHOICES

WEB_LIB = Path(__file__).resolve().parents[1] / "web/src/lib"
PROMPTS = Path(__file__).resolve().parents[1] / "src/job_applier/ai/prompts"


def _ts(name: str) -> str:
    return (WEB_LIB / name).read_text(encoding="utf-8")


def test_us_state_dropdown_matches_the_backend_validator():
    """The home-state dropdown may only offer names the API accepts (it 422s the
    rest), and should offer every one of them."""
    block = re.search(r"export const US_STATES = \[(.*?)\]", _ts("usStates.ts"), re.S)
    assert block, "US_STATES not found"
    frontend = re.findall(r"'([^']+)'", block.group(1))
    assert sorted(frontend) == sorted(name for name, _ in US_STATE_CHOICES)


def _prompt_weights(name: str) -> dict[str, int]:
    rows = re.findall(r"^\|\s*`(\w+)`\s*\|\s*(\d+)\s*\|", (PROMPTS / name).read_text(), re.M)
    return {bucket: int(points) for bucket, points in rows}


def test_rubric_weights_match_the_prompts():
    """The breakdown bars divide each bucket's points by RUBRIC_WEIGHTS, so a
    weight changed in the prompt but not in score.ts would mis-draw every bar."""
    block = re.search(r"RUBRIC_WEIGHTS[^=]*=\s*\{(.*?)\}", _ts("score.ts"), re.S)
    assert block, "RUBRIC_WEIGHTS not found"
    frontend = {k: int(v) for k, v in re.findall(r"(\w+):\s*(\d+)", block.group(1))}
    for prompt in ("score.md", "score_batch.md"):
        assert _prompt_weights(prompt) == frontend, prompt
    assert set(frontend) == set(scoring._BUCKETS)
    assert sum(frontend.values()) == 100
