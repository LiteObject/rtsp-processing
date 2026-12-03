"""Unit tests for the CLI startup helpers."""

import pytest

from src import app
from src.config import Config


def test_mask_key_reveals_only_last_four_characters():
    assert app.mask_key("sk-proj-abcdefghijkl") == "********ijkl"


def test_mask_key_handles_short_and_empty_values():
    assert app.mask_key("short") == "***"
    assert app.mask_key(None) is None


def test_validate_config_or_exit_accepts_a_valid_configuration(configured, capsys):
    app.validate_config_or_exit()

    assert capsys.readouterr().err == ""


def test_validate_config_or_exit_lists_every_problem(configured, monkeypatch, capsys):
    monkeypatch.setattr(Config, "RTSP_URL", None)
    monkeypatch.setattr(Config, "MAX_IMAGES", 0)

    with pytest.raises(SystemExit) as excinfo:
        app.validate_config_or_exit()

    assert excinfo.value.code == 1
    stderr = capsys.readouterr().err
    assert "RTSP_URL is required" in stderr
    assert "MAX_IMAGES must be positive" in stderr
