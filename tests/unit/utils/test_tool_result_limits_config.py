"""get_tool_result_limit must tolerate a TOOL_RESULT_LIMITS value that is valid
JSON but not an object, falling back like it does for unparseable values."""
import pytest

from codegraphcontext.utils.tool_limits import get_tool_result_limit


@pytest.fixture
def config(monkeypatch):
    values = {}
    monkeypatch.setattr(
        "codegraphcontext.cli.config_manager.get_config_value", lambda key: values.get(key)
    )
    return values


@pytest.mark.parametrize("raw", ["20", "true", "null", "[\"find_code\"]", "\"find_code\""])
def test_non_object_json_falls_back_to_defaults(config, raw):
    config["TOOL_RESULT_LIMITS"] = raw
    assert get_tool_result_limit("find_code") == 20
    assert get_tool_result_limit("find_code", default=7) == 7
    assert get_tool_result_limit("unknown_tool") is None


def test_object_entry_still_wins(config):
    config["TOOL_RESULT_LIMITS"] = '{"find_code": 5}'
    assert get_tool_result_limit("find_code", default=7) == 5
