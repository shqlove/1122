from datetime import datetime

import pytest

from dialogue_tool.publish_plan import suggested_plan, validate_plan


@pytest.mark.parametrize("stamp", [
    "2026-12-07 11:59", "2026-12-21 10:01", "2026-12-7 12:00", "2026-12-07T12:00",
    "2026-11-31 12:00", "", None,
])
def test_schedule_rejects_invalid_range_or_format(stamp):
    with pytest.raises(ValueError, match="定时"):
        validate_plan(dict(publish_mode="scheduled", schedule_at=stamp), now=datetime(2026, 12, 7, 10))


@pytest.mark.parametrize("stamp", ["2026-12-07 12:00", "2026-12-21 10:00"])
def test_schedule_includes_exact_limits(stamp):
    assert validate_plan(dict(publish_mode="scheduled", schedule_at=stamp),
                         now=datetime(2026, 12, 7, 10))["schedule_at"] == stamp


def test_defaults_and_empty_legacy_plan():
    plan = validate_plan({})
    assert plan == dict(title="", caption="", hashtags=[], publish_mode="public", schedule_at="")
    assert suggested_plan("第02组_万相3.0_翻身_最终.mp4", {}, []) == dict(plan, title="翻身")
    for invalid in ({"title": "含\n控制"}, {"publish_mode": "other"}, {"hashtags": "词"}):
        with pytest.raises(ValueError):
            validate_plan(invalid)
