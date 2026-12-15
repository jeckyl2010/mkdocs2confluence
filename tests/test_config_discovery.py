"""Tests for config file discovery: properdocs.yml, then mkdocs.yml, then zensical.toml."""

from __future__ import annotations

import argparse
import textwrap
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


def test_no_file_raises_naming_all(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"properdocs\.yml, mkdocs\.yml or zensical\.toml"):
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
    assert "properdocs.yml, mkdocs.yml or zensical.toml" in capsys.readouterr().err


# ── zensical.toml ────────────────────────────────────────────────────────────


def _write_toml(directory: Path, body: str, name: str = "zensical.toml") -> Path:
    (directory / "docs").mkdir(exist_ok=True)
    path = directory / name
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return path


def test_falls_back_to_zensical_toml(tmp_path: Path) -> None:
    expected = _write_toml(tmp_path, '[project]\nsite_name = "Z"\n').resolve()
    assert find_config(tmp_path) == expected


@pytest.mark.parametrize("yaml_name", ["mkdocs.yml", "properdocs.yml"])
def test_yaml_config_wins_over_zensical_toml(tmp_path: Path, yaml_name: str) -> None:
    _write_toml(tmp_path, '[project]\nsite_name = "Z"\n')
    _write(tmp_path, yaml_name)
    assert find_config(tmp_path).name == yaml_name


def test_zensical_toml_reads_project_confluence(tmp_path: Path) -> None:
    cfg = load_config(
        _write_toml(
            tmp_path,
            """\
            [project]
            site_name = "Z"

            [project.confluence]
            base_url = "https://example.atlassian.net"
            email = "user@example.com"
            space_key = "TECH"
            """,
        )
    )
    assert cfg.confluence is not None
    assert cfg.confluence.space_key == "TECH"


def test_zensical_toml_without_project_table_reads_top_level(tmp_path: Path) -> None:
    # Zensical reads the top level when there is no [project] table.
    cfg = load_config(_write_toml(tmp_path, 'site_name = "Top"\n'))
    assert cfg.site_name == "Top"


def test_zensical_toml_without_site_name_names_the_file(tmp_path: Path) -> None:
    path = _write_toml(tmp_path, '[project.extra]\nkey = "value"\n')
    with pytest.raises(ConfigError, match=r"^zensical\.toml: 'site_name'"):
        load_config(path)


def test_zensical_toml_project_not_a_table_raises(tmp_path: Path) -> None:
    path = _write_toml(tmp_path, 'project = "oops"\n')
    with pytest.raises(ConfigError, match=r"^zensical\.toml: 'project' must be a table"):
        load_config(path)


def test_invalid_toml_raises_config_error_naming_the_file(tmp_path: Path) -> None:
    path = _write_toml(tmp_path, "[project\nsite_name = \n")
    with pytest.raises(ConfigError, match=r"^zensical\.toml: invalid TOML"):
        load_config(path)


def test_same_site_in_yaml_and_toml_loads_equal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONFLUENCE_API_TOKEN", raising=False)
    monkeypatch.delenv("MK2CONF_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    yml = tmp_path / "mkdocs.yml"
    (tmp_path / "docs").mkdir()
    yml.write_text(
        textwrap.dedent("""\
            site_name: Same
            docs_dir: docs
            site_url: https://example.github.io/
            repo_url: https://github.com/example/repo
            edit_uri: edit/trunk/docs/
            nav:
              - index.md
              - Guide:
                  - Install: guide/install.md
            extra:
              confluence:
                base_url: https://example.atlassian.net
                email: user@example.com
                space_key: TECH
                parent_page_id: 42
                full_width: false
                admonitions:
                  value-driver: tip
        """),
        encoding="utf-8",
    )
    toml = _write_toml(
        tmp_path,
        """\
        [project]
        site_name = "Same"
        docs_dir = "docs"
        site_url = "https://example.github.io/"
        repo_url = "https://github.com/example/repo"
        edit_uri = "edit/trunk/docs/"
        nav = [
          "index.md",
          { "Guide" = [{ "Install" = "guide/install.md" }] },
        ]

        [project.extra.confluence]
        base_url = "https://example.atlassian.net"
        email = "user@example.com"
        space_key = "TECH"
        parent_page_id = 42
        full_width = false

        [project.extra.confluence.admonitions]
        value-driver = "tip"
        """,
    )
    assert load_config(toml) == load_config(yml)


def test_toml_arithmatex_nested_table_is_detected(tmp_path: Path) -> None:
    # [project.markdown_extensions.pymdownx.arithmatex] parses to nested tables.
    path = _write_toml(
        tmp_path,
        '[project]\nsite_name = "Z"\n'
        '[project.markdown_extensions.admonition]\n'
        '[project.markdown_extensions.pymdownx.arithmatex]\n'
        'generic = true\n'
        'smart_dollar = false\n',
    )
    cfg = load_config(path)
    assert cfg.arithmatex is not None
    assert cfg.arithmatex.smart_dollar is False
