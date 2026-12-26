from types import SimpleNamespace
from uuid import uuid4

from labguard_server.features.cameras import monitoring


class _Camera:
    def __init__(self):
        self.id = uuid4()
        self.room_id = uuid4()
        self.enabled = True
        self.stream_uri_encrypted = "encrypted-camera-uri"
        self.state = "WAITING"
        self.error_code = None
        self.last_frame_at = None


class _Session:
    def __init__(self, factory):
        self.factory = factory

    def __enter__(self):
        self.factory.active_sessions += 1
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback):
        self.factory.active_sessions -= 1

    def get(self, _model, camera_id):
        return self.factory.camera if camera_id == self.factory.camera.id else None

    def scalar(self, _statement):
        return None

    def add(self, _row):
        pass

    def execute(self, _statement):
        pass

    def commit(self):
        pass


class _SessionFactory:
    def __init__(self, camera):
        self.camera = camera
        self.active_sessions = 0

    def __call__(self):
        return _Session(self)


def _application(factory):
    return SimpleNamespace(
        state=SimpleNamespace(
            session_factory=factory,
            camera_frames={},
            settings=SimpleNamespace(camera_event_retention_days=30),
            admin_events=SimpleNamespace(publish=lambda _event: None),
        ),
    )


def test_camera_sample_releases_database_session_before_detecting(monkeypatch):
    camera = _Camera()
    factory = _SessionFactory(camera)
    application = _application(factory)
    preview = b"jpeg-preview"
    active_sessions_during_detection = []

    def detect_frame(_application, encrypted_uri):
        active_sessions_during_detection.append(factory.active_sessions)
        assert encrypted_uri == camera.stream_uri_encrypted
        return [], preview

    monkeypatch.setattr(monitoring, "_detect_frame", detect_frame)

    monitoring._sample_camera(application, camera.id)

    assert active_sessions_during_detection == [0]
    assert factory.active_sessions == 0
    assert camera.state == "ONLINE"
    assert application.state.camera_frames[camera.id][1] == preview


def test_camera_sample_failure_marks_error_without_leaking_session(monkeypatch):
    camera = _Camera()
    factory = _SessionFactory(camera)
    application = _application(factory)
    application.state.camera_frames[camera.id] = (None, b"stale")

    def fail_detection(_application, _encrypted_uri):
        assert factory.active_sessions == 0
        raise RuntimeError("camera_stream_unavailable")

    monkeypatch.setattr(monitoring, "_detect_frame", fail_detection)

    monitoring._sample_camera(application, camera.id)

    assert factory.active_sessions == 0
    assert camera.state == "ERROR"
    assert camera.error_code == "camera_stream_unavailable"
    assert camera.id not in application.state.camera_frames
