"""Tests for config file discovery: properdocs.yml first, then mkdocs.yml."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from mkdocs_to_confluence.cli import _config_path, main
from mkdocs_to_confluence.loader.config import ConfigError, find_config, load_config


def _write(directory: Path, name: str, site_name: str = "Test") -> Path:
    (directory / "docs").mkdir(exist_ok=True)
    path = directory / name
    path.write_text(f"site_name: {site_name}\n", encoding="utf-8")
    return path


def test_finds_properdocs_yml(tmp_path: Path) -> None:
    expected = _write(tmp_path, "properdocs.yml").resolve()
    assert find_config(tmp_path) == expected


def test_falls_back_to_mkdocs_yml(tmp_path: Path) -> None:
    expected = _write(tmp_path, "mkdocs.yml").resolve()
    assert find_config(tmp_path) == expected


def test_properdocs_yml_wins_when_both_exist(tmp_path: Path) -> None:
    _write(tmp_path, "mkdocs.yml")
    _write(tmp_path, "properdocs.yml")
    assert find_config(tmp_path).name == "properdocs.yml"


def test_neither_file_raises_naming_both(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"properdocs\.yml or mkdocs\.yml"):
        find_config(tmp_path)


def test_properdocs_yml_loads_like_mkdocs_yml(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, "properdocs.yml", site_name="Proper"))
    assert cfg.site_name == "Proper"
    assert cfg.docs_dir == (tmp_path / "docs").resolve()


def test_errors_name_the_loaded_file(tmp_path: Path) -> None:
    path = tmp_path / "properdocs.yml"
    path.write_text("site_name: ''\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"^properdocs\.yml: 'site_name'"):
        load_config(path)


# ── CLI ──────────────────────────────────────────────────────────────────────


def test_cli_looks_up_properdocs_yml_in_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "mkdocs.yml")
    expected = _write(tmp_path, "properdocs.yml").resolve()
    monkeypatch.chdir(tmp_path)
    assert _config_path(argparse.Namespace(config=None)) == expected


def test_cli_explicit_config_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, "properdocs.yml")
    other = tmp_path / "site"
    other.mkdir()
    explicit = _write(other, "mkdocs.yml")
    monkeypatch.chdir(tmp_path)
    assert _config_path(argparse.Namespace(config=str(explicit))) == explicit.resolve()


def test_cli_without_any_config_exits_with_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(["preview", "--page", "index.md"])
    assert exc.value.code == 1
    assert "properdocs.yml or mkdocs.yml" in capsys.readouterr().err
