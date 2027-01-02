"""Unit tests for the CODEOWNERS utility."""

from pathlib import Path

import pytest

from codegraphcontext.utils.codeowners import (
    MAX_CODEOWNERS_BYTES,
    discover_codeowners,
    find_repo_root,
    parse_codeowners,
    resolve_code_owners,
)


def make_repo(tmp_path: Path, codeowners_text: str, location: str = ".github/CODEOWNERS") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    target = repo / location
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(codeowners_text, encoding="utf-8")
    return repo


def test_discover_prefers_github_dir(tmp_path):
    repo = make_repo(tmp_path, "a @o\n", ".github/CODEOWNERS")
    (repo / "CODEOWNERS").write_text("b @o\n")
    (repo / "docs").mkdir()
    (repo / "docs" / "CODEOWNERS").write_text("c @o\n")
    assert discover_codeowners(repo) == repo / ".github" / "CODEOWNERS"


def test_discover_root_over_docs(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "CODEOWNERS").write_text("b @o\n")
    (repo / "docs").mkdir()
    (repo / "docs" / "CODEOWNERS").write_text("c @o\n")
    assert discover_codeowners(repo) == repo / "CODEOWNERS"


def test_discover_docs_fallback(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "docs").mkdir()
    (repo / "docs" / "CODEOWNERS").write_text("c @o\n")
    assert discover_codeowners(repo) == repo / "docs" / "CODEOWNERS"


