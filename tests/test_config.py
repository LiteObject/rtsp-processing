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
    assert "RTSP_URL is required" in Config.validation_errors()


def test_invalid_rtsp_scheme_is_reported(configured, monkeypatch):
    monkeypatch.setattr(Config, "RTSP_URL", "camera.local/stream")
    assert any("RTSP_URL must start with" in e
               for e in Config.validation_errors())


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
    monkeypatch.setattr(Config, "DEFAULT_LLM_PROVIDER", "ollama")
    monkeypatch.setattr(Config, "OPENAI_API_KEY", None)
    assert Config.validation_errors() == []


def test_unknown_target_and_provider_are_reported(configured, monkeypatch):
    monkeypatch.setattr(Config, "NOTIFICATION_TARGET", "fax")
    monkeypatch.setattr(Config, "DEFAULT_LLM_PROVIDER", "magic")
    errors = Config.validation_errors()
    assert len(errors) == 2
    assert any("NOTIFICATION_TARGET" in e for e in errors)
    assert any("LLM_PROVIDER" in e for e in errors)


def test_validate_reports_every_problem_at_once(configured, monkeypatch):
    monkeypatch.setattr(Config, "RTSP_URL", None)
    monkeypatch.setattr(Config, "BROADCAST_VOLUME", 2.0)

    with pytest.raises(ValueError) as excinfo:
        Config.validate()

    message = str(excinfo.value)
    assert "RTSP_URL is required" in message
    assert "BROADCAST_VOLUME" in message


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
