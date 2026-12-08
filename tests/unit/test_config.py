from pathlib import Path

import pytest
from pydantic import ValidationError

from localmind.config import Settings, is_loopback_host
from tests.conftest import TEST_TOKEN, make_settings


@pytest.mark.parametrize("host", ["localhost", "LOCALHOST", "127.0.0.1", "127.0.0.2", "::1"])
def test_is_loopback_host_accepts_local(host: str) -> None:
    assert is_loopback_host(host)


@pytest.mark.parametrize("host", ["192.168.1.10", "10.0.0.1", "example.com", "0.0.0.0", ""])
def test_is_loopback_host_rejects_non_local(host: str) -> None:
    assert not is_loopback_host(host)


def test_defaults_are_local() -> None:
    settings = make_settings()
    assert settings.ollama_base_url == "http://127.0.0.1:11434"
    assert settings.approved_dirs == {}
    assert settings.data_dir == Path("data")
    assert settings.ollama_chat_timeout_seconds == 120
    assert settings.history_max_messages == 10
    assert settings.history_max_chars == 12000
    assert settings.max_request_bytes == 262144
    assert settings.api_token.get_secret_value() == ""


@pytest.mark.parametrize("value", [0, -1])
def test_request_size_limit_requires_positive_bytes(value: int) -> None:
    with pytest.raises(ValidationError, match="max_request_bytes"):
        make_settings(max_request_bytes=value)


@pytest.mark.parametrize("token", [" ", "\t\n"])
def test_whitespace_only_api_token_is_rejected(token: str) -> None:
    with pytest.raises(ValidationError, match="LOCALMIND_API_TOKEN.*non-whitespace"):
        make_settings(api_token=token)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ollama_chat_timeout_seconds", 0),
        ("ollama_chat_timeout_seconds", float("inf")),
        ("history_max_messages", 0),
        ("history_max_chars", -1),
    ],
)
def test_chat_setting_bounds(name: str, value: int | float) -> None:
    with pytest.raises(ValidationError, match=name):
        make_settings(**{name: value})


@pytest.mark.parametrize(
    "url", ["http://localhost:11434/", "http://127.0.0.1:11434", "http://[::1]:11434"]
)
def test_loopback_ollama_urls_accepted(url: str) -> None:
    settings = make_settings(ollama_base_url=url)
    assert not settings.ollama_base_url.endswith("/")


def test_remote_ollama_rejected_with_clear_message() -> None:
    with pytest.raises(ValidationError, match="non-local host"):
        make_settings(ollama_base_url="http://192.168.1.10:11434")


def test_remote_ollama_allowed_only_with_explicit_flag() -> None:
    settings = make_settings(ollama_base_url="http://gpu-box:11434", allow_remote_ollama=True)
    assert settings.ollama_base_url == "http://gpu-box:11434"


@pytest.mark.parametrize("url", ["ftp://127.0.0.1", "127.0.0.1:11434", "http://"])
def test_malformed_ollama_url_rejected(url: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(ollama_base_url=url)


def test_valid_approved_dirs(tmp_path: Path) -> None:
    settings = make_settings(
        approved_dirs={"notes": tmp_path, "work_specs-2": tmp_path}, api_token=TEST_TOKEN
    )
    assert settings.approved_dirs["notes"] == tmp_path


def test_relative_approved_dir_rejected() -> None:
    with pytest.raises(ValidationError, match="absolute"):
        make_settings(approved_dirs={"notes": Path("docs")})


@pytest.mark.parametrize("raw", [r"\\server\share\docs", "//server/share/docs"])
def test_network_approved_dir_rejected(raw: str) -> None:
    with pytest.raises(ValidationError, match="network"):
        make_settings(approved_dirs={"notes": Path(raw)})


@pytest.mark.parametrize("dir_id", ["Notes", "my notes", "../x", "", "-x"])
def test_invalid_directory_id_rejected(dir_id: str, tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="directory id"):
        make_settings(approved_dirs={dir_id: tmp_path})


def test_missing_approved_dirs_reported(tmp_path: Path) -> None:
    missing = tmp_path / "unplugged"
    settings = make_settings(approved_dirs={"ok": tmp_path, "gone": missing}, api_token=TEST_TOKEN)
    assert settings.missing_approved_dirs() == {"gone": missing}


def test_reads_environment_variables(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    unicode_dir = tmp_path / "Tài liệu"
    unicode_dir.mkdir()
    monkeypatch.setenv("LOCALMIND_APPROVED_DIRS", '{"notes": "' + unicode_dir.as_posix() + '"}')
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost:11500")
    monkeypatch.setenv("LOCALMIND_CHAT_MODEL", "llama3.1:8b")
    monkeypatch.setenv("LOCALMIND_MAX_REQUEST_BYTES", "4096")
    monkeypatch.setenv("LOCALMIND_API_TOKEN", TEST_TOKEN)

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.approved_dirs["notes"] == unicode_dir
    assert settings.ollama_base_url == "http://localhost:11500"
    assert settings.chat_model == "llama3.1:8b"
    assert settings.max_request_bytes == 4096


def test_remote_ollama_from_environment_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://203.0.113.5:11434")
    with pytest.raises(ValidationError, match="LOCALMIND_ALLOW_REMOTE_OLLAMA"):
        Settings(_env_file=None)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    ("name", "default", "configured"),
    [
        ("chunk_size", 1000, 4000),
        ("chunk_overlap", 150, 0),
        ("max_file_mb", 50, 200),
        ("max_pdf_pages", 2000, 1),
        ("max_discovery_files", 20000, 1),
    ],
)
def test_ingestion_defaults_and_environment(
    name: str, default: int, configured: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert getattr(make_settings(), name) == default
    monkeypatch.setenv(f"LOCALMIND_{name.upper()}", str(configured))
    assert getattr(make_settings(), name) == configured


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("chunk_size", 199),
        ("chunk_size", 4001),
        ("chunk_overlap", -1),
        ("max_file_mb", 0),
        ("max_file_mb", 201),
        ("max_pdf_pages", 0),
        ("max_discovery_files", 0),
    ],
)
def test_ingestion_setting_bounds(name: str, value: int) -> None:
    with pytest.raises(ValidationError, match=name):
        make_settings(**({"chunk_overlap": 0} | {name: value}))


def test_ingestion_overlap_is_relative_to_chunk_size() -> None:
    assert make_settings(chunk_size=200, chunk_overlap=50, max_file_mb=1).chunk_overlap == 50
    with pytest.raises(ValidationError, match="LOCALMIND_CHUNK_OVERLAP"):
        make_settings(chunk_size=200, chunk_overlap=51)


@pytest.mark.parametrize("checkout", [True, False])
def test_build_protected_locations_mocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkout: bool,
) -> None:
    import sys

    import localmind
    from localmind.config import build_protected_locations

    package = tmp_path / "src" / "localmind" / "__init__.py"
    package.parent.mkdir(parents=True)
    package.touch()
    if checkout:
        (tmp_path / "pyproject.toml").touch()
    monkeypatch.setattr(localmind, "__file__", str(package))
    monkeypatch.chdir(tmp_path)
    protected = build_protected_locations(make_settings(data_dir=Path("missing")))
    assert protected.data_dir == tmp_path / "missing"
    assert protected.repository_root == (tmp_path if checkout else None)
    assert protected.python_prefix == Path(sys.prefix)
