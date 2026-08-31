"""Replay invocation validation that does not require a browser."""

from pathlib import Path

import pytest

from cua.replay.engine import ParamError, ReplayEngine
from cua.runlog import RunLogger
from cua.safety.redact import Redactor
from cua.schema import Capability


REPO = Path(__file__).resolve().parents[1]


def _engine_for_validation(tmp_path):
    engine = ReplayEngine.__new__(ReplayEngine)
    engine.cap = Capability.model_validate_json(
        (REPO / "artifacts" / "open_sub_account.json").read_text()
    )
    engine.log = RunLogger(tmp_path, "validation", Redactor())
    return engine


def test_number_parameter_rejects_non_numeric_value(tmp_path):
    engine = _engine_for_validation(tmp_path)
    with pytest.raises(ParamError, match="initial_deposit"):
        engine._validate_params(
            {
                "member_id": "10456",
                "product_type": "Money Market",
                "nickname": "Emergency fund",
                "initial_deposit": "not-a-number",
            }
        )


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_number_parameter_must_be_finite(tmp_path, value):
    engine = _engine_for_validation(tmp_path)
    with pytest.raises(ParamError, match="finite number"):
        engine._validate_params(
            {
                "member_id": "10456",
                "product_type": "Money Market",
                "nickname": "Emergency fund",
                "initial_deposit": value,
            }
        )
