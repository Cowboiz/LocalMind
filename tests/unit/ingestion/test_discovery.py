import os
from dataclasses import replace
from pathlib import Path
from unicodedata import normalize

import pytest

from localmind.ingestion import (
    DiscoveryReport,
    ErrorCode,
    IngestionLimits,
    PathGuard,
    PathRejected,
    ProtectedLocations,
    RootRejected,
    discover,
    discovery,
)
from tests.unit.ingestion.conftest import DIRECTORY_ID, OS_MESSAGE, TEXT, assert_safe
from tests.unit.ingestion.test_path_guard import stat_with_changes


def _write(root: Path, name: str, data: bytes = TEXT) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(1_700_000_000_000_000_000,) * 2)


def _make_guard(root: Path, protected: ProtectedLocations, **limits: int) -> PathGuard:
    return PathGuard({DIRECTORY_ID: root}, protected, replace(IngestionLimits(), **limits))


def _deletions(report: DiscoveryReport, indexed: set[str]) -> set[str]:
    """Simulate the M3 deletion decision for a discovery report."""
    return indexed - {file.path_key for file in report.files} if report.complete else set()


def test_complete_and_deterministic(root: Path, protected: ProtectedLocations) -> None:
    names = [
        "Z.PDF",
        "nested/b.txt",
        "a.DOCX",
        "nested/a.txt",
        "ignore.bin",
        "too-large.pdf",
        "GLOBALROOT",
    ]
    sibling = root.with_name("second")
    for directory, order in ((root, names), (sibling, reversed(names))):
        for name in order:
            _write(directory, name, TEXT * 2 if name == "too-large.pdf" else TEXT)
        (directory / "directory.pdf").mkdir()
        _write(directory, "directory.pdf/inside.txt")

    first = _make_guard(root, protected, max_file_bytes=len(TEXT))
    second = _make_guard(sibling, protected, max_file_bytes=len(TEXT))
    report = discover(first, DIRECTORY_ID)
    assert report == discover(first, DIRECTORY_ID) == discover(second, DIRECTORY_ID)
    assert report.complete
    assert report.incomplete_reasons == ()
    assert report.entries_examined == 10
    assert report.skipped == (
        ("FILE_TOO_LARGE", 1),
        ("INVALID_NAME", 1),
        ("UNSUPPORTED_TYPE", 1),
    )
    assert [(file.rel_path, file.file_type) for file in report.files] == [
        ("Z.PDF", "pdf"),
        ("a.DOCX", "docx"),
        ("directory.pdf/inside.txt", "txt"),
        ("nested/a.txt", "txt"),
        ("nested/b.txt", "txt"),
    ]
    with pytest.raises(PathRejected) as caught:
        first.open_validated(DIRECTORY_ID, "directory.pdf")
    assert caught.value.code == ErrorCode.NOT_REGULAR_FILE


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_vietnamese_exact_spelling(root: Path, guard: PathGuard, form: str) -> None:
    names = ["Tài liệu/ghi chú.txt", "Hợp đồng 2026.docx"]
    for name in names:
        _write(root, normalize(form, name))
    report = discover(guard, DIRECTORY_ID)
    assert report.complete and not report.skipped
    assert [file.path_key for file in report.files] == sorted(names)
    for entry in report.files:
        assert entry.rel_path == normalize(form, entry.path_key)
        assert (entry.rel_path == entry.path_key) == (form == "NFC")
        with guard.open_validated(DIRECTORY_ID, entry.rel_path) as opened:
            assert opened.rel_path == entry.rel_path
            assert opened.path_key == entry.path_key
            assert opened.path_ref == entry.path_ref
            assert opened.read_all() == TEXT


def test_normalized_collision_groups(root: Path, guard: PathGuard) -> None:
    for form in ("NFC", "NFD"):
        for name in ("Hợp đồng.txt", "Tài liệu/ghi chú.txt", "Nested/Hợp đồng.txt"):
            _write(root, normalize(form, name))
    _write(root, "ok.txt")
    report = discover(guard, DIRECTORY_ID)
    assert report.complete
    assert report.skipped == (("NORMALIZED_NAME_COLLISION", 6),)
    assert report.entries_examined == 8
    assert [file.rel_path for file in report.files] == ["ok.txt"]
    with guard.open_validated(DIRECTORY_ID, normalize("NFD", "Hợp đồng.txt")) as opened:
        assert opened.read_all() == TEXT


