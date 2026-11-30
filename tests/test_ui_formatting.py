"""Unit tests for dashboard event rendering and HTML escaping."""

from datetime import datetime

from src import ui_dashboard
from src.event_schema import EventType


def _event(event_type, data):
    return {"timestamp": datetime.now(), "type": event_type, "data": data}


def _capture_markdown(monkeypatch):
    rendered = []
    monkeypatch.setattr(ui_dashboard.st, "markdown",
                        lambda body, **kwargs: rendered.append(body))
    return rendered


def test_untrusted_text_is_escaped_in_cards(monkeypatch):
    rendered = _capture_markdown(monkeypatch)

    ui_dashboard.show_enhanced_events([
        _event(EventType.ANALYSIS.value,
               {"status": "error", "description": "<script>alert(1)</script>"}),
        _event(EventType.NOTIFICATION.value,
               {"success": True,
                "message": "<img src=x onerror=alert(1)>",
                "target": "<b>hub</b>"}),
    ])

    markup = "\n".join(rendered)
    assert "<script>" not in markup
    assert "<img" not in markup
    assert "<b>" not in markup
    assert "&lt;script&gt;" in markup


def test_image_card_uses_shared_path_field(monkeypatch):
    rendered = _capture_markdown(monkeypatch)

    ui_dashboard.show_enhanced_events([
        _event(EventType.IMAGE.value,
               {"path": "images/capture_1_Detected.jpg", "status": "detected"}),
    ])

    markup = "\n".join(rendered)
    assert "capture_1_Detected.jpg" in markup
    assert "Person Detected" in markup


def test_unknown_event_type_still_renders(monkeypatch):
    rendered = _capture_markdown(monkeypatch)

    ui_dashboard.show_enhanced_events([_event("custom", {})])

    assert rendered
    assert "Custom" in rendered[0]


def test_format_event_accepts_legacy_filepath():
    text = ui_dashboard.format_event_for_display(
        _event("image", {"filepath": "images/capture_0.jpg"}))

    assert "capture_0.jpg" in text
