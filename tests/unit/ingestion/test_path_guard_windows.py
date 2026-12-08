import ctypes
import errno
import os
import stat
import sys
from ctypes import wintypes
from pathlib import Path
from unicodedata import normalize

import pytest

from localmind.ingestion import (
    ErrorCode,
    IngestionLimits,
    PathGuard,
    PathRejected,
    ProtectedLocations,
    RootRejected,
    _winfs,
    discover,
    discovery,
)
from localmind.ingestion import path_guard as pg
from tests.unit.ingestion.conftest import DIRECTORY_ID, OS_MESSAGE, TEXT, assert_safe
from tests.unit.ingestion.test_path_guard import stat_with_changes

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="requires Windows filesystem APIs")


def set_attributes(path: Path, attributes: int) -> None:
    set_file_attributes = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
    set_file_attributes.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    set_file_attributes.restype = wintypes.BOOL
    if not set_file_attributes(str(path), attributes):
        raise ctypes.WinError(ctypes.get_last_error())


def test_ads_on_ntfs(root: Path, guard: PathGuard) -> None:
    base = root / "private-sensitive.txt"
    base.write_bytes(TEXT)
    stream = Path(f"{base}:secret")
    stream.write_bytes(b"synthetic alternate stream")
    assert stream.read_bytes() == b"synthetic alternate stream"
    for suffix in (":secret", "::$DATA"):
        with pytest.raises(PathRejected) as caught:
            guard.open_validated(DIRECTORY_ID, base.name + suffix)
        assert caught.value.code == ErrorCode.ALTERNATE_DATA_STREAM
        assert_safe(caught.value, base.name, str(root))
    report = discover(guard, DIRECTORY_ID)
    assert report.complete
    assert [file.rel_path for file in report.files] == [base.name]


def test_d10_windows_attributes(root: Path, guard: PathGuard) -> None:
    hidden_file = root / "private-sensitive.txt"
    hidden_file.write_bytes(TEXT)
    system_dir = root / "system-parent"
    hidden_dir = root / "hidden-parent"
    for directory in (system_dir, hidden_dir):
        directory.mkdir()
        (directory / "visible.txt").write_bytes(TEXT)
    entries = {
        hidden_file: stat.FILE_ATTRIBUTE_HIDDEN,
        system_dir: stat.FILE_ATTRIBUTE_SYSTEM,
        hidden_dir: stat.FILE_ATTRIBUTE_HIDDEN,
    }
    try:
        for entry, attribute in entries.items():
            set_attributes(entry, attribute)
        report = discover(guard, DIRECTORY_ID)
        assert report.complete
        assert report.entries_examined == 3
        assert report.skipped == (("HIDDEN_OR_SYSTEM", 3),)
        assert not report.files
        for name in (hidden_file.name, "system-parent/visible.txt", "hidden-parent/visible.txt"):
            with pytest.raises(PathRejected) as caught:
                guard.open_validated(DIRECTORY_ID, name)
            assert caught.value.code == ErrorCode.EXCLUDED_NAME
            assert_safe(caught.value, name, str(root))
    finally:
        for entry in entries:
            set_attributes(entry, stat.FILE_ATTRIBUTE_NORMAL)


def create_junction(target: Path, junction: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(target), str(junction))


@pytest.mark.parametrize("inside", [False, True], ids=["outside", "inside"])
def test_junction(root: Path, tmp_path: Path, guard: PathGuard, inside: bool) -> None:
    target = (root if inside else tmp_path) / "target"
    target.mkdir()
    (target / "private-sensitive.txt").write_bytes(TEXT)
    junction = root / "junction"
    create_junction(target, junction)
    try:
        report = discover(guard, DIRECTORY_ID)
        assert report.complete
        assert report.skipped == (("REPARSE_POINT", 1),)
        assert [file.rel_path for file in report.files] == (
            ["target/private-sensitive.txt"] if inside else []
        )
        with pytest.raises(PathRejected) as caught:
            guard.open_validated(DIRECTORY_ID, "junction/private-sensitive.txt")
        assert caught.value.code == ErrorCode.LINK_OR_REPARSE_POINT
        assert_safe(caught.value, "junction/private-sensitive.txt", str(root))
    finally:
        junction.rmdir()


