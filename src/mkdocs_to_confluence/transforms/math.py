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
import time
import urllib.error
from pathlib import Path

from mkdocs_to_confluence.ir.nodes import IRNode, MathBlock, MathInlineNode, walk
from mkdocs_to_confluence.transforms._kroki import (
    _CACHE_LOCK,
    _RETRY_ATTEMPTS,
    _RETRY_BACKOFF,
    _RETRYABLE_HTTP,
    DEFAULT_KROKI_URL,
    kroki_post,
    looks_like_svg,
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


def _render_one(document: str, label: str, kroki_url: str, *, quiet: bool = False) -> Path | None:
    """Render one LaTeX *document* to an SVG in the cache.

    Returns the cache :class:`Path` on success, ``None`` on failure.  Transient
    HTTP errors (429, 5xx) and network blips are retried up to
    ``_RETRY_ATTEMPTS`` times with exponential backoff; a TeX error (HTTP 400)
    is not.  *label* names the formula in progress output and warnings.
    """
    path = _cache_path(document)
    if path.exists():
        if not quiet:
            print(f"        rendering  math {label} (cached)")
        return path

    fallback = "showing TeX source"
    last_exc: Exception | None = None
    for attempt in range(_RETRY_ATTEMPTS):
        if attempt > 0:
            delay = _RETRY_BACKOFF * (2 ** (attempt - 1))
            _warn(f"math {label}: retrying in {delay:.0f}s (attempt {attempt + 1}/{_RETRY_ATTEMPTS})")
            time.sleep(delay)
        try:
            if not quiet:
                print(f"        rendering  math {label} via Kroki ({kroki_url})")
            svg = kroki_post(document, "tikz", kroki_url, fmt="svg")
            if not looks_like_svg(svg):
                raise ValueError(f"Kroki returned {len(svg)} bytes (expected a valid SVG)")
            with _CACHE_LOCK:
                path.write_bytes(svg)
            return path
        except urllib.error.HTTPError as exc:
            if exc.code in _RETRYABLE_HTTP:
                last_exc = exc
                continue
            _warn(f"math {label}: Kroki returned HTTP {exc.code} {exc.reason} — {fallback}")
            return None
        except (urllib.error.URLError, OSError) as exc:
            last_exc = exc
            continue
        except ValueError as exc:
            _warn(f"math {label}: {exc} — {fallback}")
            return None

    _warn(f"math {label}: failed after {_RETRY_ATTEMPTS} attempts ({last_exc}) — {fallback}")
    return None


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

    def render_block(source: str, q: bool) -> Path | None:
        label = f'"{_label(source)}" in {page_path}'
        return _render_one(block_document(source), label, kroki_url, quiet=q)

    def render_inline(source: str, q: bool) -> Path | None:
        label = f'"{_label(source)}" in {page_path}'
        return _render_one(inline_document(source), label, kroki_url, quiet=q)

    nodes, block_attachments = render_diagrams(nodes, MathBlock, render_block, quiet=quiet)
    nodes, inline_attachments = render_diagrams(nodes, MathInlineNode, render_inline, quiet=quiet)
    return nodes, block_attachments + inline_attachments
