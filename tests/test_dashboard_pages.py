"""Render every dashboard page with Streamlit's AppTest harness (UIM regression)."""

import json
from datetime import datetime

import cv2
import numpy as np
import pytest
from streamlit.testing.v1 import AppTest

from src.config import Config
from src.dashboard.pages import (
    LIVE_COLUMNS_DEFAULT,
    LIVE_COLUMNS_STORAGE_KEY,
    live_columns_script,
    parse_stored_columns,
)
from src.event_store import EventStore


@pytest.fixture
def dashboard_env(tmp_path, monkeypatch):
    """Point the dashboard at a seeded store and a temp capture directory."""
    images = tmp_path / "images"
    images.mkdir()
    frame = np.zeros((32, 48, 3), dtype=np.uint8)
    cv2.imwrite(str(images / "capture_1_Detected.jpg"), frame)
    thumbs = images / ".thumbs"
    thumbs.mkdir()
    cv2.imwrite(str(thumbs / "capture_1_Detected.jpg"), frame)
    capture = str(images / "capture_1_Detected.jpg")

    store_path = tmp_path / "events.db"
    store = EventStore(str(store_path)).initialize()
    try:
        store.append(
            {
                "timestamp": datetime.now().isoformat(),
                "type": "analysis",
                "data": {
                    "status": "completed",
                    "provider": "deepseek",
                    "model": "deepseek-flash",
                    "latency_ms": 800.0,
                    "input_tokens": 300,
                    "output_tokens": 20,
                    "description": "A person at the door.",
                },
            }
        )
        store.append(
            {
                "timestamp": datetime.now().isoformat(),
                "type": "detection",
                "data": {
                    "status": "person_confirmed",
                    "description": "A person at the door.",
                },
            }
        )
        store.append(
            {
                "timestamp": datetime.now().isoformat(),
                "type": "notification",
                "data": {
                    "success": True,
                    "message": "Person detected.",
                    "target": "local_speaker",
                    "path": capture,
                },
            }
        )
    finally:
        store.close()

    monkeypatch.setattr(Config, "EVENT_STORE_PATH", str(store_path))
    monkeypatch.setattr(Config, "IMAGES_DIR", str(images))
    monkeypatch.setattr(
        Config, "RUNTIME_SETTINGS_PATH", str(tmp_path / "runtime_settings.json")
    )
    monkeypatch.setattr(Config, "DASHBOARD_ACCESS_TOKEN", None)
    monkeypatch.setattr(Config, "EVENTS_RETENTION_DAYS", 30)
    monkeypatch.setattr(Config, "EVENTS_MAX_ROWS", 10_000)
    return tmp_path


def _run_page(name: str, directory) -> AppTest:
    """Execute one page function in a fresh Streamlit script run."""
    script = directory / "page_entry.py"
    script.write_text(
        f"from src.dashboard import pages\npages.{name}()\n", encoding="utf-8"
    )
    app = AppTest.from_file(str(script), default_timeout=30)
    app.run()
    return app


@pytest.mark.parametrize(
    "page", ["overview", "live_events", "detections", "health", "logs", "settings"]
)
def test_dashboard_page_renders_without_exception(page, dashboard_env):
    at = _run_page(page, dashboard_env)

    assert not at.exception
    assert [title.value for title in at.title]


def test_live_page_renders_a_preview_per_camera(dashboard_env, monkeypatch):
    monkeypatch.setattr(
        Config,
        "CAMERAS",
        json.dumps(
            [
                {"name": "cam-front", "url": "rtsp://cameras/front"},
                {"name": "cam-back", "url": "rtsp://cameras/back"},
            ]
        ),
    )

    class StubReader:
        def stats(self):
            return {
                "frames_read": 12,
                "reconnects": 0,
                "sequence": 3,
                "connected": True,
                "last_error": None,
            }

    class StubHub:
        port = 8765

        def __init__(self):
            self.stopped = False
            self.restarted = False

        def ensure(self, cameras):
            return {camera.name: StubReader() for camera in cameras}

        def restart(self, cameras):
            self.restarted = True
            return self.ensure(cameras)

        def stream_url(self, origin, name):
            return f"{origin}/stream/{name}?key=stub-key"

        def stop(self):
            self.stopped = True

    from src.dashboard import live as live_preview

    hub = StubHub()
    monkeypatch.setattr(live_preview, "get_hub", lambda: hub)

    at = _run_page("live", dashboard_env)

    assert not at.exception
    assert hub.restarted is False
    assert at.title[0].value == "Live"
    markdown = " ".join(block.value for block in at.markdown)
    assert "cam-front" in markdown
    assert "cam-back" in markdown
    assert "/stream/cam-front" in markdown
    assert "/stream/cam-back" in markdown
    assert "atlas-live-head" in markdown
    assert 'aria-label="Healthy"' in markdown
    assert '<span class="rtsp-badge' not in markdown
    # The column choice stays, but bare: the "N in a row" options sit
    # beside the title with no caption, and there is no on/off toggle —
    # leaving the page releases the streams via the hub's idle reaper.
    assert "Live per row:" not in markdown
    assert not at.toggle
    # The grid marker carries the column choice for the theme; the feeds
    # themselves are keyed containers so each caption can poll.
    assert "atlas-live-grid" in markdown
    assert 'data-columns="3"' in markdown

    layout = next(widget for widget in at.radio if widget.label == "Live per row")
    assert layout.options == ["1 in a row", "2 in a row", "3 in a row"]
    assert layout.value == 3
    layout.set_value(2).run()
    assert not at.exception
    assert at.session_state["live_columns_per_row"] == 2


