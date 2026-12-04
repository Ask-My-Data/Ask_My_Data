import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from askmydata.private_files import private_dir, write_private


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


@pytest.fixture(autouse=True)
def permissive_umask() -> Iterator[None]:
    """A umask that lets everyone read new files, to check the modes do not depend on it."""
    previous = os.umask(0o002)
    yield
    os.umask(previous)


def test_private_dir_creates_or_restricts_the_directory(tmp_path: Path) -> None:
    new, existing = tmp_path / "a" / "b", tmp_path / "existing"
    existing.mkdir(mode=0o775)

    private_dir(new)
    private_dir(existing)

    assert (mode(new), mode(existing)) == (0o700, 0o700)


def test_write_private_creates_an_owner_only_file(tmp_path: Path) -> None:
    path = tmp_path / "sessions" / "s.json"

    write_private(path, "first")
    write_private(path, "second")

    assert path.read_text(encoding="utf-8") == "second"
    assert (mode(path.parent), mode(path)) == (0o700, 0o600)
    assert [p.name for p in path.parent.iterdir()] == ["s.json"]  # no temporary file left


def test_write_private_replaces_a_symlink_instead_of_following_it(tmp_path: Path) -> None:
    target = tmp_path / "victim.txt"
    target.write_text("keep me", encoding="utf-8")
    path = tmp_path / "private" / "s.json"
    path.parent.mkdir()
    path.symlink_to(target)

    write_private(path, "session")

    assert target.read_text(encoding="utf-8") == "keep me"
    assert not path.is_symlink()
    assert path.read_text(encoding="utf-8") == "session"


def test_failed_write_leaves_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "s.json"
    path.write_text("old", encoding="utf-8")

    def fail(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        write_private(path, "new")

    assert path.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["s.json"]
