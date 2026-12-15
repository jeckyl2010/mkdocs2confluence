"""PlantUML diagram rendering transform.

Walks the IR tree, finds :class:`PlantUMLDiagram` nodes, renders each to SVG
via the Kroki rendering service, caches results locally, and returns updated
nodes with ``attachment_name`` set plus a list of SVG paths to upload.

SVG (vector) output is used rather than PNG because PlantUML caps raster output
at ``PLANTUML_LIMIT_SIZE`` pixels (default 4096) per dimension, which causes
large diagrams to fail rendering.  SVG is not subject to that limit, scales
crisply, and is supported by Confluence attachments.

The cache lives at ``~/.cache/mk2conf/plantuml/`` and is keyed by the SHA-256
of the PlantUML source so unchanged diagrams are never re-fetched.

When Kroki is unavailable (network error, HTTP error, timeout, or bad response)
each affected diagram is left unchanged so the emitter falls back to a fenced
code block.  The rest of the pipeline continues unaffected.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from mkdocs_to_confluence.ir.nodes import IRNode, PlantUMLDiagram
from mkdocs_to_confluence.transforms._kroki import (
    DEFAULT_KROKI_URL,
    fetch_svg_cached,
    render_diagrams,
)
from mkdocs_to_confluence.transforms._kroki import (
    warn as _warn,
)

_CACHE_DIR = Path.home() / ".cache" / "mk2conf" / "plantuml"


def _cache_path(source: str) -> Path:
    digest = hashlib.sha256(source.encode()).hexdigest()
    return _CACHE_DIR / f"plantuml_{digest}.svg"


def _render_one(source: str, kroki_url: str, *, quiet: bool = False) -> Path | None:
    """Render a single PlantUML diagram to cache; ``None`` on failure."""
    return fetch_svg_cached(
        source,
        "plantuml",
        kroki_url,
        _cache_path(source),
        label="plantuml diagram",
        fallback="falling back to code block",
        quiet=quiet,
    )


def render_plantuml_diagrams(
    nodes: tuple[IRNode, ...],
    kroki_url: str = DEFAULT_KROKI_URL,
    *,
    quiet: bool = False,
) -> tuple[tuple[IRNode, ...], list[Path]]:
    """Render all :class:`PlantUMLDiagram` nodes to SVG via Kroki.

    Diagrams are rendered concurrently (up to ``_MAX_WORKERS`` threads).
    Returns the updated IR node tuple (with ``attachment_name`` set on each
    successfully rendered diagram) and a list of SVG :class:`Path` objects to
    upload as page attachments.

    Diagrams that fail to render are left unchanged (code-block fallback).
    The pipeline always produces valid output regardless of service availability.
    """
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _warn(f"cannot create plantuml cache dir {_CACHE_DIR}: {exc} — all diagrams will fall back to code blocks")

    def render_fn(source: str, q: bool) -> Path | None:
        return _render_one(source, kroki_url, quiet=q)

    return render_diagrams(nodes, PlantUMLDiagram, render_fn, quiet=quiet)
