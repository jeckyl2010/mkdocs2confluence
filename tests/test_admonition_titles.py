"""Tests for the admonition-title link degradation transform."""

from __future__ import annotations

from pathlib import Path

import pytest

from mkdocs_to_confluence.compiler.page import compile_page
from mkdocs_to_confluence.ir.nodes import Admonition, Section, TextNode
from mkdocs_to_confluence.loader.config import load_config
from mkdocs_to_confluence.loader.nav import NavNode
from mkdocs_to_confluence.transforms.admonition_titles import (
    strip_links_in_admonition_titles,
)


def _adm(title: str | None) -> Admonition:
    return Admonition(kind="warning", title=title, children=())


def test_link_in_title_stripped_to_text() -> None:
    nodes = (_adm("Conflict - see [Hello](foobar.md#hello)"),)
    out = strip_links_in_admonition_titles(nodes, "index.md")
    assert out[0].title == "Conflict - see Hello"


def test_warning_emitted_with_page_and_title(capsys) -> None:
    nodes = (_adm("see [Hello](foobar.md#hello)"),)
    strip_links_in_admonition_titles(nodes, "guide/index.md")
    err = capsys.readouterr().err
    assert "warning" in err
    assert "guide/index.md" in err
    assert "see [Hello](foobar.md#hello)" in err


def test_title_without_link_unchanged_and_no_warning(capsys) -> None:
    nodes = (_adm("Just a plain title"),)
    out = strip_links_in_admonition_titles(nodes, "index.md")
    assert out[0].title == "Just a plain title"
    assert capsys.readouterr().err == ""


def test_none_title_is_safe(capsys) -> None:
    nodes = (_adm(None),)
    out = strip_links_in_admonition_titles(nodes, "index.md")
    assert out[0].title is None
    assert capsys.readouterr().err == ""


def test_multiple_links_all_stripped() -> None:
    nodes = (_adm("[A](a.md) and [B](b.md#x)"),)
    out = strip_links_in_admonition_titles(nodes, "index.md")
    assert out[0].title == "A and B"


def test_nested_admonition_in_section_processed() -> None:
    inner = _adm("see [Hello](foobar.md#hello)")
    section = Section(level=2, anchor="s", title=(TextNode("S"),), children=(inner,))
    out = strip_links_in_admonition_titles((section,), "index.md")
    nested = out[0].children[0]
    assert isinstance(nested, Admonition)
    assert nested.title == "see Hello"


def test_image_in_title_not_mangled() -> None:
    nodes = (_adm("look ![alt](img.png)"),)
    out = strip_links_in_admonition_titles(nodes, "index.md")
    assert out[0].title == "look ![alt](img.png)"


@pytest.mark.parametrize(
    ("title", "expected", "warns"),
    [
        ("\\[x\\]\\(y\\)", "[x](y)", False),
        ("`[x](y)` code", "[x](y) code", False),
        ("keep \\d", "keep \\d", False),
        ("C:\\\\[x](y)", "C:\\x", True),
        ("see [x](y)", "see x", True),
    ],
)
def test_compile_page_keeps_literal_link_syntax_in_title(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], title: str, expected: str, warns: bool
) -> None:
    """Issue #73: escaped brackets or a code span are literal text, not a link."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "mkdocs.yml").write_text("site_name: Test\n", encoding="utf-8")
    page = tmp_path / "docs" / "index.md"
    page.write_text(f'!!! note "{title}"\n    Body.\n', encoding="utf-8")
    node = NavNode(title="Index", docs_path="index.md", source_path=page, level=0)
    xhtml = compile_page(node, load_config(tmp_path / "mkdocs.yml"), quiet=True).xhtml
    assert f'<ac:parameter ac:name="title">{expected}</ac:parameter>' in xhtml
    assert ("link in admonition title" in capsys.readouterr().err) == warns


class TestCustomAdmonitionKinds:
    """`confluence.admonitions` config, then built-ins, then a `success` default."""

    def _macro(self, src: str, aliases: dict[str, str] | None = None) -> str:
        import re

        from mkdocs_to_confluence.emitter.xhtml import EmitOptions, emit
        from mkdocs_to_confluence.parser import parse
        out = emit(parse(src), EmitOptions(admonition_aliases=aliases or {}))
        m = re.search(r'ac:name="(\w+)"', out)
        return m.group(1) if m else ""

    def test_hyphenated_kind_parses_as_an_admonition(self) -> None:
        """`!!! value-driver` must not fall through to a paragraph."""
        assert self._macro('!!! value-driver\n\n    Body.\n') != ""

    def test_unknown_kind_defaults_to_success(self) -> None:
        assert self._macro('!!! value-driver\n\n    Body.\n') == "tip"  # success -> tip

    def test_builtin_kind_is_unaffected(self) -> None:
        assert self._macro('!!! note\n\n    Body.\n') == "info"
        assert self._macro('!!! warning\n\n    Body.\n') == "warning"

    def test_config_alias_wins_over_the_default(self) -> None:
        assert self._macro('!!! value-driver\n\n    Body.\n', {"value-driver": "warning"}) == "warning"

    def test_config_alias_can_target_a_danger_panel(self) -> None:
        assert self._macro('!!! risk\n\n    Body.\n', {"risk": "danger"}) == "panel"

    def test_config_alias_can_override_a_builtin(self) -> None:
        assert self._macro('!!! note\n\n    Body.\n', {"note": "warning"}) == "warning"

    def test_title_keeps_the_authors_kind_not_the_alias(self) -> None:
        from mkdocs_to_confluence.emitter.xhtml import EmitOptions, emit
        from mkdocs_to_confluence.parser import parse
        options = EmitOptions(admonition_aliases={"value-driver": "warning"})
        assert "Value-driver" in emit(parse('!!! value-driver\n\n    Body.\n'), options)

    def test_unknown_alias_target_warns_and_degrades(self, capsys) -> None:  # type: ignore[no-untyped-def]
        from mkdocs_to_confluence.emitter.xhtml import warn_unknown_admonition_kinds
        warn_unknown_admonition_kinds({"oops": "nonsense"})
        assert "unknown admonition kind" in capsys.readouterr().err
        assert self._macro('!!! oops\n\n    Body.\n', {"oops": "nonsense"}) == "tip"
