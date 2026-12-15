"""Math rendering transform for pymdownx.arithmatex formulas.

Confluence Cloud has no native TeX support, so math is degraded in one of two
ways, chosen by ``confluence.math``:

* ``code`` (default) — formulas stay as they are and the emitter shows each as
  written: inline math as inline code, block math as a code block.  One
  transpiler warning per page says how many formulas were affected.
* ``kroki`` — each formula is compiled to an SVG attachment.  Kroki has no math
  diagram type, but its ``tikz`` endpoint compiles a standalone LaTeX document,
  and the ``standalone`` class crops the output to the formula.  SVG is used
  because PNG output is a full page.  A formula Kroki cannot render (a TeX
  error returns HTTP 400) falls back to the ``code`` rendering with a warning
  naming the formula.

Rendered SVGs are cached at ``~/.cache/mk2conf/math/``, keyed by the SHA-256 of
the LaTeX document sent, so unchanged formulas are never re-fetched.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path

from mkdocs_to_confluence.ir.nodes import IRNode, MathBlock, MathInlineNode, walk
from mkdocs_to_confluence.transforms._kroki import (
    DEFAULT_KROKI_URL,
    fetch_svg_cached,
    render_diagrams,
)
from mkdocs_to_confluence.transforms._kroki import (
    warn as _warn,
)

_CACHE_DIR = Path.home() / ".cache" / "mk2conf" / "math"

_PREAMBLE = "\\usepackage{amsmath}\n\\usepackage{amssymb}\n"

# amsmath environments that are display math themselves and cannot sit inside
# \[ ... \].  Any other content (including aligned, cases, pmatrix) is wrapped.
_DISPLAY_ENVIRONMENTS = frozenset(
    name + star
    for name in ("equation", "align", "alignat", "flalign", "gather", "multline", "eqnarray")
    for star in ("", "*")
)
_ENVIRONMENT_RE = re.compile(r"\s*\\begin\{(?P<env>[a-z]+\*?)\}.*\\end\{(?P=env)\}\s*", re.DOTALL)

_LABEL_LENGTH = 60


def block_document(source: str) -> str:
    """Return the standalone LaTeX document that renders *source* as display math.

    ``varwidth`` lets the standalone class hold display math and still crop to it.
    """
    m = _ENVIRONMENT_RE.fullmatch(source)
    if m and m.group("env") in _DISPLAY_ENVIRONMENTS:
        body = source.strip()
    else:
        body = f"\\[ {source.strip()} \\]"
    return (
        "\\documentclass[border=2pt,varwidth]{standalone}\n"
        f"{_PREAMBLE}\\begin{{document}}\n{body}\n\\end{{document}}\n"
    )


def inline_document(source: str) -> str:
    """Return the standalone LaTeX document that renders *source* as inline math."""
    return (
        "\\documentclass[border=1pt]{standalone}\n"
        f"{_PREAMBLE}\\begin{{document}}\n${source.strip()}$\n\\end{{document}}\n"
    )


def _label(source: str) -> str:
    """A one-line, length-capped form of *source* for warnings."""
    flat = " ".join(source.split())
    return flat if len(flat) <= _LABEL_LENGTH else flat[: _LABEL_LENGTH - 1] + "…"


def _cache_path(document: str) -> Path:
    digest = hashlib.sha256(document.encode()).hexdigest()
    return _CACHE_DIR / f"math_{digest}.svg"


def render_math(
    nodes: tuple[IRNode, ...],
    *,
    mode: str,
    page_path: str,
    kroki_url: str = DEFAULT_KROKI_URL,
    quiet: bool = False,
) -> tuple[tuple[IRNode, ...], list[Path]]:
    """Render the page's math according to *mode* (``code`` or ``kroki``).

    Returns the updated IR node tuple and the SVG paths to upload as page
    attachments.  In ``code`` mode nothing is rendered and one warning names
    the page when it has math.  In ``kroki`` mode formulas that fail to render
    are left unchanged, so the emitter falls back to the TeX source.
    """
    count = sum(
        1 for top in nodes for n in walk(top) if isinstance(n, (MathBlock, MathInlineNode))
    )
    if count == 0:
        return nodes, []

    if mode != "kroki":
        _warn(
            f"{count} math formula(s) in {page_path} shown as TeX source; "
            "set 'confluence.math: kroki' to render them as images"
        )
        return nodes, []

    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _warn(f"cannot create math cache dir {_CACHE_DIR}: {exc} — all formulas will show as TeX source")

    def render(document_for: Callable[[str], str], source: str, q: bool) -> Path | None:
        document = document_for(source)
        return fetch_svg_cached(
            document,
            "tikz",
            kroki_url,
            _cache_path(document),
            label=f'math "{_label(source)}" in {page_path}',
            fallback="showing TeX source",
            quiet=q,
        )

    nodes, block_attachments = render_diagrams(
        nodes, MathBlock, partial(render, block_document), quiet=quiet
    )
    nodes, inline_attachments = render_diagrams(
        nodes, MathInlineNode, partial(render, inline_document), quiet=quiet
    )
    return nodes, block_attachments + inline_attachments
