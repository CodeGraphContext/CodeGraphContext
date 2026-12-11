"""Validation tests for the embedding configuration keys (#1977)."""

import pytest

from codegraphcontext.cli import config_manager


@pytest.mark.parametrize("value", ["1", "64", "256", "8192"])
def test_embedding_batch_size_accepts_positive_integers(value):
    ok, error = config_manager.validate_config_value("CGC_EMBEDDING_BATCH_SIZE", value)
    assert ok, error


@pytest.mark.parametrize("value", ["abc", "1.5", "0", "-1", "8193", ""])
def test_embedding_batch_size_rejects_invalid_values(value):
    ok, error = config_manager.validate_config_value("CGC_EMBEDDING_BATCH_SIZE", value)
    assert not ok
    assert "CGC_EMBEDDING_BATCH_SIZE" in error


@pytest.mark.parametrize("value", ["auto", "cpu", "cuda", "cuda:0", "cuda:7", "CUDA:1"])
def test_embedding_device_accepts_supported_values(value):
    ok, error = config_manager.validate_config_value("CGC_EMBEDDING_DEVICE", value)
    assert ok, error


@pytest.mark.parametrize("value", ["gpu", "cuda:", "cuda:x", "cuda:-1", "mps", ""])
def test_embedding_device_rejects_invalid_values(value):
    ok, error = config_manager.validate_config_value("CGC_EMBEDDING_DEVICE", value)
    assert not ok
    assert "CGC_EMBEDDING_DEVICE" in error


@pytest.mark.parametrize("value", ["float32", "float16", "FLOAT16"])
def test_embedding_precision_accepts_supported_values(value):
    ok, error = config_manager.validate_config_value("CGC_EMBEDDING_PRECISION", value)
    assert ok, error


@pytest.mark.parametrize("value", ["bf16", "half", "float64", ""])
def test_embedding_precision_rejects_invalid_values(value):
    ok, error = config_manager.validate_config_value("CGC_EMBEDDING_PRECISION", value)
    assert not ok
    assert "CGC_EMBEDDING_PRECISION" in error


def test_embedding_keys_are_part_of_default_config():
    assert config_manager.DEFAULT_CONFIG["CGC_EMBEDDING_BATCH_SIZE"] == "256"
    assert config_manager.DEFAULT_CONFIG["CGC_EMBEDDING_DEVICE"] == "auto"
    assert config_manager.DEFAULT_CONFIG["CGC_EMBEDDING_PRECISION"] == "float32"


def test_load_config_reads_embedding_environment_variables(monkeypatch, tmp_path):
    monkeypatch.setattr(config_manager, "CONFIG_FILE", tmp_path / ".env")
    monkeypatch.setattr(config_manager, "find_local_env", lambda: None)
    monkeypatch.setenv("CGC_EMBEDDING_BATCH_SIZE", "64")
    monkeypatch.setenv("CGC_EMBEDDING_DEVICE", "cuda:0")
    monkeypatch.setenv("CGC_EMBEDDING_PRECISION", "float16")

    config = config_manager.load_config()

    assert config["CGC_EMBEDDING_BATCH_SIZE"] == "64"
    assert config["CGC_EMBEDDING_DEVICE"] == "cuda:0"
    assert config["CGC_EMBEDDING_PRECISION"] == "float16"