def _live_stub_hub(monkeypatch):
    from src.dashboard import live as live_preview

    class StubReader:
        def stats(self):
            return {
                "frames_read": 12,
                "reconnects": 0,
                "sequence": 3,
                "connected": True,
                "last_error": None,
            }

    class StubHub:
        port = 8765

        def __init__(self):
            self.stopped = False
            self.restarted = False

        def ensure(self, cameras):
            return {camera.name: StubReader() for camera in cameras}

        def restart(self, cameras):
            self.restarted = True
            return self.ensure(cameras)

        def stream_url(self, origin, name):
            return f"{origin}/stream/{name}?key=stub-key"

        def stop(self):
            self.stopped = True

    hub = StubHub()
    monkeypatch.setattr(live_preview, "get_hub", lambda: hub)
    return hub


def _two_cameras(monkeypatch):
    monkeypatch.setattr(
        Config,
        "CAMERAS",
        json.dumps(
            [
                {"name": "cam-front", "url": "rtsp://cameras/front"},
                {"name": "cam-back", "url": "rtsp://cameras/back"},
            ]
        ),
    )
    monkeypatch.setattr(Config, "RTSP_URL", None)


def _seed_alert_store(dashboard_env, *, front_age_seconds, back_age_seconds=None):
    """Append gate-accepted detections to the seeded store at given ages."""
    from datetime import timedelta

    from src.event_store import EventStore

    store = EventStore(str(dashboard_env / "events.db")).initialize()
    try:
        for camera, age in (("cam-front", front_age_seconds),
                            ("cam-back", back_age_seconds)):
            if age is None:
                continue
            store.append({
                "timestamp": datetime.now() - timedelta(seconds=age),
                "type": "detection",
                "camera": camera,
                "data": {"status": "person_confirmed",
                         "description": "A person at the door."},
            })
    finally:
        store.close()


def test_person_alert_active_holds_for_fifteen_seconds():
    from datetime import timedelta

    from src.dashboard.pages import person_alert_active

    now = datetime.now()
    fresh = {"timestamp": now - timedelta(seconds=10)}
    boundary = {"timestamp": now - timedelta(seconds=15)}
    expired = {"timestamp": now - timedelta(seconds=16)}
    future = {"timestamp": now + timedelta(seconds=5)}

    assert person_alert_active(fresh, now=now) is True
    assert person_alert_active(boundary, now=now) is False
    assert person_alert_active(expired, now=now) is False
    assert person_alert_active(future, now=now) is False
    assert person_alert_active(None, now=now) is False
    assert person_alert_active({"timestamp": "not-a-datetime"}, now=now) is False


def test_latest_person_alert_is_per_camera_and_gate_accepted(dashboard_env):
    from src.event_schema import PERSON_ALERT_STATUSES
    from src.event_store import EventStore

    _seed_alert_store(dashboard_env, front_age_seconds=5, back_age_seconds=60)
    store = EventStore(str(dashboard_env / "events.db")).initialize()
    try:
        front = store.latest_person_alert(
            camera="cam-front", statuses=PERSON_ALERT_STATUSES)
        back = store.latest_person_alert(
            camera="cam-back", statuses=PERSON_ALERT_STATUSES)
        missing = store.latest_person_alert(
            camera="cam-none", statuses=PERSON_ALERT_STATUSES)
    finally:
        store.close()

    assert front is not None and front["camera"] == "cam-front"
    assert back is not None and back["camera"] == "cam-back"
    assert missing is None


