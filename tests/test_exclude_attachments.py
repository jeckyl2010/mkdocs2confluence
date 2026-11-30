"""Tests for confluence.exclude_attachments (config, assets transform, compile)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mkdocs_to_confluence.compiler.page import compile_page
from mkdocs_to_confluence.ir.nodes import BoldNode, LinkNode, Paragraph, TextNode
from mkdocs_to_confluence.loader.config import (
    ConfigError,
    ConfluenceConfig,
    MkDocsConfig,
    load_config,
)
from mkdocs_to_confluence.loader.nav import NavNode
from mkdocs_to_confluence.transforms.assets import resolve_local_assets

_BASE = """
confluence:
  base_url: https://example.atlassian.net
  space_key: TECH
  email: user@example.com
  token: tok
"""


def _load(tmp_path: Path, extra: str = "") -> ConfluenceConfig:
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "mkdocs.yml").write_text(f"site_name: Test\n{_BASE}{extra}", encoding="utf-8")
    cfg = load_config(tmp_path / "mkdocs.yml")
    assert cfg.confluence is not None
    return cfg.confluence


# ── config ───────────────────────────────────────────────────────────────────


def test_default_excludes_yaml(tmp_path: Path) -> None:
    assert _load(tmp_path).exclude_attachments == (".yml", ".yaml")


def test_custom_list_normalised(tmp_path: Path) -> None:
    conf = _load(tmp_path, "  exclude_attachments: [yaml, .JSON, ' .sh ']\n")
    assert conf.exclude_attachments == (".yaml", ".json", ".sh")


def test_empty_list_disables_exclusion(tmp_path: Path) -> None:
    assert _load(tmp_path, "  exclude_attachments: []\n").exclude_attachments == ()


@pytest.mark.parametrize("value", ["'.yaml'", "[1]", "['']", "['.']"])
def test_invalid_value_raises(tmp_path: Path, value: str) -> None:
    with pytest.raises(ConfigError, match="exclude_attachments"):
        _load(tmp_path, f"  exclude_attachments: {value}\n")


# ── transform ────────────────────────────────────────────────────────────────


def _docs(tmp_path: Path) -> tuple[Path, Path]:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "pipeline.YAML").write_text("steps: []\n", encoding="utf-8")
    (docs / "report.pdf").write_bytes(b"PDF")
    return docs, docs / "index.md"


def test_excluded_link_unwrapped_to_text_and_not_collected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docs, page = _docs(tmp_path)
    link = LinkNode(href="pipeline.YAML", children=(TextNode("the "), BoldNode((TextNode("pipeline"),))))
    pdf = LinkNode(href="report.pdf", children=(TextNode("report"),))
    nodes = (Paragraph(children=(TextNode("See "), link, TextNode(" and "), pdf)),)

    updated, attachments = resolve_local_assets(
        nodes, page_path=page, docs_dir=docs, exclude_extensions=(".yml", ".yaml")
    )

    assert attachments == [(docs / "report.pdf").resolve()]
    para = updated[0]
    assert isinstance(para, Paragraph)
    assert para.children[:3] == (TextNode("See "), TextNode("the "), BoldNode((TextNode("pipeline"),)))
    assert isinstance(para.children[4], LinkNode)
    assert para.children[4].attachment_name == "report.pdf"
    err = capsys.readouterr().err
    assert "pipeline.YAML" in err and "index.md" in err


def test_no_exclusions_uploads_yaml(tmp_path: Path) -> None:
    docs, page = _docs(tmp_path)
    nodes = (Paragraph(children=(LinkNode(href="pipeline.YAML", children=(TextNode("p"),)),)),)
    _, attachments = resolve_local_assets(nodes, page_path=page, docs_dir=docs)
    assert attachments == [(docs / "pipeline.YAML").resolve()]


# ── compile ──────────────────────────────────────────────────────────────────


def test_compile_page_excludes_yaml_by_default(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "ci.yml").write_text("on: push\n", encoding="utf-8")
    (docs / "index.md").write_text("See [the CI config](ci.yml).\n", encoding="utf-8")
    node = NavNode(title="Index", docs_path="index.md", source_path=docs / "index.md", level=0)
    cfg = MkDocsConfig(
        site_name="T",
        docs_dir=docs,
        repo_url=None,
        edit_uri=None,
        nav=None,
        confluence=ConfluenceConfig(
            base_url="https://x.atlassian.net", space_key="TECH", email="a@b.test", token="t"
        ),
    )

    result = compile_page(node, cfg)

    assert result.attachments == []
    assert "See the CI config." in result.xhtml
    assert "ci.yml" not in result.xhtml
