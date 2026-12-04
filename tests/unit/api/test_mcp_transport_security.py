"""Tests for MCP transport security Host/Origin wildcard matching."""

from codegraphcontext.api.auth import (
    DEFAULT_MCP_ALLOWED_ORIGINS,
    _host_matches,
    _origin_matches,
)


def test_origin_matches_valid_ports_and_absent_origin():
    assert _origin_matches(None, DEFAULT_MCP_ALLOWED_ORIGINS) is True
    assert _origin_matches("http://localhost", DEFAULT_MCP_ALLOWED_ORIGINS) is True
    assert _origin_matches("http://localhost:8000", DEFAULT_MCP_ALLOWED_ORIGINS) is True
    assert _origin_matches("http://127.0.0.1:3000", DEFAULT_MCP_ALLOWED_ORIGINS) is True
    assert _origin_matches("http://[::1]:5173", DEFAULT_MCP_ALLOWED_ORIGINS) is True


def test_origin_rejects_non_port_suffixes():
    assert _origin_matches("http://localhost:80@evil.com", DEFAULT_MCP_ALLOWED_ORIGINS) is False
    assert _origin_matches("http://localhost:80.evil.com", DEFAULT_MCP_ALLOWED_ORIGINS) is False
    assert _origin_matches("http://localhost:80/path", DEFAULT_MCP_ALLOWED_ORIGINS) is False
    assert _origin_matches("http://localhost:", DEFAULT_MCP_ALLOWED_ORIGINS) is False
    assert _origin_matches("http://localhost:abc", DEFAULT_MCP_ALLOWED_ORIGINS) is False
    assert _origin_matches("http://localhost:0", DEFAULT_MCP_ALLOWED_ORIGINS) is False
    assert _origin_matches("http://localhost:65536", DEFAULT_MCP_ALLOWED_ORIGINS) is False


def test_host_matches_strict_port_wildcards():
    allowed = ["localhost:*", "example.com"]
    assert _host_matches("localhost:8000", allowed) is True
    assert _host_matches("example.com", allowed) is True
    assert _host_matches(None, allowed) is False
    assert _host_matches("localhost:80@evil.com", allowed) is False
    assert _host_matches("localhost:foo", allowed) is False
    assert _host_matches("localhost:", allowed) is False
