"""Tests for TeX math (pymdownx.arithmatex): config, emission and Kroki rendering."""

from __future__ import annotations

import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

from mkdocs_to_confluence.compiler.page import compile_page
from mkdocs_to_confluence.emitter.xhtml import emit
from mkdocs_to_confluence.ir.nodes import MathBlock, MathInlineNode, Paragraph, TextNode
from mkdocs_to_confluence.loader.config import ArithmatexConfig, ConfigError, load_config
from mkdocs_to_confluence.loader.nav import NavNode
from mkdocs_to_confluence.transforms.math import (
    block_document,
    inline_document,
    render_math,
)

_FAKE_SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"></svg>'
_CONFLUENCE = (
    "confluence:\n"
    "  base_url: https://example.atlassian.net\n"
    "  email: a@example.com\n"
    "  token: t\n"
    "  space_key: DOC\n"
)


def _write_mkdocs(tmp_path: Path, extra: str = "") -> Path:
    (tmp_path / "docs").mkdir()
    config_file = tmp_path / "mkdocs.yml"
    config_file.write_text(f"site_name: Test\n{extra}", encoding="utf-8")
    return config_file


# ── Loader: markdown_extensions ───────────────────────────────────────────────


def test_no_markdown_extensions_means_no_math(tmp_path: Path) -> None:
    assert load_config(_write_mkdocs(tmp_path)).arithmatex is None


def test_other_extensions_mean_no_math(tmp_path: Path) -> None:
    cfg = load_config(_write_mkdocs(tmp_path, "markdown_extensions:\n  - admonition\n"))
    assert cfg.arithmatex is None


def test_arithmatex_by_name_uses_defaults(tmp_path: Path) -> None:
    cfg = load_config(
        _write_mkdocs(tmp_path, "markdown_extensions:\n  - admonition\n  - pymdownx.arithmatex\n")
    )
    assert cfg.arithmatex == ArithmatexConfig()


def test_arithmatex_with_options(tmp_path: Path) -> None:
    extra = (
        "markdown_extensions:\n"
        "  - pymdownx.arithmatex:\n"
        "      generic: true\n"
        "      smart_dollar: false\n"
    )
    cfg = load_config(_write_mkdocs(tmp_path, extra))
    assert cfg.arithmatex == ArithmatexConfig(smart_dollar=False)


def test_arithmatex_in_mapping_form(tmp_path: Path) -> None:
    extra = "markdown_extensions:\n  pymdownx.arithmatex:\n    generic: true\n"
    assert load_config(_write_mkdocs(tmp_path, extra)).arithmatex == ArithmatexConfig()


def test_arithmatex_with_null_options(tmp_path: Path) -> None:
    extra = "markdown_extensions:\n  - pymdownx.arithmatex:\n"
    assert load_config(_write_mkdocs(tmp_path, extra)).arithmatex == ArithmatexConfig()


# ── Loader: confluence.math ───────────────────────────────────────────────────


def test_math_defaults_to_code(tmp_path: Path) -> None:
    cfg = load_config(_write_mkdocs(tmp_path, _CONFLUENCE))
    assert cfg.confluence is not None and cfg.confluence.math == "code"


def test_math_kroki(tmp_path: Path) -> None:
    cfg = load_config(_write_mkdocs(tmp_path, _CONFLUENCE + "  math: kroki\n"))
    assert cfg.confluence is not None and cfg.confluence.math == "kroki"


def test_math_kroki_without_kroki_server_raises(tmp_path: Path) -> None:
    extra = _CONFLUENCE + "  mermaid_render: none\n  math: kroki\n"
    with pytest.raises(ConfigError, match="needs a Kroki server"):
        load_config(_write_mkdocs(tmp_path, extra))


def test_math_code_with_mermaid_render_none(tmp_path: Path) -> None:
    cfg = load_config(_write_mkdocs(tmp_path, _CONFLUENCE + "  mermaid_render: none\n"))
    assert cfg.confluence is not None and cfg.confluence.math == "code"


def test_math_invalid_value_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="confluence.math"):
        load_config(_write_mkdocs(tmp_path, _CONFLUENCE + "  math: mathjax\n"))


