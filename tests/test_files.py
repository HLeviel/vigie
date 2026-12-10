import os
import stat
from pathlib import Path

import pytest

from vigie.files import replace_private, write_private


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_write_private_creates_a_0600_file_and_its_parents(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "out.txt"
    write_private(target, "é")
    assert target.read_bytes() == "é".encode() and mode(target) == 0o600
    write_private(target, b"\x00\x01")
    assert target.read_bytes() == b"\x00\x01"


def test_write_private_tightens_an_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "old.txt"
    target.write_text("long ancien contenu")
    target.chmod(0o644)
    write_private(target, "x")
    assert target.read_text() == "x" and mode(target) == 0o600


def test_write_private_refuses_a_symlink(tmp_path: Path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("intact")
    link = tmp_path / "link.txt"
    link.symlink_to(victim)
    with pytest.raises(OSError):  # noqa: PT011 (ELOOP selon le système)
        write_private(link, "pwned")
    assert victim.read_text() == "intact"


def test_write_private_exclusive_never_overwrites(tmp_path: Path) -> None:
    target = tmp_path / "once.txt"
    write_private(target, "1", exclusive=True)
    with pytest.raises(FileExistsError):
        write_private(target, "2", exclusive=True)
    assert target.read_text() == "1"


def test_replace_private_is_atomic_and_private(tmp_path: Path) -> None:
    target = tmp_path / "state.db"
    target.write_bytes(b"old")
    target.chmod(0o644)
    replace_private(target, b"new")
    assert target.read_bytes() == b"new" and mode(target) == 0o600
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.db"]


def test_replace_private_cleans_up_and_keeps_the_old_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "state.db"
    target.write_bytes(b"old")

    def boom(*_: object) -> None:
        raise OSError("disque plein")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disque plein"):
        replace_private(target, b"new")
    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.db"]


def test_write_failure_closes_the_descriptor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(*_: object) -> None:
        raise OSError("fchmod refusé")

    monkeypatch.setattr(os, "fchmod", boom)
    with pytest.raises(OSError, match="fchmod"):
        write_private(tmp_path / "x", "x")
    with pytest.raises(OSError, match="fchmod"):
        replace_private(tmp_path / "y", "y")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x"]  # y : temporaire supprimé