def test_live_page_shows_alert_dot_only_for_fresh_camera(
        dashboard_env, monkeypatch):
    _two_cameras(monkeypatch)
    _seed_alert_store(dashboard_env, front_age_seconds=3, back_age_seconds=120)
    _live_stub_hub(monkeypatch)

    at = _run_page("live", dashboard_env)

    assert not at.exception
    markdown = "\n".join(block.value for block in at.markdown)
    assert markdown.count('<span class="atlas-alert-dot"') == 1
    assert "Person detected" in markdown
    # Both feeds still render; the fresh camera's slot carries the dot.
    assert "/stream/cam-front" in markdown
    assert "/stream/cam-back" in markdown
    assert 'data-alert-camera="cam-front"' in markdown
    assert 'data-alert-camera="cam-back"' in markdown


def _seed_animal_alert(dashboard_env, camera="cam-front", age_seconds=3,
                       subject="dog"):
    from datetime import timedelta

    from src.event_store import EventStore

    store = EventStore(str(dashboard_env / "events.db")).initialize()
    try:
        store.append({
            "timestamp": datetime.now() - timedelta(seconds=age_seconds),
            "type": "detection",
            "camera": camera,
            "data": {"status": "animal_subject", "subject": subject,
                     "method": "yolo"},
        })
    finally:
        store.close()


def test_live_page_shows_animal_dot_text(dashboard_env, monkeypatch):
    _two_cameras(monkeypatch)
    _seed_animal_alert(dashboard_env)
    _live_stub_hub(monkeypatch)

    at = _run_page("live", dashboard_env)

    assert not at.exception
    markdown = "\n".join(block.value for block in at.markdown)
    assert '<span class="atlas-alert-dot"' in markdown
    assert "Animal detected" in markdown
    assert 'aria-label="Animal detected"' in markdown
    assert "Dog detected" not in markdown


def test_live_page_collapses_every_species_to_animal(dashboard_env, monkeypatch):
    from src.dashboard.pages import _alert_text

    for species in ("cat", "dog", "horse", "elephant", "bird", "bear",
                    "zebra", "giraffe", "cow", "sheep"):
        assert _alert_text({"subject_label": species}) == "Animal detected"
    assert _alert_text({"subject_label": "person"}) == "Person detected"
    assert _alert_text(None) == "Person detected"


def test_live_page_animal_species_collapse_end_to_end(dashboard_env, monkeypatch):
    _two_cameras(monkeypatch)
    _seed_animal_alert(dashboard_env, subject="elephant")
    _live_stub_hub(monkeypatch)

    at = _run_page("live", dashboard_env)

    assert not at.exception
    markdown = "\n".join(block.value for block in at.markdown)
    assert 'aria-label="Animal detected"' in markdown
    assert "Elephant detected" not in markdown


def test_live_page_no_person_event_never_dots(dashboard_env, monkeypatch):
    from datetime import timedelta

    from src.event_store import EventStore

    _two_cameras(monkeypatch)
    store = EventStore(str(dashboard_env / "events.db")).initialize()
    try:
        store.append({
            "timestamp": datetime.now() - timedelta(seconds=3),
            "type": "detection",
            "camera": "cam-front",
            "data": {"status": "no_person", "reason": "no_person"},
        })
    finally:
        store.close()
    _live_stub_hub(monkeypatch)

    at = _run_page("live", dashboard_env)

    assert not at.exception
    markdown = "\n".join(block.value for block in at.markdown)
    assert '<span class="atlas-alert-dot"' not in markdown


def test_live_page_animal_dot_expires_after_hold(dashboard_env, monkeypatch):
    _two_cameras(monkeypatch)
    _seed_animal_alert(dashboard_env, age_seconds=120)
    _live_stub_hub(monkeypatch)

    at = _run_page("live", dashboard_env)

    assert not at.exception
    markdown = "\n".join(block.value for block in at.markdown)
    assert '<span class="atlas-alert-dot"' not in markdown


def test_latest_subject_alert_labels_and_person_precedence(dashboard_env):
    from src.event_schema import ANIMAL_ALERT_STATUSES, PERSON_ALERT_STATUSES
    from src.event_store import EventStore

    _seed_animal_alert(dashboard_env, age_seconds=2)
    _seed_alert_store(dashboard_env, front_age_seconds=4)
    store = EventStore(str(dashboard_env / "events.db")).initialize()
    try:
        subject = store.latest_subject_alert(
            camera="cam-front",
            person_statuses=PERSON_ALERT_STATUSES,
            animal_statuses=ANIMAL_ALERT_STATUSES,
        )
        animal_only = store.latest_subject_alert(
            camera="cam-front",
            person_statuses=frozenset(),
            animal_statuses=ANIMAL_ALERT_STATUSES,
        )
    finally:
        store.close()

    # The later animal (2s) beats the older person (4s) in the raw query;
    # the dashboard helper still prefers a fresh person (tested via page).
    assert subject is not None
    assert animal_only is not None
    # Legacy events stored species in subject; the query collapses them.
    assert animal_only["subject_label"] == "animal"


