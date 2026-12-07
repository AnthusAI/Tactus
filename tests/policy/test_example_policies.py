from pathlib import Path

import pytest

from tactus.policy.sandbox_setup import build_sandbox_policy_decision_point

EXAMPLE_POLICY_DIRECTORY = Path(__file__).resolve().parents[2] / "examples" / "policies"


@pytest.mark.parametrize(
    "example_policy_path",
    sorted(EXAMPLE_POLICY_DIRECTORY.glob("*.yaml")),
    ids=lambda example_policy_path: example_policy_path.name,
)
def test_documented_example_policies_are_valid(example_policy_path):
    if "cedar" in example_policy_path.name:
        pytest.importorskip("cedarpy")
    build_sandbox_policy_decision_point(
        policy_file_path=str(example_policy_path), policy_history_directory=None
    )
