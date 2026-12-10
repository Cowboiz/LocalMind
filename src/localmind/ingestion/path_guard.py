"""Approved-root verification and handle-based document reads."""

import hashlib
import os
import re
import stat
import string
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from types import TracebackType
from typing import Self
from unicodedata import normalize

from . import _winfs
from .errors import (
    ErrorCode,
    FileChanged,
    PathRejected,
    ResourceLimitExceeded,
    RootRejected,
    UnsupportedFile,
)
from .models import ApprovedRoot, FileType, IngestionLimits, ProtectedLocations, RootIdentity

_ASCII_FOLD = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
_TEMPORARY = (
    "~$*",
    "*.tmp",
    "*.temp",
    "*.partial",
    "*.crdownload",
    ".~lock.*#",
    "thumbs.db",
    "desktop.ini",
    "$recycle.bin",
    "system volume information",
)
_RESERVED = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        "conin$",
        "conout$",
        *(f"{device}{digit}" for device in ("com", "lpt") for digit in "123456789¹²³"),
    }
)
_WIN_PREFIX = "\\\\?\\"
_DOS_DRIVE = re.compile(r"^[A-Za-z]:")
_DOS_ABSOLUTE = re.compile(r"^[A-Za-z]:\\")
_FORBIDDEN_CHARS = re.compile(r'[\x00-\x1f<>"|?*\ud800-\udfff]')
_ENCODED_TRAVERSAL = re.compile(r"^\.\.%(?:2[fF]|5[cC])")
_FILE_TYPES: Mapping[str, FileType] = {".pdf": "pdf", ".docx": "docx", ".txt": "txt"}
_BLOCK_SIZE = 1024 * 1024


def _exclusion(name: str, attributes: int = 0) -> str | None:
    if attributes & _winfs.EXCLUDED_ATTRIBUTES:
        return "HIDDEN_OR_SYSTEM"
    if name.startswith("."):
        return "DOT_NAME"
    folded = name.translate(_ASCII_FOLD)
    if any(fnmatchcase(folded, pattern) for pattern in _TEMPORARY):
        return "TEMPORARY"
    return None


def _lexical_error(rel_path: str) -> ErrorCode | None:
    namespace = rel_path.replace("\\", "/")
    components = namespace.split("/")
    if namespace.startswith(("//", "/??/")) or any(
        component.translate(_ASCII_FOLD) == "globalroot" for component in components
    ):
        return ErrorCode.UNC_OR_DEVICE_PATH
    if not rel_path or namespace.startswith("/") or _DOS_DRIVE.match(rel_path):
        return ErrorCode.INVALID_PATH
    if any(part in (".", "..") or _ENCODED_TRAVERSAL.match(part) for part in components):
        return ErrorCode.OUTSIDE_ROOT
    if ":" in rel_path:
        return ErrorCode.ALTERNATE_DATA_STREAM
    if (
        "\\" in rel_path
        or len(rel_path) > 32_767
        or _FORBIDDEN_CHARS.search(rel_path)
        or any(not part or len(part) > 255 or part.endswith((".", " ")) for part in components)
    ):
        return ErrorCode.INVALID_PATH
    for part in components:
        if part.partition(".")[0].rstrip(" ").translate(_ASCII_FOLD) in _RESERVED:
            return ErrorCode.RESERVED_NAME
        if _exclusion(part):
            return ErrorCode.EXCLUDED_NAME
    return None


def _file_type(name: str) -> FileType | None:
    return _FILE_TYPES.get(os.path.splitext(name)[1].translate(_ASCII_FOLD))


def _path_identifiers(directory_id: str, rel_path: str) -> tuple[str, str]:
    path_key = normalize("NFC", rel_path)
    digest = hashlib.sha256(
        f"{directory_id}\x1f{path_key}".encode("utf-8", "surrogatepass")
    ).hexdigest()
    return path_key, f"p_{digest[:16]}"


def _attributes(metadata: os.stat_result) -> int:
    if sys.platform == "win32":
        attributes = getattr(metadata, "st_file_attributes", None)
        if not isinstance(attributes, int):
            raise OSError("File attributes are unavailable.")
        return attributes
    return 0


