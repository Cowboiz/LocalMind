import hashlib
import os
import re
import stat
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unicodedata import normalize

import pytest

from localmind.ingestion import (
    ErrorCode,
    FileChanged,
    IngestionError,
    IngestionLimits,
    PathGuard,
    PathRejected,
    ProtectedLocations,
    ResourceLimitExceeded,
    RootRejected,
    UnsupportedFile,
    discover,
)
from localmind.ingestion import path_guard as pg
from tests.unit.ingestion.conftest import DIRECTORY_ID, OS_MESSAGE, TEXT, assert_safe


@pytest.mark.parametrize(
    ("directory_id", "rel_path", "path_key", "path_ref"),
    [
        ("notes", "a/b.txt", "a/b.txt", "p_557caa38b87e0eaf"),
        ("notes", "Tài liệu/ghi chú.txt", "Tài liệu/ghi chú.txt", "p_99e44935db54ea44"),
        (
            "notes",
            normalize("NFD", "Tài liệu/ghi chú.txt"),
            "Tài liệu/ghi chú.txt",
            "p_99e44935db54ea44",
        ),
        ("docs", "Hợp đồng 2026.docx", "Hợp đồng 2026.docx", "p_5afabeac84b5ba92"),
        ("x", "🙂/𝔸.pdf", "🙂/𝔸.pdf", "p_c03b387e03b7b8a8"),
    ],
)
def test_path_identifiers_preserve_existing_hashes(
    directory_id: str, rel_path: str, path_key: str, path_ref: str
) -> None:
    assert pg._path_identifiers(directory_id, rel_path) == (path_key, path_ref)


@pytest.mark.parametrize("rel_path", ["a/\ud800.txt", "a/\udc80.txt"])
def test_surrogate_identity_stable_but_path_rejected_before_io(
    guard: PathGuard, monkeypatch: pytest.MonkeyPatch, rel_path: str
) -> None:
    path_key, path_ref = pg._path_identifiers(DIRECTORY_ID, rel_path)
    assert path_key == rel_path
    digest = hashlib.sha256("\x1f".join((DIRECTORY_ID, rel_path)).encode("utf-8", "surrogatepass"))
    assert path_ref == f"p_{digest.hexdigest()[:16]}"
    assert re.fullmatch(r"p_[0-9a-f]{16}", path_ref)
    assert pg._path_identifiers(DIRECTORY_ID, rel_path) == (path_key, path_ref)

    def unexpected_io(*args: object) -> None:
        pytest.fail("A surrogate path reached filesystem validation")

    with monkeypatch.context() as patch:
        patch.setattr(guard, "verify_root", unexpected_io)
        patch.setattr(os, "open", unexpected_io)
        patch.setattr(os, "lstat", unexpected_io)
        with pytest.raises(PathRejected) as caught:
            guard.open_validated(DIRECTORY_ID, rel_path)
    assert caught.value.code == ErrorCode.INVALID_PATH
    assert_safe(caught.value, rel_path, repr(rel_path))