# ── Emitter ───────────────────────────────────────────────────────────────────


def test_emit_inline_math_fallback_is_code_with_source() -> None:
    node = Paragraph(children=(TextNode(text="so "), MathInlineNode(source="a^2", raw="$a^2$")))
    assert emit((node,)) == "<p>so <code>$a^2$</code></p>\n"


def test_emit_block_math_fallback_is_code_block_with_source() -> None:
    raw = "$$\n\\frac{a}{b}\n$$"
    out = emit((MathBlock(source="\n\\frac{a}{b}\n", raw=raw),))
    assert 'ac:name="code"' in out
    assert f"<![CDATA[{raw}]]>" in out


def test_emit_inline_math_image_has_alt_and_no_alignment() -> None:
    node = MathInlineNode(source="a < b", raw="$a < b$", attachment_name="math_1.svg")
    out = emit((Paragraph(children=(node,)),))
    assert out == (
        '<p><ac:image ac:alt="a &lt; b"><ri:attachment ri:filename="math_1.svg"/></ac:image></p>\n'
    )


def test_emit_block_math_image_is_centred() -> None:
    node = MathBlock(source="\nx\n", raw="$$\nx\n$$", attachment_name="math_2.svg")
    out = emit((node,))
    assert out.startswith('<ac:image ac:align="center" ac:alt="x">')
    assert 'ri:filename="math_2.svg"' in out
    assert "code" not in out


# ── LaTeX documents ───────────────────────────────────────────────────────────


def test_block_document_wraps_formula_in_display_math() -> None:
    doc = block_document("\n\\int_0^1 x\\,dx\n")
    assert doc.startswith("\\documentclass[border=2pt,varwidth]{standalone}\n")
    assert "\\usepackage{amsmath}" in doc and "\\usepackage{amssymb}" in doc
    assert "\\[ \\int_0^1 x\\,dx \\]" in doc


def test_block_document_keeps_display_environment_unwrapped() -> None:
    env = "\\begin{align*}\na &= b\n\\end{align*}"
    doc = block_document(env)
    assert f"\\begin{{document}}\n{env}\n\\end{{document}}" in doc
    assert "\\[" not in doc


def test_block_document_wraps_inner_environment() -> None:
    doc = block_document("\\begin{aligned} a &= b \\end{aligned}")
    assert "\\[ \\begin{aligned}" in doc


def test_inline_document_uses_inline_math() -> None:
    doc = inline_document("E = mc^2")
    assert doc.startswith("\\documentclass[border=1pt]{standalone}\n")
    assert "\n$E = mc^2$\n" in doc


# ── render_math ───────────────────────────────────────────────────────────────

_NODES = (
    Paragraph(children=(MathInlineNode(source="a^2", raw="$a^2$"),)),
    MathBlock(source="x", raw="$$x$$"),
)


