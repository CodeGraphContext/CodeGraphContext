from unittest.mock import patch
from codegraphcontext.utils.debug_log import (
    critical_logger,
    debug_log,
    info_logger,
    error_logger,
    warning_logger,
    debug_logger,
)


def test_critical_logger_exists():
    assert callable(critical_logger)


def test_critical_logger_calls_logger_critical():
    with patch("codegraphcontext.utils.debug_log.logger") as mock_logger:
        with patch("codegraphcontext.utils.debug_log._should_log", return_value=True):
            critical_logger("test critical message")
    mock_logger.critical.assert_called_once_with("test critical message")


def test_critical_logger_respects_should_log_false():
    with patch("codegraphcontext.utils.debug_log.logger") as mock_logger:
        with patch("codegraphcontext.utils.debug_log._should_log", return_value=False):
            critical_logger("should not be logged")
    mock_logger.critical.assert_not_called()


def test_critical_logger_checks_correct_level():
    with patch("codegraphcontext.utils.debug_log._should_log", return_value=False) as mock_should_log:
        with patch("codegraphcontext.utils.debug_log.logger"):
            critical_logger("test")
    mock_should_log.assert_called_once_with("CRITICAL")


def test_critical_logger_returns_none_when_suppressed():
    with patch("codegraphcontext.utils.debug_log._should_log", return_value=False):
        result = critical_logger("suppressed")
    assert result is None


def test_all_loggers_consistent_pattern():
    with patch("codegraphcontext.utils.debug_log.logger") as mock_logger:
        with patch("codegraphcontext.utils.debug_log._should_log", return_value=True):
            critical_logger("c")
            info_logger("i")
            error_logger("e")
            warning_logger("w")
    mock_logger.critical.assert_called_once_with("c")
    mock_logger.info.assert_called_once_with("i")
    mock_logger.error.assert_called_once_with("e")
    mock_logger.warning.assert_called_once_with("w")


def test_debug_log_writes_any_character(tmp_path):
    log_file = tmp_path / "debug.log"
    config = {"DEBUG_LOGS": True, "DEBUG_LOG_PATH": str(log_file)}
    with patch(
        "codegraphcontext.utils.debug_log._get_config_value",
        side_effect=lambda key, default: config.get(key, default),
    ):
        # \udcff is how Python shows a byte in a file name that is not valid UTF-8
        debug_log("\u0142.py \u0645.py \udcff.py")
    assert "\u0142.py \u0645.py \\udcff.py" in log_file.read_text(encoding="utf-8")