def test_d10_names_for_discovery_and_open(root: Path, guard: PathGuard) -> None:
    names = [
        ".git/visible.txt",
        ".env.txt",
        "~$a.docx",
        "~scratch.tmp",
        "x.tmp",
        "Thumbs.db",
        "DESKTOP.INI",
        "capture.PARTIAL",
        "data.temp",
        "a.CRDOWNLOAD",
        ".~lock.docx#",
        "$RECYCLE.BIN/visible.txt",
        "System Volume Information/a.txt",
        "parent.TMP/child.txt",
    ]
    for name in names:
        _write(root, name)
    _write(root, "visible.txt")
    report = discover(guard, DIRECTORY_ID)
    assert report.complete
    assert report.entries_examined == len(names) + 1
    assert report.skipped == (("DOT_NAME", 3), ("TEMPORARY", len(names) - 3))
    assert [file.rel_path for file in report.files] == ["visible.txt"]
    for name in names:
        with pytest.raises(PathRejected) as caught:
            guard.open_validated(DIRECTORY_ID, name)
        assert caught.value.code == ErrorCode.EXCLUDED_NAME
        assert_safe(caught.value, name, str(root))


@pytest.mark.parametrize(
    ("limit", "maximum", "reason", "expected_entries"),
    [
        ("max_discovery_entries", 3, "ENTRY_LIMIT", 3),
        ("max_discovery_entries", 4, "ENTRY_LIMIT", 4),
        ("max_discovery_depth", 0, "DEPTH_LIMIT", 4),
        ("max_discovery_files", 1, "FILE_LIMIT", 4),
    ],
)
def test_incomplete_limits(
    root: Path,
    protected: ProtectedLocations,
    limit: str,
    maximum: int,
    reason: str,
    expected_entries: int,
) -> None:
    for name in ("a.txt", "b.txt", ".env.txt", "nested/visible.txt"):
        _write(root, name)
    guard = _make_guard(root, protected, **{limit: maximum})
    report = discover(guard, DIRECTORY_ID)
    assert not report.complete
    assert report.incomplete_reasons == (reason,)
    assert report.entries_examined == expected_entries
    assert len(report.files) <= expected_entries
    assert not _deletions(report, {"gone.txt"})
    assert report.files == tuple(
        sorted(report.files, key=lambda file: (file.path_key, file.rel_path))
    )
    if reason == "DEPTH_LIMIT":
        assert report.skipped == (("DEPTH_LIMIT", 1), ("DOT_NAME", 1))
    if reason == "FILE_LIMIT":
        assert len(report.files) == 1


def test_exact_file_count_is_complete(root: Path, protected: ProtectedLocations) -> None:
    _write(root, "a.txt")
    guard = _make_guard(root, protected, max_discovery_files=1)
    report = discover(guard, DIRECTORY_ID)
    assert report.complete
    assert _deletions(report, {"gone.txt", "a.txt"}) == {"gone.txt"}