def test_code_mode_warns_once_per_page(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("mkdocs_to_confluence.transforms._kroki.kroki_post") as post:
        nodes, attachments = render_math(_NODES, mode="code", page_path="guide/a.md")
    post.assert_not_called()
    assert nodes == _NODES and attachments == []
    err = capsys.readouterr().err
    assert err.count("warning") == 1
    assert "2 math formula(s) in guide/a.md" in err


def test_no_math_no_warning(capsys: pytest.CaptureFixture[str]) -> None:
    nodes = (Paragraph(children=(TextNode(text="plain"),)),)
    assert render_math(nodes, mode="code", page_path="a.md") == (nodes, [])
    assert capsys.readouterr().err == ""


def test_kroki_mode_renders_block_and_inline(tmp_path: Path) -> None:
    with (
        patch("mkdocs_to_confluence.transforms.math._CACHE_DIR", tmp_path),
        patch("mkdocs_to_confluence.transforms._kroki.kroki_post", return_value=_FAKE_SVG) as post,
    ):
        nodes, attachments = render_math(_NODES, mode="kroki", page_path="a.md", quiet=True)
    assert post.call_count == 2
    for call in post.call_args_list:
        assert call.args[1] == "tikz" and call.kwargs["fmt"] == "svg"
    documents = sorted(call.args[0] for call in post.call_args_list)
    assert any("$a^2$" in d for d in documents) and any("\\[ x \\]" in d for d in documents)
    inline = nodes[0].children[0]  # type: ignore[attr-defined]
    block = nodes[1]
    assert inline.attachment_name and block.attachment_name  # type: ignore[attr-defined]
    assert len(attachments) == 2 and all(p.suffix == ".svg" for p in attachments)


def test_kroki_mode_renders_each_formula_once(tmp_path: Path) -> None:
    same = (MathBlock(source="x", raw="$$x$$"), MathBlock(source="x", raw="\\[x\\]"))
    with (
        patch("mkdocs_to_confluence.transforms.math._CACHE_DIR", tmp_path),
        patch("mkdocs_to_confluence.transforms._kroki.kroki_post", return_value=_FAKE_SVG) as post,
    ):
        nodes, attachments = render_math(same, mode="kroki", page_path="a.md", quiet=True)
    assert post.call_count == 1 and len(attachments) == 1
    assert all(n.attachment_name for n in nodes)  # type: ignore[attr-defined]


def test_kroki_mode_uses_cache(tmp_path: Path) -> None:
    with (
        patch("mkdocs_to_confluence.transforms.math._CACHE_DIR", tmp_path),
        patch("mkdocs_to_confluence.transforms._kroki.kroki_post", return_value=_FAKE_SVG) as post,
    ):
        render_math(_NODES, mode="kroki", page_path="a.md", quiet=True)
        render_math(_NODES, mode="kroki", page_path="a.md", quiet=True)
    assert post.call_count == 2


def test_kroki_tex_error_falls_back_with_warning_naming_formula(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    error = urllib.error.HTTPError("https://kroki.io/tikz/svg", 400, "Bad Request", {}, None)  # type: ignore[arg-type]
    bad = (MathBlock(source="\\frac{a}{", raw="$$\\frac{a}{$$"),)
    with (
        patch("mkdocs_to_confluence.transforms.math._CACHE_DIR", tmp_path),
        patch("mkdocs_to_confluence.transforms._kroki.kroki_post", side_effect=error) as post,
    ):
        nodes, attachments = render_math(bad, mode="kroki", page_path="a.md", quiet=True)
    assert post.call_count == 1  # a TeX error is not retried
    assert nodes == bad and attachments == []
    err = capsys.readouterr().err
    assert '"\\frac{a}{" in a.md' in err and "HTTP 400" in err
    assert "<![CDATA[$$\\frac{a}{$$]]>" in emit(nodes)


def test_kroki_invalid_response_falls_back(tmp_path: Path) -> None:
    with (
        patch("mkdocs_to_confluence.transforms.math._CACHE_DIR", tmp_path),
        patch("mkdocs_to_confluence.transforms._kroki.kroki_post", return_value=b"nope"),
    ):
        nodes, attachments = render_math(_NODES, mode="kroki", page_path="a.md", quiet=True)
    assert nodes == _NODES and attachments == []


# ── compile_page ──────────────────────────────────────────────────────────────


def _page(tmp_path: Path, extra: str, body: str) -> str:
    cfg = load_config(_write_mkdocs(tmp_path, extra))
    page = tmp_path / "docs" / "index.md"
    page.write_text(body, encoding="utf-8")
    node = NavNode(title="Index", docs_path="index.md", source_path=page, level=0)
    return compile_page(node, cfg, quiet=True).xhtml


def test_compile_page_protects_math_when_arithmatex_enabled(tmp_path: Path) -> None:
    xhtml = _page(
        tmp_path,
        "markdown_extensions:\n  - pymdownx.arithmatex:\n      generic: true\n",
        "Area $a^2$ and *b*.\n\n$$\nx_1 * y_1\n$$\n",
    )
    assert "<code>$a^2$</code>" in xhtml
    assert "<sup>" not in xhtml
    assert "<![CDATA[$$\nx_1 * y_1\n$$]]>" in xhtml


@pytest.mark.parametrize(
    ("body", "formula"),
    [
        ("$$A[1][2]$$\n", "$$A[1][2]$$"),
        ("$$\nA[1][2]\n$$\n", "$$\nA[1][2]\n$$"),
        ("!!! note\n    $$A[1][2]$$\n", "$$A[1][2]$$"),
        ("Inline $A[1][2]$ and [ref][2].\n", "$A[1][2]$"),
    ],
)
def test_compile_page_leaves_reference_links_in_math_alone(
    tmp_path: Path, body: str, formula: str
) -> None:
    """Issue #71: a reference definition must not rewrite a formula's brackets."""
    xhtml = _page(
        tmp_path,
        "markdown_extensions:\n  - pymdownx.arithmatex\n",
        body + "\n[2]: https://example.com\n",
    )
    assert formula in xhtml
    assert "(https://example.com)" not in xhtml
    if "[ref]" in body:  # a reference outside the formula is still expanded
        assert '<a href="https://example.com">ref</a>' in xhtml


def test_compile_page_leaves_reference_links_in_quoted_math_alone(tmp_path: Path) -> None:
    """Issue #71: a formula over blockquote lines is found after the markers are removed."""
    xhtml = _page(
        tmp_path,
        "markdown_extensions:\n  - pymdownx.arithmatex\n",
        "> Sum $A[1][2] % comment\n> b$ and [ref][2]\n\n[2]: https://example.com\n",
    )
    assert "$A[1][2] % comment" in xhtml
    assert '<a href="https://example.com">ref</a>' in xhtml


def test_compile_page_formula_does_not_span_a_heading(tmp_path: Path) -> None:
    """Issue #71: a heading ends at its line, so no formula joins it to the next."""
    xhtml = _page(
        tmp_path,
        "markdown_extensions:\n  - pymdownx.arithmatex\n",
        "# Price $5\nsee [docs][2] and y$ z\n\n[2]: https://example.com\n",
    )
    assert '<a href="https://example.com">docs</a>' in xhtml


def test_compile_page_keeps_line_breaks_in_inline_math(tmp_path: Path) -> None:
    """Issue #72: joining lines must not pull the next line into a % comment."""
    xhtml = _page(
        tmp_path,
        "markdown_extensions:\n  - pymdownx.arithmatex\n",
        "Sum $a % comment\nb + c$ and\nmore.\n",
    )
    assert xhtml == "<p>Sum <code>$a % comment\nb + c$</code> and more.</p>\n"


@pytest.mark.parametrize("marker", ["-", "1."])
def test_compile_page_keeps_line_breaks_in_inline_math_in_list_item(tmp_path: Path, marker: str) -> None:
    """Issue #72: a list item's continuation lines keep the newline inside math."""
    xhtml = _page(
        tmp_path,
        "markdown_extensions:\n  - pymdownx.arithmatex\n",
        f"{marker} Sum $a % c\n  b + c$ and\n  more.\n",
    )
    assert "<code>$a % c\nb + c$</code> and more." in xhtml


def test_compile_page_without_arithmatex_keeps_old_behaviour(tmp_path: Path) -> None:
    xhtml = _page(tmp_path, "", "Price $5 and $10.\n")
    assert xhtml == "<p>Price $5 and $10.</p>\n"


def test_compile_page_math_kroki_attaches_svgs(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    with (
        patch("mkdocs_to_confluence.transforms.math._CACHE_DIR", cache),
        patch("mkdocs_to_confluence.transforms._kroki.kroki_post", return_value=_FAKE_SVG) as post,
    ):
        cfg = load_config(
            _write_mkdocs(
                tmp_path,
                "markdown_extensions:\n  - pymdownx.arithmatex\n"
                + _CONFLUENCE
                + "  mermaid_render: kroki:https://kroki.example\n  math: kroki\n",
            )
        )
        page = tmp_path / "docs" / "index.md"
        page.write_text("Inline $a^2$.\n", encoding="utf-8")
        node = NavNode(title="Index", docs_path="index.md", source_path=page, level=0)
        result = compile_page(node, cfg, quiet=True)
    assert post.call_args.args[2] == "https://kroki.example"
    assert len(result.attachments) == 1
    assert f'ri:filename="{result.attachments[0].name}"' in result.xhtml
