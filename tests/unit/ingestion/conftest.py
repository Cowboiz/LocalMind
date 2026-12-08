import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from localmind.ingestion import IngestionLimits, PathGuard, ProtectedLocations

DIRECTORY_ID = "notes"
TEXT = b"synthetic fixture content"
OS_MESSAGE = "synthetic native error with private-sensitive.txt"


@pytest.fixture(autouse=True)
def private_diagnostics(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    caplog.set_level(logging.DEBUG)
    yield
    for record in caplog.records:
        for private in (
            str(tmp_path),
            tmp_path.as_posix(),
            TEXT.decode(),
            OS_MESSAGE,
            "private-sensitive.txt",
        ):
            assert private not in caplog.handler.format(record)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    directory = tmp_path / "approved"
    directory.mkdir()
    return directory


@pytest.fixture
def protected(tmp_path: Path) -> ProtectedLocations:
    return ProtectedLocations(tmp_path / "data", None, tmp_path / "venv")


@pytest.fixture
def guard(root: Path, protected: ProtectedLocations) -> PathGuard:
    return PathGuard({DIRECTORY_ID: root}, protected, IngestionLimits())


def assert_safe(error: BaseException, *private: str) -> None:
    assert error.__cause__ is None
    assert error.__context__ is None
    for output in (str(error), repr(error)):
        for forbidden in (OS_MESSAGE, TEXT.decode(), *filter(None, private)):
            assert forbidden not in output