def _is_link(metadata: os.stat_result, attributes: int) -> bool:
    return stat.S_ISLNK(metadata.st_mode) or bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _file_identity(metadata: os.stat_result) -> tuple[int, int]:
    return metadata.st_dev, metadata.st_ino


def _file_call[T, **P](
    operation: Callable[P, T],
    *args: P.args,
    **kwargs: P.kwargs,
) -> T:
    try:
        return operation(*args, **kwargs)
    except FileNotFoundError:
        code = ErrorCode.NOT_FOUND
    except PermissionError:
        code = ErrorCode.PERMISSION_DENIED
    except OSError:
        code = ErrorCode.NOT_REGULAR_FILE
    # Raise after leaving the exception handler so neither cause nor context retains OS text.
    raise PathRejected(code) from None


def _root_call[T, **P](
    directory_id: str,
    code: ErrorCode,
    check: str,
    operation: Callable[P, T],
    *args: P.args,
    **kwargs: P.kwargs,
) -> T:
    try:
        return operation(*args, **kwargs)
    except (OSError, ValueError):
        pass
    raise RootRejected(
        code, directory_id, check if code == ErrorCode.ROOT_REJECTED else None
    ) from None


def _dos_path(path: str) -> str | None:
    path = path.removeprefix(_WIN_PREFIX)
    if not _DOS_ABSOLUTE.match(path):
        return None
    below_drive = path[3:]
    if below_drive and any(
        part in ("", ".", "..") or "/" in part or ":" in part for part in below_drive.split("\\")
    ):
        return None
    return path


def _canonical_protected(path: Path) -> str:
    canonical = os.path.realpath(path, strict=False)
    # strict=False tolerates absent directories but can also suppress other errors.
    # Validate the nearest existing ancestor and refuse dangling links or unresolved aliases.
    parent = path
    missing: list[str] = []
    while True:
        try:
            existing = os.path.realpath(parent, strict=True)
        except FileNotFoundError:
            try:
                os.lstat(parent)
            except FileNotFoundError:
                if parent == parent.parent:
                    raise
                missing.append(parent.name)
                parent = parent.parent
                continue
            raise
        break
    if _refusal_parts(canonical) != _refusal_parts(os.path.join(existing, *reversed(missing))):
        raise OSError("Protected location could not be canonicalized.")
    return canonical


def _refusal_parts(path: str) -> tuple[str, ...]:
    if sys.platform == "win32":
        if path.startswith(_WIN_PREFIX + "UNC\\"):
            path = "\\\\" + path[len(_WIN_PREFIX + "UNC\\") :]
        else:
            path = path.removeprefix(_WIN_PREFIX)
    return tuple(normalize("NFC", part).casefold() for part in Path(path).parts)


def _overlap(first: tuple[str, ...], second: tuple[str, ...]) -> bool:
    common = min(len(first), len(second))
    return first[:common] == second[:common]


