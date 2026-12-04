"""The manifest's links point at this repo, not upstream or HA core (fork issue #63)."""
# AC1 "issue_tracker and documentation point at this repo" -> unit (parse manifest, compare fields)
# AC2 "manifest is still valid JSON" -> unit (json.load)
# AC3 "gate passes" -> the gate itself
import json
import os

MANIFEST = os.path.join(
    os.path.dirname(__file__), "..", "custom_components", "airtouch2plus", "manifest.json"
)
REPO_URL = "https://github.com/aramshaw/homeassistant-airtouch2plus"


def _manifest():
    with open(MANIFEST, encoding="utf-8") as f:
        return json.load(f)


def test_issue_tracker_points_at_this_repo():
    assert _manifest()["issue_tracker"] == REPO_URL + "/issues"


def test_documentation_points_at_this_repo():
    assert _manifest()["documentation"] == REPO_URL