@pytest.mark.parametrize(
    ("rel_path", "code"),
    [
        ("../../Windows/win.ini", ErrorCode.OUTSIDE_ROOT),
        (r"..\..\Windows\win.ini", ErrorCode.OUTSIDE_ROOT),
        ("..%2f", ErrorCode.OUTSIDE_ROOT),
        ("a/../../x", ErrorCode.OUTSIDE_ROOT),
        ("a/./x", ErrorCode.OUTSIDE_ROOT),
        (r"\\server\share\x", ErrorCode.UNC_OR_DEVICE_PATH),
        ("//server/x", ErrorCode.UNC_OR_DEVICE_PATH),
        (r"\\?\C:\x", ErrorCode.UNC_OR_DEVICE_PATH),
        (r"\\.\PhysicalDrive0", ErrorCode.UNC_OR_DEVICE_PATH),
        (r"\??\C:\x", ErrorCode.UNC_OR_DEVICE_PATH),
        ("a/GLOBALROOT/x", ErrorCode.UNC_OR_DEVICE_PATH),
        (r"C:\Windows\win.ini", ErrorCode.INVALID_PATH),
        (r"D:\Docs2\x", ErrorCode.INVALID_PATH),
        ("C:x", ErrorCode.INVALID_PATH),
        ("/etc/passwd", ErrorCode.INVALID_PATH),
        ("", ErrorCode.INVALID_PATH),
        ("a//x", ErrorCode.INVALID_PATH),
        ("a/", ErrorCode.INVALID_PATH),
        (r"a\b.txt", ErrorCode.INVALID_PATH),
        ("a/\x00b.txt", ErrorCode.INVALID_PATH),
        ("a/\x1fb.txt", ErrorCode.INVALID_PATH),
        ("a/x?.txt", ErrorCode.INVALID_PATH),
        ("a/\ud800.txt", ErrorCode.INVALID_PATH),
        ("x" * 256, ErrorCode.INVALID_PATH),
        ("a/" * 16_384, ErrorCode.INVALID_PATH),
        ("note.txt:secret", ErrorCode.ALTERNATE_DATA_STREAM),
        ("note.txt::$DATA", ErrorCode.ALTERNATE_DATA_STREAM),
        ("CON", ErrorCode.RESERVED_NAME),
        ("nul.txt", ErrorCode.RESERVED_NAME),
        ("COM1.pdf", ErrorCode.RESERVED_NAME),
        ("lpt9.docx", ErrorCode.RESERVED_NAME),
        ("CONIN$", ErrorCode.RESERVED_NAME),
        ("conout$.txt", ErrorCode.RESERVED_NAME),
        ("COM¹.txt", ErrorCode.RESERVED_NAME),
        ("secret.txt.", ErrorCode.INVALID_PATH),
        ("dir /a.txt", ErrorCode.INVALID_PATH),
        (".git/x.txt", ErrorCode.EXCLUDED_NAME),
        (".env.txt", ErrorCode.EXCLUDED_NAME),
        ("~$a.docx", ErrorCode.EXCLUDED_NAME),
        ("x.tmp", ErrorCode.EXCLUDED_NAME),
        ("a/Thumbs.db", ErrorCode.EXCLUDED_NAME),
    ],
)
def test_lexical_rejection_without_filesystem(
    guard: PathGuard,
    rel_path: str,
    code: ErrorCode,
) -> None:
    with pytest.raises(PathRejected) as caught:
        guard.check_relative(DIRECTORY_ID, rel_path)
    assert caught.value.code == code
    assert_safe(caught.value)
    with pytest.raises(PathRejected) as opened:
        # The ID has no root to verify. The lexical exception must come first.
        guard.open_validated("unknown", rel_path)
    assert opened.value.code == code


@pytest.mark.parametrize("name", ["x.pdf", "nested/x.txt", "x.exe", "missing.txt"])
def test_entry_types(root: Path, guard: PathGuard, name: str) -> None:
    (root / "x.pdf").mkdir()
    (root / "nested").write_bytes(TEXT)
    (root / "x.exe").write_bytes(TEXT)
    expected = {
        "x.pdf": ErrorCode.NOT_REGULAR_FILE,
        "nested/x.txt": ErrorCode.NOT_REGULAR_FILE,
        "x.exe": ErrorCode.UNSUPPORTED_TYPE,
        "missing.txt": ErrorCode.NOT_FOUND,
    }[name]
    with pytest.raises((PathRejected, UnsupportedFile)) as caught:
        guard.open_validated(DIRECTORY_ID, name)
    assert caught.value.code == expected
    assert_safe(caught.value, name, str(root))


@pytest.mark.parametrize("inside", [False, True], ids=["outside", "inside"])
def test_hard_link_rejected(tmp_path: Path, root: Path, guard: PathGuard, inside: bool) -> None:
    source = (root if inside else tmp_path) / "source.txt"
    source.write_bytes(TEXT)
    os.link(source, root / "private-sensitive.txt")
    with pytest.raises(PathRejected) as caught:
        guard.open_validated(DIRECTORY_ID, "private-sensitive.txt")
    assert caught.value.code == ErrorCode.HARD_LINK
    assert_safe(caught.value, "private-sensitive.txt", str(root))


def test_success_hashes_bytes_and_closes(root: Path, guard: PathGuard) -> None:
    data = TEXT * 50_000
    name = "ghi chú.TXT"
    (root / name).write_bytes(data)
    with guard.open_validated(DIRECTORY_ID, name) as file:
        fd = file._fd
        assert file.rel_path == file.path_key == name
        assert file.file_type == "txt"
        assert file.path_ref == "p_" + hashlib.sha256(f"notes\x1f{name}".encode()).hexdigest()[:16]
        assert file.read_all() == data
        assert file.source_sha256 == hashlib.sha256(data).hexdigest()
    assert fd is not None
    with pytest.raises(OSError):
        os.fstat(fd)
    with pytest.raises(FileChanged):
        file.read_all()
    file.close()