def test_live_alert_rerun_does_not_change_stream_urls(dashboard_env, monkeypatch):
    """Fragment polls must never re-render the MJPEG image/src."""
    _two_cameras(monkeypatch)
    _seed_alert_store(dashboard_env, front_age_seconds=3)
    _live_stub_hub(monkeypatch)

    at = _run_page("live", dashboard_env)
    assert not at.exception
    before = [block.value for block in at.markdown
              if "/stream/" in block.value]
    assert before

    at.run()
    assert not at.exception
    after = [block.value for block in at.markdown if "/stream/" in block.value]
    assert after == before
    # The dot lives in its own fragment blocks, never inside an image block.
    assert not any('<span class="atlas-alert-dot"' in block.value
                   and "/stream/" in block.value for block in at.markdown)
    assert any('<span class="atlas-alert-dot"' in block.value
               for block in at.markdown)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, 3),
        ("", 3),
        ("1", 1),
        ("2", 2),
        ("3", 3),
        (" 2 ", 2),
        (2, 2),
        ("0", 3),
        ("4", 3),
        ("banana", 3),
        ("2.5", 3),
    ],
)
def test_parse_stored_columns_falls_back_to_default(raw, expected):
    assert LIVE_COLUMNS_DEFAULT == 3
    assert parse_stored_columns(raw) == expected


def test_live_columns_script_bridges_localstorage():
    script = live_columns_script(3)
    assert LIVE_COLUMNS_STORAGE_KEY in script
    assert "window.parent.localStorage.getItem" in script
    assert "window.parent.localStorage.setItem" in script
    assert "const FALLBACK = 3;" in script
    assert "const CURRENT = 3;" in script
    assert "__rtspLiveColumnsBound" in script


def test_live_refresh_restarts_streams(dashboard_env, monkeypatch):
    """The Refresh button restarts the preview streams (not just the text)."""
    from src.dashboard import live as live_preview

    monkeypatch.setattr(
        Config,
        "CAMERAS",
        json.dumps(
            [
                {"name": "cam-front", "url": "rtsp://cameras/front"},
                {"name": "cam-back", "url": "rtsp://cameras/back"},
            ]
        ),
    )
    monkeypatch.setattr(Config, "RTSP_URL", None)

    class StubReader:
        name = "stub"

        def stats(self):
            return {
                "sequence": 1,
                "connected": True,
                "last_error": None,
            }

    class StubHub:
        port = 8765

        def __init__(self):
            self.restarted = False

        def ensure(self, cameras):
            return {camera.name: StubReader() for camera in cameras}

        def restart(self, cameras):
            self.restarted = True
            return self.ensure(cameras)

        def stream_url(self, origin, name):
            return f"{origin}/stream/{name}?key=stub-key"

        def stop(self):
            pass

    hub = StubHub()
    monkeypatch.setattr(live_preview, "get_hub", lambda: hub)

    at = _run_page("live", dashboard_env)
    assert not at.exception
    refresh = next(widget for widget in at.button if widget.label == "Refresh")
    refresh.click().run()
    assert not at.exception
    assert hub.restarted is True


def test_settings_offers_live_notification_controls(dashboard_env):
    at = _run_page("settings", dashboard_env)

    assert not at.exception
    toggles = [
        widget
        for widget in at.toggle
        if widget.label == "Enable person-detection announcements"
    ]
    assert toggles and toggles[0].value is True

    motion = [
        widget
        for widget in at.toggle
        if widget.label == "Announce direction of movement"
    ]
    assert motion and motion[0].value is True

    sliders = [
        widget
        for widget in at.slider
        if widget.label == "Chromecast announcement volume"
    ]
    assert sliders