def test_discover_none(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    assert discover_codeowners(repo) is None


def test_find_repo_root(tmp_path):
    repo = make_repo(tmp_path, "a @o\n")
    sub = repo / "src" / "deep"
    sub.mkdir(parents=True)
    assert find_repo_root(sub) == repo


def test_parse_blank_and_comments(tmp_path):
    repo = make_repo(tmp_path, "\n# comment\n   \n*.py @team\n")
    rules, diags = parse_codeowners(discover_codeowners(repo))
    assert len(rules) == 1
    assert rules[0].pattern == "*.py"
    assert rules[0].owners == ["@team"]
    assert diags == []


def test_inline_comment(tmp_path):
    repo = make_repo(tmp_path, "*.py @team # trailing\n")
    rules, diags = parse_codeowners(discover_codeowners(repo))
    assert len(rules) == 1
    assert rules[0].owners == ["@team"]
    assert diags == []


def test_multiple_owners(tmp_path):
    repo = make_repo(tmp_path, "*.py @a @b @c\n")
    rules, diags = parse_codeowners(discover_codeowners(repo))
    assert len(rules) == 1
    assert rules[0].owners == ["@a", "@b", "@c"]
    assert diags == []


def test_email_owner(tmp_path):
    repo = make_repo(tmp_path, "*.py foo@bar.com\n")
    rules, diags = parse_codeowners(discover_codeowners(repo))
    assert rules[0].owners == ["foo@bar.com"]
    assert diags == []


def test_team_owner(tmp_path):
    repo = make_repo(tmp_path, "*.py @org/team-name\n")
    rules, _ = parse_codeowners(discover_codeowners(repo))
    assert rules[0].owners == ["@org/team-name"]


def test_escaped_space(tmp_path):
    repo = make_repo(tmp_path, r"docs/my\ dir/** @team" + "\n")
    rules, diags = parse_codeowners(discover_codeowners(repo))
    assert rules[0].pattern == "docs/my dir/**"
    assert diags == []


def test_ownerless_rule_is_valid(tmp_path):
    repo = make_repo(tmp_path, "*.py\n")
    rules, diags = parse_codeowners(discover_codeowners(repo))
    assert len(rules) == 1
    assert rules[0].pattern == "*.py"
    assert rules[0].owners == []
    assert diags == []


def test_invalid_owner_diagnostic(tmp_path):
    repo = make_repo(tmp_path, "*.py @valid @bad!\n")
    rules, diags = parse_codeowners(discover_codeowners(repo))
    assert rules == []
    dd = [d.to_dict() for d in diags]
    assert any("invalid owner" in d["message"] for d in dd)


def test_negation_skipped(tmp_path):
    repo = make_repo(tmp_path, "!vendor/ @x\n")
    rules, diags = parse_codeowners(discover_codeowners(repo))
    assert rules == []
    dd = [d.to_dict() for d in diags]
    assert any("negation" in d["message"] for d in dd)


def test_bom_and_crlf(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".github").mkdir()
    (repo / ".github" / "CODEOWNERS").write_bytes(b"\xef\xbb\xbf*.py @team\r\n")
    rules, diags = parse_codeowners(discover_codeowners(repo))
    assert len(rules) == 1
    assert rules[0].pattern == "*.py"
    assert diags == []


def test_file_too_large(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".github").mkdir()
    big = repo / ".github" / "CODEOWNERS"
    big.write_bytes(b"*.py @t\n" * (MAX_CODEOWNERS_BYTES // 4))
    # ensure exceeds
    big.write_bytes(b"x" * (MAX_CODEOWNERS_BYTES + 10))
    rules, diags = parse_codeowners(big)
    assert rules == []
    dd = [d.to_dict() for d in diags]
    assert any("exceeds" in d["message"] for d in dd)


def test_last_match_wins(tmp_path):
    repo = make_repo(tmp_path, "*.py @first\n*.py @second\n")
    r = resolve_code_owners(repo, "foo.py")
    assert r["owned"] is True
    assert r["owners"] == ["@second"]
    assert r["matched_pattern"] == "*.py"
    assert r["rule_line"] == 2


def test_invalid_later_does_not_override(tmp_path):
    repo = make_repo(tmp_path, "*.py @first\n*.py @@@\n")
    r = resolve_code_owners(repo, "foo.py")
    # second rule has no valid owners -> skipped; first remains
    assert r["owned"] is True
    assert r["owners"] == ["@first"]


def test_wildcard_star(tmp_path):
    repo = make_repo(tmp_path, "*.py @t\n")
    r = resolve_code_owners(repo, "src/a.py")
    assert r["owned"] is True
    assert r["owners"] == ["@t"]


def test_question_mark(tmp_path):
    repo = make_repo(tmp_path, "?.py @t\n")
    assert resolve_code_owners(repo, "a.py")["owned"] is True
    assert resolve_code_owners(repo, "ab.py")["owned"] is False


def test_double_star(tmp_path):
    repo = make_repo(tmp_path, "src/**/*.py @t\n")
    assert resolve_code_owners(repo, "src/a/b.py")["owned"] is True
    assert resolve_code_owners(repo, "src/a.py")["owned"] is True  # ** matches zero or more dirs


def test_leading_slash_anchoring(tmp_path):
    repo = make_repo(tmp_path, "/docs/** @t\n")
    assert resolve_code_owners(repo, "docs/x.md")["owned"] is True
    assert resolve_code_owners(repo, "src/docs/x.md")["owned"] is False


def test_internal_slash_anchoring(tmp_path):
    repo = make_repo(tmp_path, "src/auth/** @t\n")
    assert resolve_code_owners(repo, "src/auth/x.py")["owned"] is True
    assert resolve_code_owners(repo, "other/src/auth/x.py")["owned"] is False


def test_no_slash_matches_any_depth(tmp_path):
    repo = make_repo(tmp_path, "README.md @t\n")
    assert resolve_code_owners(repo, "README.md")["owned"] is True
    assert resolve_code_owners(repo, "src/README.md")["owned"] is True


def test_trailing_slash_directory(tmp_path):
    repo = make_repo(tmp_path, "docs/ @t\n")
    assert resolve_code_owners(repo, "docs/x.md")["owned"] is True
    assert resolve_code_owners(repo, "docs/sub/y.md")["owned"] is True


def test_case_sensitive(tmp_path):
    repo = make_repo(tmp_path, "*.PY @t\n")
    assert resolve_code_owners(repo, "foo.py")["owned"] is False
    assert resolve_code_owners(repo, "foo.PY")["owned"] is True


def test_unowned(tmp_path):
    repo = make_repo(tmp_path, "*.py @t\n")
    r = resolve_code_owners(repo, "README.md")
    assert r["owned"] is False
    assert r["owners"] == []
    assert r["matched_pattern"] is None
    assert r["rule_line"] is None
    assert r["source_file"] == ".github/CODEOWNERS"


def test_missing_codeowners(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    r = resolve_code_owners(repo, "foo.py")
    assert r["owned"] is False
    assert r["source_file"] is None
    assert r["diagnostics"] == []


def test_nonexistent_target_still_resolves(tmp_path):
    repo = make_repo(tmp_path, "*.py @t\n")
    r = resolve_code_owners(repo, "does/not/exist.py")
    assert r["owned"] is True
    assert r["file_exists"] is False


def test_existing_target_file_exists(tmp_path):
    repo = make_repo(tmp_path, "*.py @t\n")
    (repo / "a.py").write_text("x")
    r = resolve_code_owners(repo, "a.py")
    assert r["file_exists"] is True


def test_traversal_rejected(tmp_path):
    repo = make_repo(tmp_path, "*.py @t\n")
    r = resolve_code_owners(repo, "../etc/passwd")
    assert "error" in r


def test_absolute_escape_rejected(tmp_path):
    repo = make_repo(tmp_path, "*.py @t\n")
    r = resolve_code_owners(repo, str(Path("/etc/passwd")))
    assert "error" in r


def test_discovery_precedence_in_resolution(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "CODEOWNERS").write_text("*.py @root-owner\n")
    r = resolve_code_owners(repo, "a.py")
    assert r["source_file"] == "CODEOWNERS"
    assert r["owners"] == ["@root-owner"]


def test_symlink_escape_rejected(tmp_path):
    repo = make_repo(tmp_path, "*.py @t\n")
    outside = tmp_path / "outside.py"
    outside.write_text("x")
    link = repo / "link.py"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported")
    r = resolve_code_owners(repo, "link.py")
    assert "error" in r, r


def test_root_path(tmp_path):
    repo = make_repo(tmp_path, "* @t\n")
    r = resolve_code_owners(repo, ".")
    assert r["owned"] is True


def test_diagnostics_returned(tmp_path):
    repo = make_repo(tmp_path, "*.py\n*.js @a @bad!\n")
    r = resolve_code_owners(repo, "x.js")
    # invalid rule skipped; no valid rule matches x.js -> unowned
    assert r["owned"] is False
    assert any("invalid owner" in d["message"] for d in r["diagnostics"])


def test_ownerless_rule_overrides(tmp_path):
    repo = make_repo(tmp_path, "/apps/ @platform-team\n/apps/internal\n")
    r = resolve_code_owners(repo, "apps/internal/x.py")
    assert r["owned"] is False
    assert r["owners"] == []
    assert r["matched_pattern"] == "/apps/internal"
    assert r["rule_line"] == 2
    assert r["source_file"] == ".github/CODEOWNERS"


def test_ownerless_does_not_affect_other_paths(tmp_path):
    repo = make_repo(tmp_path, "/apps/ @platform-team\n/apps/internal\n")
    r = resolve_code_owners(repo, "apps/other/x.py")
    assert r["owned"] is True
    assert r["owners"] == ["@platform-team"]


def test_later_valid_rule_reassigns_after_ownerless(tmp_path):
    repo = make_repo(tmp_path, "/apps/ @platform-team\n/apps/internal\n/apps/internal/special @special-team\n")
    r = resolve_code_owners(repo, "apps/internal/special/x.py")
    assert r["owned"] is True
    assert r["owners"] == ["@special-team"]
    r2 = resolve_code_owners(repo, "apps/internal/other/x.py")
    assert r2["owned"] is False


def test_invalid_owner_skips_entire_rule(tmp_path):
    repo = make_repo(tmp_path, "*.py @first\n*.py @valid @bad!\n*.py @second\n")
    # middle rule invalid -> skipped; last valid rule wins for .py
    r = resolve_code_owners(repo, "foo.py")
    assert r["owned"] is True
    assert r["owners"] == ["@second"]
    # earlier valid rule still applicable where later doesn't match
    repo2 = make_repo(tmp_path, "*.py @first\n*.md @valid @bad!\n")
    r2 = resolve_code_owners(repo2, "foo.py")
    assert r2["owned"] is True
    assert r2["owners"] == ["@first"]


def test_ownerless_distinguished_from_no_match(tmp_path):
    repo = make_repo(tmp_path, "/apps/ @platform-team\n/apps/internal\n")
    r = resolve_code_owners(repo, "apps/internal/x.py")
    assert r["matched_pattern"] == "/apps/internal"  # not None
    r2 = resolve_code_owners(repo, "unrelated/x.py")
    assert r2["matched_pattern"] is None


def test_docs_star_direct_child_only(tmp_path):
    repo = make_repo(tmp_path, "docs/* @docs-team\n")
    assert resolve_code_owners(repo, "docs/getting-started.md")["owned"] is True
    assert resolve_code_owners(repo, "docs/build-app/troubleshooting.md")["owned"] is False


def test_recursive_double_star(tmp_path):
    repo = make_repo(tmp_path, "docs/** @docs-team\n")
    assert resolve_code_owners(repo, "docs/getting-started.md")["owned"] is True
    assert resolve_code_owners(repo, "docs/build-app/troubleshooting.md")["owned"] is True


def test_escaped_leading_hash_diagnostic(tmp_path):
    repo = make_repo(tmp_path, "\\#foo @team\n")
    rules, diags = parse_codeowners(discover_codeowners(repo))
    assert rules == []
    assert any("escaped leading hash" in d["message"] for d in [x.to_dict() for x in diags])


def test_external_symlink_codeowners_rejected(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".github").mkdir()
    external = tmp_path / "external_codeowners"
    external.write_text("*.py @evil\n")
    link = repo / ".github" / "CODEOWNERS"
    try:
        link.symlink_to(external)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported")
    r = resolve_code_owners(repo, "foo.py")
    assert r["owned"] is False
    assert r["owners"] == []
    assert r["source_file"] is None
    assert any("resolves outside" in d["message"] for d in r["diagnostics"])


def test_consecutive_wildcard_edge_cases(tmp_path):
    # foo**bar: non-standalone ** collapses to *, single segment
    repo = make_repo(tmp_path, "foo**bar @t\n")
    assert resolve_code_owners(repo, "fooXXbar")["owned"] is True
    assert resolve_code_owners(repo, "foo/bar")["owned"] is False

    # **/foo leading recursive
    repo = make_repo(tmp_path, "**/foo @t\n")
    assert resolve_code_owners(repo, "foo")["owned"] is True
    assert resolve_code_owners(repo, "x/foo")["owned"] is True

    # abc/** trailing recursive
    repo = make_repo(tmp_path, "abc/** @t\n")
    assert resolve_code_owners(repo, "abc/x")["owned"] is True
    assert resolve_code_owners(repo, "abc/x/y")["owned"] is True

    # a/**/b intermediate recursive
    repo = make_repo(tmp_path, "a/**/b @t\n")
    assert resolve_code_owners(repo, "a/b")["owned"] is True
    assert resolve_code_owners(repo, "a/x/b")["owned"] is True

    # docs/* direct child only
    repo = make_repo(tmp_path, "docs/* @docs\n")
    assert resolve_code_owners(repo, "docs/getting-started.md")["owned"] is True
    assert resolve_code_owners(repo, "docs/build-app/troubleshooting.md")["owned"] is False

    # docs/** recursive
    repo = make_repo(tmp_path, "docs/** @docs\n")
    assert resolve_code_owners(repo, "docs/getting-started.md")["owned"] is True
    assert resolve_code_owners(repo, "docs/build-app/troubleshooting.md")["owned"] is True

    # apps/ directory ownership
    repo = make_repo(tmp_path, "apps/ @apps\n")
    assert resolve_code_owners(repo, "apps/x.md")["owned"] is True
    assert resolve_code_owners(repo, "apps/sub/y.md")["owned"] is True

    # /apps/ anchored
    repo = make_repo(tmp_path, "/apps/ @rootapps\n")
    assert resolve_code_owners(repo, "apps/x.md")["owned"] is True
    assert resolve_code_owners(repo, "other/apps/x.md")["owned"] is False


def test_consecutive_asterisk_edge_cases(tmp_path):
    # foo**bar collapses to ordinary wildcard
    repo = make_repo(tmp_path, "foo**bar @t\n")
    assert resolve_code_owners(repo, "fooXXbar")["owned"] is True
    assert resolve_code_owners(repo, "foo/bar")["owned"] is False

    # three or more asterisks are ordinary wildcards, not recursive
    repo = make_repo(tmp_path, "a/***/b @t\n")
    assert resolve_code_owners(repo, "a/x/b")["owned"] is True
    assert resolve_code_owners(repo, "a/x/y/b")["owned"] is False

    # foo***bar / foo****bar behave as ordinary wildcards
    repo = make_repo(tmp_path, "foo***bar @t\n")
    assert resolve_code_owners(repo, "fooXXbar")["owned"] is True
    assert resolve_code_owners(repo, "foo/bar")["owned"] is False

    # standalone forms preserved
    repo = make_repo(tmp_path, "**/foo @t\n")
    assert resolve_code_owners(repo, "foo")["owned"] is True
    assert resolve_code_owners(repo, "x/foo")["owned"] is True
    repo = make_repo(tmp_path, "abc/** @t\n")
    assert resolve_code_owners(repo, "abc/x")["owned"] is True
    assert resolve_code_owners(repo, "abc/x/y")["owned"] is True
    repo = make_repo(tmp_path, "a/**/b @t\n")
    assert resolve_code_owners(repo, "a/b")["owned"] is True
    assert resolve_code_owners(repo, "a/x/y/b")["owned"] is True


def test_char_range_treated_literally(tmp_path):
    repo = make_repo(tmp_path, "src/[a-z]/*.py @t\n")
    # should not match src/foo/x.py via range; treated literally
    assert resolve_code_owners(repo, "src/foo/x.py")["owned"] is False
    assert resolve_code_owners(repo, "src/[a-z]/x.py")["owned"] is True
