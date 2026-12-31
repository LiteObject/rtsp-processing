"""Unit tests for configuration validation."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.config import Config


def test_valid_configuration_has_no_errors(configured):
    assert configured.validation_errors() == []


def test_missing_rtsp_url_is_reported(configured, monkeypatch):
    monkeypatch.setattr(Config, "RTSP_URL", None)
    assert any("RTSP_URL is required" in e
               for e in Config.validation_errors())


def test_invalid_rtsp_scheme_is_reported(configured, monkeypatch):
    monkeypatch.setattr(Config, "RTSP_URL", "camera.local/stream")
    assert any("RTSP_URL must start with" in e
               for e in Config.validation_errors())


def test_single_rtsp_url_becomes_the_default_camera(configured):
    sources = Config.camera_sources()

    assert [(source.name, source.url) for source in sources] == [
        ("default", "rtsp://camera.local/stream")]


def test_cameras_json_defines_named_sources(configured, monkeypatch):
    monkeypatch.setattr(Config, "CAMERAS",
                        '[{"name":"front","url":"rtsp://cam-front/stream"},'
                        '{"name":"back","url":"rtsp://cam-back/stream"}]')
    monkeypatch.setattr(Config, "RTSP_URL", None)

    sources = Config.camera_sources()

    assert [source.name for source in sources] == ["front", "back"]
    assert [source.url for source in sources] == [
        "rtsp://cam-front/stream", "rtsp://cam-back/stream"]
    assert Config.validation_errors() == []


def test_duplicate_camera_names_are_reported(configured, monkeypatch):
    monkeypatch.setattr(
        Config, "CAMERAS",
        '[{"name":"front","url":"rtsp://a/stream"},'
        '{"name":"Front","url":"rtsp://b/stream"}]')

    assert any("is duplicated" in error
               for error in Config.validation_errors())


def test_malformed_cameras_json_is_reported(configured, monkeypatch):
    monkeypatch.setattr(Config, "CAMERAS", "not-json")

    assert any("CAMERAS must be valid JSON" in error
               for error in Config.validation_errors())


def test_camera_name_with_path_separator_is_reported(configured, monkeypatch):
    monkeypatch.setattr(
        Config, "CAMERAS", '[{"name":"../front","url":"rtsp://a/stream"}]')

    assert any("CAMERAS[0].name" in error
               for error in Config.validation_errors())


def test_camera_url_scheme_is_reported(configured, monkeypatch):
    monkeypatch.setattr(
        Config, "CAMERAS", '[{"name":"front","url":"camera.local/stream"}]')

    assert any("CAMERAS[0].url must start with" in error
               for error in Config.validation_errors())


def test_camera_preview_url_is_optional_and_kept(configured, monkeypatch):
    monkeypatch.setattr(
        Config, "CAMERAS",
        '[{"name":"front","url":"rtsp://a/stream2",'
        '"preview_url":"rtsp://a/stream1"},'
        '{"name":"back","url":"rtsp://b/stream2"}]')
    monkeypatch.setattr(Config, "RTSP_URL", None)

    sources = Config.camera_sources()

    assert [(s.name, s.url, s.preview_url) for s in sources] == [
        ("front", "rtsp://a/stream2", "rtsp://a/stream1"),
        ("back", "rtsp://b/stream2", None),
    ]
    assert Config.validation_errors() == []


def test_camera_preview_url_scheme_is_reported(configured, monkeypatch):
    monkeypatch.setattr(
        Config, "CAMERAS",
        '[{"name":"front","url":"rtsp://a/stream2",'
        '"preview_url":"camera.local/stream1"}]')

    assert any("CAMERAS[0].preview_url must start with" in error
               for error in Config.validation_errors())


def test_multi_camera_default_template_names_the_camera(configured, monkeypatch):
    monkeypatch.setattr(
        Config, "CAMERAS",
        '[{"name":"front","url":"rtsp://a/stream"},'
        '{"name":"back","url":"rtsp://b/stream"}]')
    monkeypatch.setattr(Config, "BROADCAST_MESSAGE_TEMPLATE",
                        "Person detected: {desc}")

    assert Config.message_template() == (
        "Person detected at {camera}: {desc}")


def test_custom_message_template_is_never_overridden(configured, monkeypatch):
    monkeypatch.setattr(
        Config, "CAMERAS",
        '[{"name":"front","url":"rtsp://a/stream"},'
        '{"name":"back","url":"rtsp://b/stream"}]')
    monkeypatch.setattr(Config, "BROADCAST_MESSAGE_TEMPLATE",
                        "Heads up: {desc}")

    assert Config.message_template() == "Heads up: {desc}"


def test_explicit_default_text_template_still_opts_out(configured, monkeypatch):
    """Setting the template to the default text keeps the old wording."""
    monkeypatch.setattr(
        Config, "CAMERAS",
        '[{"name":"front","url":"rtsp://a/stream"},'
        '{"name":"back","url":"rtsp://b/stream"}]')
    monkeypatch.setattr(Config, "BROADCAST_MESSAGE_TEMPLATE",
                        "Person detected: {desc}")
    monkeypatch.setattr(Config, "_BROADCAST_TEMPLATE_ENV",
                        "Person detected: {desc}")

    assert Config.message_template() == "Person detected: {desc}"


def test_google_hub_target_requires_device_ip(configured, monkeypatch):
    monkeypatch.setattr(Config, "NOTIFICATION_TARGET", "google_hub")
    assert any("GOOGLE_DEVICE_IP is required" in e
               for e in Config.validation_errors())

    monkeypatch.setattr(Config, "NOTIFICATION_TARGET", "both")
    assert any("GOOGLE_DEVICE_IP is required" in e
               for e in Config.validation_errors())


def test_local_speaker_target_needs_no_google_device(configured):
    assert Config.validation_errors() == []


def test_openai_provider_requires_api_key(configured, monkeypatch):
    monkeypatch.setattr(Config, "OPENAI_API_KEY", None)
    assert any("OPENAI_API_KEY is required" in e
               for e in Config.validation_errors())


def test_ollama_provider_needs_no_openai_key(configured, monkeypatch):
    monkeypatch.setattr(Config, "VISION_PROVIDER", "ollama")
    monkeypatch.setattr(Config, "OPENAI_API_KEY", None)
    assert Config.validation_errors() == []


def test_deepseek_provider_requires_its_own_key(configured, monkeypatch):
    monkeypatch.setattr(Config, "VISION_PROVIDER", "deepseek")
    assert any("DEEPSEEK_API_KEY is required" in e
               for e in Config.validation_errors())

    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-deepseek")
    assert Config.validation_errors() == []


def test_muse_provider_requires_its_own_key(configured, monkeypatch):
    monkeypatch.setattr(Config, "VISION_PROVIDER", "muse")
    monkeypatch.setattr(Config, "MUSE_API_KEY", None)
    monkeypatch.setattr(Config, "MUSE_MODEL", "muse-ember-1.1")
    assert any("MUSE_API_KEY is required" in e
               for e in Config.validation_errors())

    monkeypatch.setattr(Config, "MUSE_API_KEY", "test-muse-key")
    assert Config.validation_errors() == []
    assert Config.vision_model_for("muse") == "muse-ember-1.1"


def test_muse_as_fallback_requires_key(configured, monkeypatch):
    monkeypatch.setattr(Config, "VISION_FALLBACK_PROVIDER", "muse")
    monkeypatch.setattr(Config, "MUSE_API_KEY", None)
    monkeypatch.setattr(Config, "MUSE_MODEL", "muse-ember-1.1")
    assert any("MUSE_API_KEY is required" in e
               for e in Config.validation_errors())


def test_text_only_model_is_rejected_for_vision(configured, monkeypatch):
    monkeypatch.setattr(Config, "VISION_PROVIDER", "deepseek")
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-deepseek")
    monkeypatch.setattr(Config, "DEEPSEEK_MODEL", "deepseek-v4-pro")

    assert any("not configured for vision" in e
               for e in Config.validation_errors())


def test_conflicting_provider_settings_are_rejected(configured, monkeypatch):
    monkeypatch.setattr(Config, "_LLM_PROVIDER_ALIAS", "ollama")
    monkeypatch.setattr(Config, "_VISION_PROVIDER_ENV", "openai")
    monkeypatch.setattr(Config, "VISION_PROVIDER", "openai")

    assert any("disagree" in e for e in Config.validation_errors())


def test_unknown_target_and_provider_are_reported(configured, monkeypatch):
    monkeypatch.setattr(Config, "NOTIFICATION_TARGET", "fax")
    monkeypatch.setattr(Config, "VISION_PROVIDER", "magic")
    errors = Config.validation_errors()
    assert any("NOTIFICATION_TARGET" in e for e in errors)
    assert any("VISION_PROVIDER must be one of" in e for e in errors)


def test_validate_reports_every_problem_at_once(configured, monkeypatch):
    monkeypatch.setattr(Config, "RTSP_URL", None)
    monkeypatch.setattr(Config, "BROADCAST_VOLUME", 2.0)

    with pytest.raises(ValueError) as excinfo:
        Config.validate()

    message = str(excinfo.value)
    assert "RTSP_URL is required" in message
    assert "BROADCAST_VOLUME" in message


def test_directory_that_is_a_file_is_reported(configured, monkeypatch, tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(Config, "IMAGES_DIR", str(blocker))

    assert any("IMAGES_DIR is not writable" in e
               for e in Config.validation_errors())


def test_malformed_roi_is_reported(configured, monkeypatch):
    monkeypatch.setattr(Config, "YOLO_ROI", "0.1,0.1;0.9,0.9")
    assert any("YOLO_ROI needs at least three points" in e
               for e in Config.validation_errors())

    monkeypatch.setattr(Config, "YOLO_ROI", "0.1,2;0.9,0.4;0.9,1.0")
    assert any("must be within 0..1" in e
               for e in Config.validation_errors())


def test_malformed_motion_door_roi_names_the_setting(configured, monkeypatch):
    monkeypatch.setattr(Config, "MOTION_DOOR_ROI", "0.1,0.1;0.9,0.9")

    assert any("MOTION_DOOR_ROI needs at least three points" in e
               for e in Config.validation_errors())


def test_motion_burst_bounds_are_reported(configured, monkeypatch):
    monkeypatch.setattr(Config, "MOTION_BURST_FRAMES", 1)
    monkeypatch.setattr(Config, "MOTION_MIN_CHANGE", 0.0)

    errors = Config.validation_errors()
    assert any("MOTION_BURST_FRAMES must be between 2 and 10" in e
               for e in errors)
    assert any("MOTION_MIN_CHANGE must be between 0.0 and 1.0" in e
               for e in errors)


def test_persistence_window_must_cover_min_hits(configured, monkeypatch):
    monkeypatch.setattr(Config, "YOLO_MIN_HITS", 4)
    monkeypatch.setattr(Config, "YOLO_HIT_WINDOW", 3)

    assert any("YOLO_HIT_WINDOW must be >= YOLO_MIN_HITS" in e
               for e in Config.validation_errors())


def test_yolo_animal_classes_default_blank_and_subset(configured, monkeypatch):
    from src.config import parse_yolo_animal_classes

    default, errors = parse_yolo_animal_classes(None)
    assert "dog" in default and "bird" in default and errors == []
    assert parse_yolo_animal_classes("") == ((), [])
    assert parse_yolo_animal_classes("dog, cat") == (("dog", "cat"), [])
    names, errors = parse_yolo_animal_classes("dog,dragon")
    assert names == ("dog",)
    assert any("unknown animal" in e for e in errors)

    monkeypatch.setattr(Config, "YOLO_ANIMAL_CLASSES_RAW", "dog,dragon")
    assert Config.yolo_animal_classes() == ("dog",)
    assert any("unknown animal" in e for e in Config.validation_errors())
    assert Config.yolo_subject_classes()[0] == 0
    assert 16 in Config.yolo_subject_classes()  # dog
    assert 14 not in Config.yolo_subject_classes()  # bird disabled here


def test_yolo_animal_classes_blank_disables_subjects(configured, monkeypatch):
    monkeypatch.setattr(Config, "YOLO_ANIMAL_CLASSES_RAW", "")
    assert Config.yolo_animal_classes() == ()
    assert Config.yolo_subject_classes() == [0]


def test_mask_url_hides_the_password():
    from src.app import mask_url

    assert mask_url("rtsp://user:secret@camera.local/stream") == (
        "rtsp://user:***@camera.local/stream")
    assert mask_url("rtsp://camera.local/stream") == "rtsp://camera.local/stream"
    assert mask_url(None) is None


def test_malformed_environment_values_are_reported_without_a_traceback():
    """A non-numeric value becomes a validation error instead of an import crash."""
    env = os.environ.copy()
    env["CAPTURE_INTERVAL"] = "ten"
    env["BROADCAST_VOLUME"] = "loud"

    result = subprocess.run(
        [sys.executable, "-c",
         "from src.config import Config;"
         "print('\\n'.join(Config.validation_errors()))"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "CAPTURE_INTERVAL must be an integer" in result.stdout
    assert "BROADCAST_VOLUME must be a number" in result.stdout