def _inspect_root(
    directory_id: str,
    configured: Path,
    previous: ApprovedRoot | None = None,
) -> ApprovedRoot:
    unavailable = ErrorCode.ROOT_UNAVAILABLE if previous else ErrorCode.ROOT_REJECTED
    changed = ErrorCode.ROOT_CHANGED if previous else ErrorCode.ROOT_REJECTED

    def reject(check: str) -> RootRejected:
        return RootRejected(changed, directory_id, check if previous is None else None)

    resolved = _root_call(
        directory_id, unavailable, "canonical path", os.path.realpath, configured, strict=True
    )
    canonical = _dos_path(resolved) if sys.platform == "win32" else resolved
    if canonical is None or not os.path.isabs(canonical):
        raise reject("canonical path")
    if previous and canonical != previous.canonical:
        raise reject("canonical path")

    metadata = _root_call(directory_id, unavailable, "directory metadata", os.stat, canonical)
    attributes = _root_call(
        directory_id, unavailable, "directory attributes", _attributes, metadata
    )
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or _is_link(metadata, attributes)
        or attributes & _winfs.CLOUD_ATTRIBUTES
        or not metadata.st_dev
        or not metadata.st_ino
    ):
        raise reject("directory metadata")

    drive_root = Path(canonical).anchor
    if previous is None:
        if canonical == drive_root:
            raise reject("drive root")
        volume = _root_call(
            directory_id, unavailable, "volume path", _winfs.get_volume_path, canonical
        )
        if volume != drive_root:
            raise reject("volume mount")
    drive_type = _root_call(
        directory_id, unavailable, "drive type", _winfs.get_drive_type, drive_root
    )
    if drive_type not in (_winfs.DRIVE_FIXED, _winfs.DRIVE_REMOVABLE):
        raise reject("drive type")
    filesystem = _root_call(
        directory_id, unavailable, "filesystem", _winfs.get_filesystem, drive_root
    )
    allowed = ("NTFS", "ReFS") if sys.platform == "win32" else ("POSIX",)
    if filesystem not in allowed:
        raise reject("filesystem")
    identity = RootIdentity(metadata.st_dev, metadata.st_ino, drive_type, filesystem)
    if previous and identity != previous.identity:
        raise reject("root identity")
    return ApprovedRoot(directory_id, configured, canonical, identity)


def _check_attributes(name: str, metadata: os.stat_result) -> None:
    attributes = _file_call(_attributes, metadata)
    if _is_link(metadata, attributes):
        raise PathRejected(ErrorCode.LINK_OR_REPARSE_POINT)
    if _exclusion(name, attributes):
        raise PathRejected(ErrorCode.EXCLUDED_NAME)
    if attributes & _winfs.CLOUD_ATTRIBUTES:
        raise PathRejected(ErrorCode.CLOUD_PLACEHOLDER)


def _walk(canonical: str, components: list[str]) -> tuple[str, os.stat_result]:
    path = canonical
    for component in components[:-1]:
        path = os.path.join(path, component)
        directory = _file_call(os.lstat, path)
        _check_attributes(component, directory)
        if not stat.S_ISDIR(directory.st_mode):
            raise PathRejected(ErrorCode.NOT_REGULAR_FILE)
    name = components[-1]
    path = os.path.join(path, name)
    metadata = _file_call(os.lstat, path)
    _check_attributes(name, metadata)
    if not stat.S_ISREG(metadata.st_mode):
        raise PathRejected(ErrorCode.NOT_REGULAR_FILE)
    return path, metadata


def _validated_final_path(
    fd: int, path: str, root: str, components: list[str], identity: tuple[int, int]
) -> str:
    try:
        reported = _winfs.get_final_path(fd)
    except (OSError, ValueError):
        reported = None
        failed = True
    else:
        failed = False
    if failed or (sys.platform == "win32" and reported is None):
        raise PathRejected(ErrorCode.OUTSIDE_ROOT) from None
    if reported is None:
        _, repeated = _walk(root, components)
        if _file_identity(repeated) != identity:
            raise FileChanged()
        return path
    if sys.platform == "win32":
        final = _dos_path(reported) if reported.startswith(_WIN_PREFIX) else None
    else:
        final = reported
    # Exact equality to the canonical root plus all checked components is ordinal containment.
    if final != path:
        raise PathRejected(ErrorCode.OUTSIDE_ROOT)
    return final


def _close_fd(fd: int) -> None:
    try:
        os.close(fd)
        return
    except OSError:
        pass
    raise FileChanged() from None