@pytest.mark.parametrize("field", ["data_dir", "repository_root", "python_prefix"])
@pytest.mark.parametrize("position", ["equal", "inside", "contains"])
def test_protected_overlap(
    root: Path,
    protected: ProtectedLocations,
    field: str,
    position: str,
) -> None:
    paths = {"equal": root, "inside": root.parent, "contains": root / "missing"}
    locations = replace(protected, **{field: paths[position]})
    with pytest.raises(RootRejected) as caught:
        PathGuard({DIRECTORY_ID: root}, locations, IngestionLimits())
    assert caught.value.code == ErrorCode.ROOT_REJECTED
    assert caught.value.directory_id == DIRECTORY_ID
    assert_safe(caught.value, str(root))


def test_protected_nonexistent_sibling_and_no_repository(
    root: Path,
    guard: PathGuard,
    protected: ProtectedLocations,
) -> None:
    assert protected.repository_root is None
    assert not protected.data_dir.exists()
    assert guard.verify_root(DIRECTORY_ID).configured == root


def test_overlapping_roots_and_sibling_prefix(root: Path, protected: ProtectedLocations) -> None:
    child = root / "inner"
    child.mkdir()
    with pytest.raises(RootRejected) as caught:
        PathGuard({DIRECTORY_ID: root, "other": child}, protected, IngestionLimits())
    assert caught.value.code == ErrorCode.ROOT_REJECTED
    sibling = root.with_name(f"{root.name}2")
    sibling.mkdir()
    guard = PathGuard({DIRECTORY_ID: root, "other": sibling}, protected, IngestionLimits())
    with pytest.raises(PathRejected) as outside:
        guard.open_validated(DIRECTORY_ID, str(sibling / "x.txt"))
    assert outside.value.code == ErrorCode.INVALID_PATH


@pytest.mark.parametrize("replace_root", [True, False], ids=["replaced", "deleted"])
def test_root_identity_change(root: Path, guard: PathGuard, replace_root: bool) -> None:
    assert discover(guard, DIRECTORY_ID).complete
    if replace_root:
        root.rename(root.with_name("old"))
        root.mkdir()
    else:
        root.rmdir()
    expected = ErrorCode.ROOT_CHANGED if replace_root else ErrorCode.ROOT_UNAVAILABLE
    for operation in (
        lambda: discover(guard, DIRECTORY_ID),
        lambda: guard.open_validated(DIRECTORY_ID, "a.txt"),
    ):
        with pytest.raises(RootRejected) as caught:
            operation()
        assert not isinstance(caught.value, IngestionError)
        assert caught.value.code == expected
        assert_safe(caught.value, str(root))


def test_non_directory_and_unknown_root(
    root: Path, guard: PathGuard, protected: ProtectedLocations
) -> None:
    file = root / "a.txt"
    file.write_bytes(TEXT)
    for configured in (file, file.with_name("missing")):
        with pytest.raises(RootRejected) as caught:
            PathGuard({DIRECTORY_ID: configured}, protected, IngestionLimits())
        assert caught.value.code == ErrorCode.ROOT_REJECTED
    with pytest.raises(RootRejected) as caught:
        guard.verify_root("unknown")
    assert caught.value.code == ErrorCode.ROOT_UNAVAILABLE


@pytest.mark.parametrize("strict", [True, False])
def test_protected_canonicalization_failure_mocked(
    root: Path,
    protected: ProtectedLocations,
    monkeypatch: pytest.MonkeyPatch,
    strict: bool,
) -> None:
    realpath = os.path.realpath

    def checked(path: str | Path, *, strict: bool = False) -> str:
        if fail_on_strict == strict and Path(path) == protected.data_dir:
            raise PermissionError(OS_MESSAGE)
        return realpath(path, strict=strict)

    fail_on_strict = strict
    monkeypatch.setattr(pg.os.path, "realpath", checked)
    with pytest.raises(RootRejected) as caught:
        PathGuard({DIRECTORY_ID: root}, protected, IngestionLimits())
    assert caught.value.code == ErrorCode.ROOT_REJECTED
    assert_safe(caught.value, str(root))