def test_settings_scopes_announcement_controls_per_camera(dashboard_env, monkeypatch):
    monkeypatch.setattr(
        Config,
        "CAMERAS",
        '[{"name":"front","url":"rtsp://front/stream"},'
        '{"name":"back","url":"rtsp://back/stream"}]',
    )
    monkeypatch.setattr(Config, "RTSP_URL", None)

    at = _run_page("settings", dashboard_env)

    assert not at.exception
    labels = [widget.label for widget in at.toggle]
    for suffix in ("", " (front)", " (back)"):
        assert "Enable person-detection announcements" + suffix in labels
        assert "Announce direction of movement" + suffix in labels
        assert "Announce only inside ROI" + suffix in labels
        assert "Broadcast only during a schedule" + suffix in labels

    multiselects = [widget.label for widget in at.multiselect]
    for suffix in ("", " (front)", " (back)"):
        assert "Scheduled days" + suffix in multiselects

    sliders = [widget.label for widget in at.slider]
    assert "Property line for front" in sliders
    assert "Property line for back" in sliders

    buttons = [button.label for button in at.button]
    assert "Save ROI for front" in buttons
    assert "Clear ROI override" in buttons
    assert "Load snapshot" in buttons


def test_settings_saves_the_broadcast_schedule_per_camera(dashboard_env, monkeypatch):
    from datetime import time

    monkeypatch.setattr(
        Config, "CAMERAS", '[{"name":"front","url":"rtsp://front/stream"}]'
    )
    monkeypatch.setattr(Config, "RTSP_URL", None)

    at = _run_page("settings", dashboard_env)
    assert not at.exception

    schedule_toggle = next(
        widget
        for widget in at.toggle
        if widget.label == "Broadcast only during a schedule (front)"
    )
    schedule_toggle.set_value(True)
    days = next(
        widget for widget in at.multiselect if widget.label == "Scheduled days (front)"
    )
    days.set_value(["Sat", "Sun"])
    starts = next(
        widget for widget in at.time_input if widget.label == "Broadcast starts (front)"
    )
    starts.set_value(time(9, 0))
    ends = next(
        widget for widget in at.time_input if widget.label == "Broadcast ends (front)"
    )
    ends.set_value(time(17, 30))

    # The All cameras form submits first, then the tab per camera.
    save = [button for button in at.button if button.label == "Save schedule"][1]
    save.click().run()

    assert not at.exception
    stored = json.loads(
        (dashboard_env / "runtime_settings.json").read_text(encoding="utf-8")
    )
    assert stored["cameras"]["front"]["notification_schedule"] == {
        "enabled": True,
        "days": ["sat", "sun"],
        "start": "09:00",
        "end": "17:30",
    }


def test_roi_line_value_reads_a_rectangle():
    from src.dashboard.pages import _roi_line_value

    assert _roi_line_value("0.0,0.57;1.0,0.57;1.0,1.0;0.0,1.0") == 0.57
    assert _roi_line_value("0.1,0.2;0.5,0.1;0.9,0.8") == 0.57


def test_template_error_checks_placeholders():
    from src.dashboard.pages import _template_error

    assert _template_error("Person at {camera}: {desc}") is None
    assert "Unknown" in _template_error("Hello {name}")


def test_overview_shows_token_telemetry(dashboard_env):
    at = _run_page("overview", dashboard_env)

    captions = " ".join(caption.value for caption in at.caption)
    assert "320" in captions


def test_overview_lists_recent_confirmed_captures(dashboard_env):
    at = _run_page("overview", dashboard_env)

    markdown = " ".join(block.value for block in at.markdown)
    assert "✅ confirmed" in markdown
    assert any(button.label.startswith("View details") for button in at.button)


def test_detections_each_capture_opens_detail_dialog(dashboard_env):
    at = _run_page("detections", dashboard_env)

    tiles = [button for button in at.button if button.label.startswith("View details")]
    assert tiles

    at = tiles[0].click().run()

    assert not at.exception
    markdown = " ".join(block.value for block in at.markdown)
    assert "<dt>Captured</dt>" in markdown
    assert "<dt>Frame</dt>" in markdown


def test_live_events_rows_are_selectable(dashboard_env):
    at = _run_page("live_events", dashboard_env)

    assert not at.exception
    assert at.dataframe
    captions = " ".join(caption.value for caption in at.caption)
    assert "Select a row" in captions


def _authenticated(app: AppTest) -> bool:
    """Read the gate flag from AppTest's session state."""
    try:
        return bool(app.session_state["authenticated"])
    except KeyError:
        return False


def test_access_token_gate_requires_the_configured_token(dashboard_env, monkeypatch):
    monkeypatch.setattr(Config, "DASHBOARD_ACCESS_TOKEN", "s3cret-token")
    at = _run_page("require_access_token", dashboard_env)

    assert not _authenticated(at)
    assert not at.title

    at.text_input[0].set_value("wrong").run()
    assert not _authenticated(at)

    at.text_input[0].set_value("s3cret-token").run()
    assert _authenticated(at)