@dataclass(frozen=True, slots=True)
class ValidatedFile:
    """Owns the descriptor whose metadata was validated, until the context exits."""

    directory_id: str
    rel_path: str
    path_key: str
    path_ref: str
    final_path: str
    size: int
    mtime_ns: int
    file_id: tuple[int, int]
    file_type: FileType
    _fd: int | None = field(repr=False, compare=False, hash=False)
    source_sha256: str | None = field(init=False, default=None, compare=False, hash=False)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._fd is not None:
            fd = self._fd
            object.__setattr__(self, "_fd", None)
            _close_fd(fd)

    def read_all(self) -> bytes:
        fd = self._fd
        if fd is None:
            raise FileChanged()
        try:
            digest = hashlib.sha256()
            data = bytearray()
            while len(data) <= self.size:
                block = os.read(fd, min(_BLOCK_SIZE, self.size + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
                digest.update(block)
            after = os.fstat(fd)
            if (
                len(data) == self.size
                and after.st_size == self.size
                and after.st_mtime_ns == self.mtime_ns
                and _file_identity(after) == self.file_id
            ):
                result = bytes(data)
                object.__setattr__(self, "source_sha256", digest.hexdigest())
                return result
        except OSError:
            pass
        except BaseException:
            self.close()
            raise
        self.close()
        raise FileChanged() from None


class PathGuard:
    def __init__(
        self,
        roots: Mapping[str, Path],
        protected: ProtectedLocations,
        limits: IngestionLimits,
    ) -> None:
        self.limits = limits
        self._roots: dict[str, ApprovedRoot] = {}
        locations = (protected.data_dir, protected.repository_root, protected.python_prefix)
        protected_parts: tuple[tuple[str, ...], ...] | None = None
        for directory_id, configured in roots.items():
            if protected_parts is None:
                protected_parts = tuple(
                    _refusal_parts(
                        _root_call(
                            directory_id,
                            ErrorCode.ROOT_REJECTED,
                            "protected location",
                            _canonical_protected,
                            location,
                        )
                    )
                    for location in locations
                    if location is not None
                )
            root = _inspect_root(directory_id, configured)
            parts = _refusal_parts(root.canonical)
            if any(_overlap(parts, location) for location in protected_parts):
                raise RootRejected(ErrorCode.ROOT_REJECTED, directory_id, "protected overlap")
            if any(
                _overlap(parts, _refusal_parts(other.canonical)) for other in self._roots.values()
            ):
                raise RootRejected(ErrorCode.ROOT_REJECTED, directory_id, "approved root overlap")
            self._roots[directory_id] = root

    def verify_root(self, directory_id: str) -> ApprovedRoot:
        root = self._roots.get(directory_id)
        if root is None:
            raise RootRejected(ErrorCode.ROOT_UNAVAILABLE, directory_id)
        return _inspect_root(directory_id, root.configured, root)

    def check_relative(self, directory_id: str, rel_path: str) -> str:
        error = _lexical_error(rel_path)
        if error is not None:
            raise PathRejected(error)
        return rel_path

    def open_validated(self, directory_id: str, rel_path: str) -> ValidatedFile:
        self.check_relative(directory_id, rel_path)
        root = self.verify_root(directory_id)
        components = rel_path.split("/")
        path, walked = _walk(root.canonical, components)
        file_type = _file_type(components[-1])
        if file_type is None:
            raise UnsupportedFile(ErrorCode.UNSUPPORTED_TYPE)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
        fd = _file_call(os.open, path, flags)
        try:
            metadata = _file_call(os.fstat, fd)
            if not stat.S_ISREG(metadata.st_mode):
                raise PathRejected(ErrorCode.NOT_REGULAR_FILE)
            if metadata.st_nlink != 1:
                raise PathRejected(ErrorCode.HARD_LINK)
            if metadata.st_size > self.limits.max_file_bytes:
                raise ResourceLimitExceeded(
                    ErrorCode.FILE_TOO_LARGE,
                    f"The file exceeds the size limit of {self.limits.max_file_bytes} bytes.",
                )
            _check_attributes(components[-1], metadata)
            identity = _file_identity(metadata)
            final = _validated_final_path(fd, path, root.canonical, components, identity)
            if not all(identity) or identity != _file_identity(walked):
                raise FileChanged()
            path_key, path_ref = _path_identifiers(directory_id, rel_path)
            return ValidatedFile(
                directory_id,
                rel_path,
                path_key,
                path_ref,
                final,
                metadata.st_size,
                metadata.st_mtime_ns,
                identity,
                file_type,
                fd,
            )
        except BaseException:
            _close_fd(fd)
            raise