@pytest.mark.parametrize("where", ["walk", "open", "walk-io", "open-not-found"])
def test_file_os_errors_mocked(
    root: Path,
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    file = root / "private-sensitive.txt"
    file.write_bytes(TEXT)

    def denied(*args: object, **kwargs: object) -> None:
        if where == "walk-io":
            raise OSError(OS_MESSAGE)
        if where == "open-not-found":
            raise FileNotFoundError(OS_MESSAGE)
        raise PermissionError(OS_MESSAGE)

    lstat = os.lstat

    def walk(path: str | Path) -> os.stat_result:
        if Path(path) == file:
            denied()
        return lstat(path)

    if where.startswith("walk"):
        monkeypatch.setattr(pg.os, "lstat", walk)
    else:
        monkeypatch.setattr(pg.os, "open", denied)
    with pytest.raises(PathRejected) as caught:
        guard.open_validated(DIRECTORY_ID, file.name)
    expected = {"walk-io": ErrorCode.NOT_REGULAR_FILE, "open-not-found": ErrorCode.NOT_FOUND}
    assert caught.value.code == expected.get(where, ErrorCode.PERMISSION_DENIED)
    assert_safe(caught.value, file.name, str(root))


def stat_with_changes(info: os.stat_result, **changes: int) -> SimpleNamespace:
    values = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
    return SimpleNamespace(**(values | changes))


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"st_mode": stat.S_IFDIR}, ErrorCode.NOT_REGULAR_FILE),
        ({"st_nlink": 2}, ErrorCode.HARD_LINK),
        ({"st_size": IngestionLimits().max_file_bytes + 1}, ErrorCode.FILE_TOO_LARGE),
        ({"st_ino": 0}, ErrorCode.FILE_CHANGED),
        (None, ErrorCode.PERMISSION_DENIED),
    ],
)
def test_close_on_handle_validation_failure_mocked(
    root: Path,
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, int] | None,
    expected: ErrorCode,
) -> None:
    (root / "private-sensitive.txt").write_bytes(TEXT)
    original_fstat = os.fstat
    fds = []

    def inspect(fd: int) -> SimpleNamespace:
        fds.append(fd)
        if changes is None:
            raise PermissionError(OS_MESSAGE)
        return stat_with_changes(original_fstat(fd), **changes)

    with monkeypatch.context() as patch:
        patch.setattr(pg.os, "fstat", inspect)
        with pytest.raises((PathRejected, ResourceLimitExceeded, FileChanged)) as caught:
            guard.open_validated(DIRECTORY_ID, "private-sensitive.txt")
    assert caught.value.code == expected
    assert_safe(caught.value, "private-sensitive.txt", str(root))
    assert len(fds) == 1
    with pytest.raises(OSError):
        original_fstat(fds[0])


@pytest.mark.parametrize("change", ["grow", "truncate", "identity", "mtime", "size", "io", "stat"])
def test_read_bound_and_handle_cleanup_mocked(
    root: Path,
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    name = "private-sensitive.txt"
    (root / name).write_bytes(TEXT)
    with guard.open_validated(DIRECTORY_ID, name) as file:
        calls = []
        fd = file._fd
        real_read, real_fstat = os.read, os.fstat

        def read(descriptor: int, length: int) -> bytes:
            assert descriptor == fd
            if change == "io":
                raise OSError(OS_MESSAGE)
            if change == "grow":
                result = b"x" * length
            elif change == "truncate":
                result = b""
            else:
                result = real_read(descriptor, length)
            calls.append((length, len(result)))
            return result

        def inspect(descriptor: int) -> os.stat_result | SimpleNamespace:
            assert descriptor == fd
            if change == "stat":
                raise OSError(OS_MESSAGE)
            info = real_fstat(descriptor)
            field = {"identity": "st_ino", "mtime": "st_mtime_ns", "size": "st_size"}.get(change)
            return stat_with_changes(info, **{field: getattr(info, field) + 1}) if field else info

        with monkeypatch.context() as patch:
            patch.setattr(pg.os, "read", read)
            patch.setattr(pg.os, "fstat", inspect)
            with pytest.raises(FileChanged) as caught:
                file.read_all()
        assert_safe(caught.value, name, str(root))
        assert sum(received for _, received in calls) <= file.size + 1
        if change == "grow":
            assert calls == [(file.size + 1, file.size + 1)]
        assert fd is not None
        with pytest.raises(OSError):
            os.fstat(fd)