def test_discovery_junction_swap_at_scandir(
    root: Path,
    tmp_path: Path,
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child, outside = root / "sub", tmp_path / "outside"
    child.mkdir()
    outside.mkdir()
    (outside / "OUTSIDE-NAME.txt").write_bytes(TEXT)
    real_scandir = os.scandir

    def scan(path: str | Path):
        if Path(path) == child:
            child.rmdir()
            create_junction(outside, child)
        return real_scandir(path)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(discovery.os, "scandir", scan)
            report = discover(guard, DIRECTORY_ID)
        assert report.files == ()
        assert not report.complete
        assert report.incomplete_reasons == ("DIRECTORY_UNREADABLE",)
        assert report.skipped == (("DIRECTORY_UNREADABLE", 1),)
        assert report.entries_examined == 2
    finally:
        if child.is_junction():
            child.rmdir()


def test_configured_root_can_be_a_junction(
    root: Path,
    tmp_path: Path,
    protected: ProtectedLocations,
) -> None:
    location = tmp_path / "redirected"
    create_junction(root, location)
    try:
        guard = PathGuard({DIRECTORY_ID: location}, protected, IngestionLimits())
        (root / "a.txt").write_bytes(TEXT)
        report = discover(guard, DIRECTORY_ID)
        assert [file.rel_path for file in report.files] == ["a.txt"]
        with guard.open_validated(DIRECTORY_ID, "a.txt") as file:
            assert file.read_all() == TEXT
    finally:
        location.rmdir()


def test_file_symlink(root: Path, tmp_path: Path, guard: PathGuard) -> None:
    target = tmp_path / "external.txt"
    target.write_bytes(TEXT)
    link = root / "private-sensitive.txt"
    try:
        link.symlink_to(target)
    except OSError as error:
        if error.errno == errno.EPERM or error.winerror == 1314:
            pytest.skip("Windows did not grant file symlink privilege")
        raise
    assert discover(guard, DIRECTORY_ID).skipped == (("REPARSE_POINT", 1),)
    with pytest.raises(PathRejected) as caught:
        guard.open_validated(DIRECTORY_ID, link.name)
    assert caught.value.code == ErrorCode.LINK_OR_REPARSE_POINT
    assert_safe(caught.value, link.name, str(root))


def test_real_case_alias_rejected(root: Path, guard: PathGuard) -> None:
    (root / "MiXeD.txt").write_bytes(TEXT)
    with pytest.raises(PathRejected) as caught:
        guard.open_validated(DIRECTORY_ID, "mixed.txt")
    assert caught.value.code == ErrorCode.OUTSIDE_ROOT
    assert_safe(caught.value, "mixed.txt", str(root))


def test_drive_root_and_case_only_protected_overlap(
    root: Path,
    protected: ProtectedLocations,
) -> None:
    cfg = {DIRECTORY_ID: root}
    with pytest.raises(RootRejected) as caught:
        PathGuard({DIRECTORY_ID: Path(root.anchor)}, protected, IngestionLimits())
    assert caught.value.code == ErrorCode.ROOT_REJECTED
    case_variant = root.with_name(root.name.upper()) / "not-created"
    with pytest.raises(RootRejected) as caught:
        PathGuard(
            cfg, ProtectedLocations(case_variant, None, protected.python_prefix), IngestionLimits()
        )
    assert caught.value.code == ErrorCode.ROOT_REJECTED


@pytest.mark.parametrize(
    ("query", "value"),
    [
        ("get_drive_type", _winfs.DRIVE_UNKNOWN),
        ("get_drive_type", _winfs.DRIVE_NO_ROOT_DIR),
        ("get_drive_type", _winfs.DRIVE_REMOTE),
        ("get_drive_type", _winfs.DRIVE_CDROM),
        ("get_drive_type", _winfs.DRIVE_RAMDISK),
        ("get_filesystem", "FAT32"),
        ("get_filesystem", "exFAT"),
        ("get_volume_path", r"D:\mounted\\"),
    ],
)
def test_unsupported_root_volume_mocked(
    root: Path,
    protected: ProtectedLocations,
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    value: int | str,
) -> None:
    monkeypatch.setattr(_winfs, query, lambda path: value)
    with pytest.raises(RootRejected) as caught:
        PathGuard({DIRECTORY_ID: root}, protected, IngestionLimits())
    assert caught.value.code == ErrorCode.ROOT_REJECTED
    assert_safe(caught.value, str(root))


@pytest.mark.parametrize("field", ["st_ino", "st_dev", "st_file_attributes"])
def test_bad_root_metadata_mocked(
    root: Path,
    protected: ProtectedLocations,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    real_stat = os.stat

    def fake(path: str | Path, **kwargs: bool) -> object:
        info = real_stat(path, **kwargs)
        if Path(path) != root:
            return info
        value = stat.FILE_ATTRIBUTE_REPARSE_POINT if field == "st_file_attributes" else 0
        return stat_with_changes(info, **{field: value})

    with monkeypatch.context() as patch:
        patch.setattr(pg.os, "stat", fake)
        with pytest.raises(RootRejected) as caught:
            PathGuard({DIRECTORY_ID: root}, protected, IngestionLimits())
    assert caught.value.code == ErrorCode.ROOT_REJECTED
    assert_safe(caught.value, str(root))


@pytest.mark.parametrize("value", [r"\\server\share\folder", r"\\?\Volume{synthetic}\folder"])
def test_non_dos_canonical_root_mocked(
    root: Path,
    protected: ProtectedLocations,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    realpath = os.path.realpath

    def canonical(path: str | Path, *, strict: bool = False) -> str:
        return value if Path(path) == root else realpath(path, strict=strict)

    monkeypatch.setattr(pg.os.path, "realpath", canonical)
    with pytest.raises(RootRejected) as caught:
        PathGuard({DIRECTORY_ID: root}, protected, IngestionLimits())
    assert caught.value.code == ErrorCode.ROOT_REJECTED
    assert_safe(caught.value, value)


@pytest.mark.parametrize(
    ("query", "value"),
    [
        ("get_drive_type", _winfs.DRIVE_REMOVABLE),
        ("get_drive_type", _winfs.DRIVE_REMOTE),
        ("get_filesystem", "ReFS"),
        ("get_filesystem", "FAT32"),
        ("get_filesystem", None),
    ],
)
def test_root_volume_change_or_api_failure_mocked(
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    value: int | str | None,
) -> None:
    def volume(path: str) -> int | str:
        if value is None:
            raise OSError(OS_MESSAGE)
        return value

    monkeypatch.setattr(_winfs, query, volume)
    with pytest.raises(RootRejected) as caught:
        guard.verify_root(DIRECTORY_ID)
    expected = ErrorCode.ROOT_UNAVAILABLE if value is None else ErrorCode.ROOT_CHANGED
    assert caught.value.code == expected
    assert_safe(caught.value)


@pytest.mark.parametrize("kind", ["failure", "unc", "volume", "unprefixed", "short", "nfc", "case"])
def test_untrusted_final_path_closes_handle_mocked(
    root: Path,
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    nfc = "Hợp đồng.txt"
    name = normalize("NFD", nfc) if kind == "nfc" else "REPORT~1.txt"
    path = root / name
    path.write_bytes(TEXT)
    seen = []

    def final_path(fd: int) -> str:
        seen.append(fd)
        if kind == "failure":
            raise OSError(OS_MESSAGE)
        values = {
            "unc": r"\\?\UNC\server\share\x.txt",
            "volume": r"\\?\Volume{synthetic}\x.txt",
            "unprefixed": str(path),
            "short": "\\\\?\\" + str(root / "Report Long Name.txt"),
            "nfc": "\\\\?\\" + str(root / nfc),
            "case": "\\\\?\\" + str(root / name.lower()),
        }
        return values[kind]

    monkeypatch.setattr(_winfs, "get_final_path", final_path)
    with pytest.raises(PathRejected) as caught:
        guard.open_validated(DIRECTORY_ID, name)
    assert caught.value.code == ErrorCode.OUTSIDE_ROOT
    assert len(seen) == 1
    with pytest.raises(OSError):
        os.fstat(seen[0])
    assert_safe(caught.value, name, str(root))


@pytest.mark.parametrize("attribute", [0x1000, 0x40000, 0x400000, 0x400, 0x2, 0x4, None])
@pytest.mark.parametrize("stage", ["walk", "handle"])
def test_attributes_refused_mocked(
    root: Path,
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    attribute: int | None,
) -> None:
    file = root / "private-sensitive.txt"
    file.write_bytes(TEXT)
    lstat, fstat = os.lstat, os.fstat
    seen = []

    def walk(path: str | Path) -> object:
        info = lstat(path)
        return stat_with_changes(info, st_file_attributes=attribute) if Path(path) == file else info

    def inspect(fd: int) -> object:
        seen.append(fd)
        return stat_with_changes(fstat(fd), st_file_attributes=attribute)

    with monkeypatch.context() as patch:
        if stage == "walk":
            patch.setattr(pg.os, "lstat", walk)
        else:
            patch.setattr(pg.os, "fstat", inspect)
        with pytest.raises(PathRejected) as caught:
            guard.open_validated(DIRECTORY_ID, file.name)
    expected = {
        0x400: ErrorCode.LINK_OR_REPARSE_POINT,
        0x2: ErrorCode.EXCLUDED_NAME,
        0x4: ErrorCode.EXCLUDED_NAME,
        None: ErrorCode.NOT_REGULAR_FILE,
    }
    assert caught.value.code == expected.get(attribute, ErrorCode.CLOUD_PLACEHOLDER)
    if stage == "handle":
        assert len(seen) == 1
        with pytest.raises(OSError):
            fstat(seen[0])
    assert_safe(caught.value, file.name, str(root))


def test_walk_open_junction_swap_hook_mocked(
    root: Path,
    tmp_path: Path,
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory, target = root / "folder", tmp_path / "target"
    directory.mkdir()
    target.mkdir()
    name = "private-sensitive.txt"
    for parent in (directory, target):
        (parent / name).write_bytes(TEXT)
    original_open = os.open
    seen = []

    def swap(path: str, flags: int) -> int:
        assert Path(path) == directory / name
        directory.rename(root / "old")
        create_junction(target, directory)
        fd = original_open(path, flags)
        seen.append(fd)
        return fd

    try:
        with monkeypatch.context() as patch:
            patch.setattr(pg.os, "open", swap)
            with pytest.raises(PathRejected) as caught:
                guard.open_validated(DIRECTORY_ID, f"folder/{name}")
        assert caught.value.code == ErrorCode.OUTSIDE_ROOT
        assert len(seen) == 1
        with pytest.raises(OSError):
            os.fstat(seen[0])
        assert_safe(caught.value, name, str(root))
    finally:
        if directory.is_junction():
            directory.rmdir()