def test_entry_budget_closes_without_read_ahead_mocked(
    root: Path,
    protected: ProtectedLocations,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(root, ".env.txt")
    _write(root, "visible.txt")
    guard = _make_guard(root, protected, max_discovery_entries=1)
    real_scandir = os.scandir
    yielded = 0
    closed = False

    class CountingScandir:
        def __enter__(self):
            self.iterator = real_scandir(root)
            return self

        def __iter__(self):
            return self

        def __next__(self):
            nonlocal yielded
            assert yielded < 1
            yielded += 1
            return next(self.iterator)

        def __exit__(self, *args):
            nonlocal closed
            self.iterator.close()
            closed = True

    with monkeypatch.context() as patch:
        patch.setattr(discovery.os, "scandir", lambda path: CountingScandir())
        report = discover(guard, DIRECTORY_ID)
    assert closed
    assert report.entries_examined == yielded == 1
    assert report.incomplete_reasons == ("ENTRY_LIMIT",)


@pytest.mark.parametrize("scope", ["child", "root"])
def test_unreadable_directory_mocked(
    root: Path,
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
) -> None:
    _write(root, "private/a.txt")
    _write(root, "visible.txt")
    real_scandir = os.scandir

    def scan(path: str | Path):
        blocked = root if scope == "root" else root / "private"
        if Path(path) == blocked:
            raise PermissionError(OS_MESSAGE)
        return real_scandir(path)

    with monkeypatch.context() as patch:
        patch.setattr(discovery.os, "scandir", scan)
        if scope == "root":
            with pytest.raises(RootRejected) as caught:
                discover(guard, DIRECTORY_ID)
            assert caught.value.code == ErrorCode.ROOT_UNAVAILABLE
            assert_safe(caught.value, str(root))
        else:
            report = discover(guard, DIRECTORY_ID)
            assert not report.complete
            assert report.skipped == (("DIRECTORY_UNREADABLE", 1),)
            assert report.incomplete_reasons == ("DIRECTORY_UNREADABLE",)
            assert [file.rel_path for file in report.files] == ["visible.txt"]
            assert not _deletions(report, {"gone.txt"})


@pytest.mark.parametrize("entry_limit", [False, True], ids=["full-scan", "entry-limit"])
def test_post_scan_identity_change_discards_directory(
    root: Path,
    protected: ProtectedLocations,
    monkeypatch: pytest.MonkeyPatch,
    entry_limit: bool,
) -> None:
    for name in ("visible.txt", "sub/a.txt", "sub/skip.tmp", "sub/grandchild/b.txt"):
        _write(root, name)
    guard = _make_guard(root, protected, max_discovery_entries=5 if entry_limit else 10)
    real_scandir, real_lstat = os.scandir, os.lstat
    sub_opened = False

    def scan(path: str | Path):
        nonlocal sub_opened
        iterator = real_scandir(path)
        if Path(path) == root / "sub":
            sub_opened = True
        return iterator

    def inspect(path: str | Path):
        metadata = real_lstat(path)
        if sub_opened and Path(path) == root / "sub":
            return stat_with_changes(metadata, st_ino=metadata.st_ino + 1)
        return metadata

    with monkeypatch.context() as patch:
        patch.setattr(discovery.os, "scandir", scan)
        patch.setattr(discovery.os, "lstat", inspect)
        report = discover(guard, DIRECTORY_ID)

    assert not report.complete
    reasons = ("DIRECTORY_UNREADABLE", "ENTRY_LIMIT") if entry_limit else ("DIRECTORY_UNREADABLE",)
    assert report.incomplete_reasons == reasons
    assert report.skipped == (("DIRECTORY_UNREADABLE", 1),)
    assert [file.rel_path for file in report.files] == ["visible.txt"]
    assert report.entries_examined == 5  # Two root entries and three discarded sub entries.


@pytest.mark.parametrize("when", ["before", "after"])
def test_root_verification_failure_propagates_mocked(
    root: Path,
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    _write(root, "visible.txt")
    real_stat = os.stat
    verified = 0

    def inspect(path: Path | str, **kwargs: bool) -> os.stat_result:
        nonlocal verified
        if Path(path) == root:
            verified += 1
            if verified >= (1 if when == "before" else 2):
                raise PermissionError(OS_MESSAGE)
        return real_stat(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", inspect)
        with pytest.raises(RootRejected) as caught:
            discover(guard, DIRECTORY_ID)
        assert caught.value.code == ErrorCode.ROOT_UNAVAILABLE
        assert_safe(caught.value, str(root))
        with pytest.raises(RootRejected) as caught:
            guard.open_validated(DIRECTORY_ID, "visible.txt")
        assert caught.value.code == ErrorCode.ROOT_UNAVAILABLE


@pytest.mark.parametrize("kind", ["file", "directory", "unknown"])
def test_entry_stat_failure_mocked(
    root: Path,
    guard: PathGuard,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    class Entry:
        name = "private-sensitive.txt"

        def stat(self, *, follow_symlinks: bool) -> None:
            assert not follow_symlinks
            raise PermissionError(OS_MESSAGE)

        def is_dir(self, *, follow_symlinks: bool) -> bool:
            assert not follow_symlinks
            if kind == "unknown":
                raise OSError(OS_MESSAGE)
            return kind == "directory"

    class Scan:
        def __enter__(self):
            return iter([Entry()])

        def __exit__(self, *args):
            pass

    with monkeypatch.context() as patch:
        patch.setattr(discovery.os, "scandir", lambda path: Scan())
        report = discover(guard, DIRECTORY_ID)
    assert report.entries_examined == 1
    assert report.complete == (kind == "file")
    reason = "FILE_UNREADABLE" if kind == "file" else "DIRECTORY_UNREADABLE"
    assert report.skipped == ((reason, 1),)
