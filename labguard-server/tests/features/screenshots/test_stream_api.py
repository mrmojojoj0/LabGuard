import pytest
from pydantic import ValidationError

from labguard_server.features.screenshots.stream_api import ScreenStreamStart


def test_screen_stream_settings_support_both_resolutions_and_quality_range():
    assert ScreenStreamStart().model_dump() == {"resolution": "720p", "quality": 40}
    assert ScreenStreamStart(resolution="1080p", quality=80).model_dump() == {
        "resolution": "1080p",
        "quality": 80,
    }


@pytest.mark.parametrize(
    "settings",
    [
        {"resolution": "1440p", "quality": 40},
        {"resolution": "720p", "quality": 19},
        {"resolution": "1080p", "quality": 81},
        {"resolution": "720p", "quality": 40.5},
    ],
)
def test_screen_stream_settings_reject_unsupported_values(settings):
    with pytest.raises(ValidationError):
        ScreenStreamStart(**settings)
