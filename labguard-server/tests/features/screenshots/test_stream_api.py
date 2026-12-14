import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from labguard_server.features.screenshots import stream_api
from labguard_server.features.screenshots.stream_api import (
    ScreenStreamOffer,
    ScreenStreamStart,
)


def test_screen_stream_settings_support_both_resolutions_and_quality_range():
    assert ScreenStreamStart().model_dump() == {
        "resolution": "720p",
        "quality": 40,
        "transport": "webrtc",
    }
    assert ScreenStreamStart(resolution="1080p", quality=80).model_dump() == {
        "resolution": "1080p",
        "quality": 80,
        "transport": "webrtc",
    }
    assert ScreenStreamStart(transport="mjpeg").transport == "mjpeg"


@pytest.mark.parametrize(
    "settings",
    [
        {"resolution": "1440p", "quality": 40},
        {"resolution": "720p", "quality": 19},
        {"resolution": "1080p", "quality": 81},
        {"resolution": "720p", "quality": 40.5},
        {"transport": "vp9"},
    ],
)
def test_screen_stream_settings_reject_unsupported_values(settings):
    with pytest.raises(ValidationError):
        ScreenStreamStart(**settings)


def test_screen_stream_offer_requires_bounded_offer_sdp():
    assert ScreenStreamOffer(type="offer", sdp="v=0").type == "offer"

    with pytest.raises(ValidationError):
        ScreenStreamOffer(type="answer", sdp="v=0")
    with pytest.raises(ValidationError):
        ScreenStreamOffer(type="offer", sdp="v=0", unexpected=True)
    with pytest.raises(ValidationError):
        ScreenStreamOffer(type="offer", sdp="x" * (64 * 1024 + 1))


def test_missing_webrtc_dependency_returns_actionable_service_error(monkeypatch):
    def missing_dependency(_name):
        raise ModuleNotFoundError("No module named 'aiortc'")

    monkeypatch.setattr(stream_api.importlib, "import_module", missing_dependency)
    with pytest.raises(HTTPException) as error:
        stream_api._require_webrtc_runtime()

    assert error.value.status_code == 503
    assert error.value.detail["code"] == "screen_stream_dependency_unavailable"
