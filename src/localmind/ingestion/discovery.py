"""Bounded, deterministic enumeration of document candidates."""

import os
import stat
from collections import Counter
from itertools import groupby
from unicodedata import normalize

from .errors import ErrorCode, RootRejected
from .models import DiscoveredFile, DiscoveryReport
from .path_guard import (
    PathGuard,
    _attributes,
    _exclusion,
    _file_identity,
    _file_type,
    _is_link,
    _lexical_error,
    _path_identifiers,
)


def _entry_sort_key(entry: os.DirEntry[str]) -> tuple[str, str]:
    return normalize("NFC", entry.name), entry.name


def _possibly_directory(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        # Completeness cannot be established if the entry's type is unknown.
        return True


def _directory_identity(path: str) -> tuple[int, int]:
    metadata = os.lstat(path)
    identity = _file_identity(metadata)
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or _is_link(metadata, _attributes(metadata))
        or not all(identity)
    ):
        raise OSError("Directory identity is unavailable.")
    return identity


def _checked_directory(root: str, directory: str, identity: tuple[int, int]) -> str:
    *ancestors, name = directory.split("/")
    path = root
    for component in ancestors:
        path = os.path.join(path, component)
        _directory_identity(path)
    path = os.path.join(path, name)
    if _directory_identity(path) != identity:
        raise OSError("Directory identity changed.")
    return path


def discover(guard: PathGuard, directory_id: str) -> DiscoveryReport:
    root = guard.verify_root(directory_id)
    limits = guard.limits
    files: list[DiscoveredFile] = []
    skipped: Counter[str] = Counter()
    incomplete: set[str] = set()
    stack: list[tuple[str, int, tuple[int, int] | None]] = [("", 0, None)]
    examined = 0
    while stack:
        directory, depth, identity = stack.pop()
        entries: list[os.DirEntry[str]] = []
        try:
            path = root.canonical
            if identity is not None:
                path = _checked_directory(path, directory, identity)
            with os.scandir(path) as iterator:
                if examined >= limits.max_discovery_entries:
                    incomplete.add("ENTRY_LIMIT")
                else:
                    for entry in iterator:
                        examined += 1
                        entries.append(entry)
                        if examined >= limits.max_discovery_entries:
                            incomplete.add("ENTRY_LIMIT")
                            break
        except OSError:
            if directory:
                skipped["DIRECTORY_UNREADABLE"] += 1
                incomplete.add("DIRECTORY_UNREADABLE")
                if "ENTRY_LIMIT" in incomplete:
                    break
                continue
            root_unreadable = True
        else:
            root_unreadable = False
        if root_unreadable:
            raise RootRejected(ErrorCode.ROOT_UNAVAILABLE, directory_id) from None

        children: list[tuple[str, int, tuple[int, int]]] = []
        directory_files: list[DiscoveredFile] = []
        directory_skipped: Counter[str] = Counter()
        directory_incomplete: set[str] = set()
        entries.sort(key=_entry_sort_key)
        for _, matches in groupby(entries, key=lambda entry: normalize("NFC", entry.name)):
            group = list(matches)
            if len(group) > 1:
                directory_skipped["NORMALIZED_NAME_COLLISION"] += len(group)
                continue
            entry = group[0]
            rel_path = f"{directory}/{entry.name}" if directory else entry.name
            try:
                metadata = entry.stat(follow_symlinks=False)
                attributes = _attributes(metadata)
            except OSError:
                if _possibly_directory(entry):
                    directory_skipped["DIRECTORY_UNREADABLE"] += 1
                    directory_incomplete.add("DIRECTORY_UNREADABLE")
                else:
                    directory_skipped["FILE_UNREADABLE"] += 1
                continue
            if _is_link(metadata, attributes):
                directory_skipped["REPARSE_POINT"] += 1
                continue
            exclusion = _exclusion(entry.name, attributes)
            if exclusion:
                directory_skipped[exclusion] += 1
                continue
            if _lexical_error(rel_path) is not None:
                directory_skipped["INVALID_NAME"] += 1
                continue
            if stat.S_ISDIR(metadata.st_mode):
                if depth >= limits.max_discovery_depth:
                    directory_skipped["DEPTH_LIMIT"] += 1
                    directory_incomplete.add("DEPTH_LIMIT")
                else:
                    try:
                        child_identity = _directory_identity(os.path.join(path, entry.name))
                    except OSError:
                        directory_skipped["DIRECTORY_UNREADABLE"] += 1
                        directory_incomplete.add("DIRECTORY_UNREADABLE")
                    else:
                        children.append((rel_path, depth + 1, child_identity))
                continue
            if not stat.S_ISREG(metadata.st_mode):
                directory_skipped["NOT_REGULAR_FILE"] += 1
                continue
            file_type = _file_type(entry.name)
            if file_type is None:
                directory_skipped["UNSUPPORTED_TYPE"] += 1
                continue
            if metadata.st_size > limits.max_file_bytes:
                directory_skipped["FILE_TOO_LARGE"] += 1
                continue
            if len(files) + len(directory_files) >= limits.max_discovery_files:
                directory_incomplete.add("FILE_LIMIT")
                break
            path_key, path_ref = _path_identifiers(directory_id, rel_path)
            directory_files.append(
                DiscoveredFile(
                    directory_id,
                    rel_path,
                    path_key,
                    path_ref,
                    file_type,
                    metadata.st_size,
                    metadata.st_mtime_ns,
                )
            )
        # Entry metadata is also path-based on some filesystems, so validate after staging it.
        if identity is not None:
            try:
                _checked_directory(root.canonical, directory, identity)
            except OSError:
                skipped["DIRECTORY_UNREADABLE"] += 1
                incomplete.add("DIRECTORY_UNREADABLE")
                if "ENTRY_LIMIT" in incomplete:
                    break
                continue
        files.extend(directory_files)
        skipped.update(directory_skipped)
        incomplete.update(directory_incomplete)
        if "ENTRY_LIMIT" in incomplete or "FILE_LIMIT" in incomplete:
            break
        stack.extend(reversed(children))

    guard.verify_root(directory_id)
    files.sort(key=lambda file: (file.path_key, file.rel_path))
    return DiscoveryReport(
        directory_id,
        not incomplete,
        tuple(sorted(incomplete)),
        tuple(files),
        tuple(sorted(skipped.items())),
        examined,
    )
