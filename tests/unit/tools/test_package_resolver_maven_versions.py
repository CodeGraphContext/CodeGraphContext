"""The Java resolver picks the newest version directory of a Maven artifact.

Version directories must be ordered numerically: as plain strings "1.9.0"
sorts after "1.10.0" and "9.4" after "10.0", so the oldest one was picked.
"""
from pathlib import Path

import pytest

from codegraphcontext.tools.package_resolver import get_local_package_path


def _artifact(home: Path, versions: list[str]) -> Path:
    artifact = home / ".m2" / "repository" / "com" / "example" / "lib"
    for version in versions:
        (artifact / version).mkdir(parents=True)
    return artifact


@pytest.mark.parametrize(
    "versions, newest",
    [
        (["1.9.0", "1.10.0", "1.2.3"], "1.10.0"),
        (["9.4", "10.0", "2.0"], "10.0"),
        (["2.0.0-RC1", "2.0.0", "1.12.0"], "2.0.0"),
        (["3.1-SNAPSHOT", "3.0", "3.1-RC1"], "3.1-SNAPSHOT"),
        (["2.0.0-RC1", "2.0", "1.9"], "2.0"),
        (["2.0", "2.0.1"], "2.0.1"),
    ],
)
def test_picks_newest_maven_version(tmp_path, monkeypatch, versions, newest):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    artifact = _artifact(tmp_path, versions)
    assert get_local_package_path("com.example:lib", "java") == str((artifact / newest).resolve())
