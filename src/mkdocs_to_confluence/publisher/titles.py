"""Published Confluence page titles.

Confluence identifies a page by its title within a space, so every place that
looks a page up, links to it or creates it must agree on that title. This
module is the one source of it: the nav title with icon shortcodes resolved,
behind the optional ``title_prefix``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator

from mkdocs_to_confluence.loader.nav import NavNode
from mkdocs_to_confluence.preprocess.icons import strip_icon_shortcodes

# Confluence Cloud rejects page titles longer than this.
TITLE_MAX_LENGTH = 255


def published_title(nav_title: str, prefix: str = "") -> str:
    """Return the Confluence title for a page or folder whose nav title is *nav_title*.

    Icon shortcodes are resolved because nav titles bypass the body
    preprocessor, and raw shortcodes render as ``???`` in Confluence.
    """
    return prefix + strip_icon_shortcodes(nav_title).strip()


def find_section_index(node: NavNode) -> NavNode | None:
    """Return the first direct child whose docs_path ends with 'index.md'."""
    for child in node.children:
        if child.docs_path and child.docs_path.lower().endswith("index.md"):
            return child
    return None


def _published_nodes(nav_nodes: list[NavNode], prefix: str) -> Iterator[tuple[NavNode, str]]:
    """Yield ``(node, published title)`` for every page and folder in the nav.

    A section with an ``index.md`` is published as that page under the
    section's title, so it yields the index page; a section without one is
    published as a folder and yields the section itself.
    """
    for node in nav_nodes:
        if node.is_section:
            index_child = find_section_index(node)
            yield index_child or node, published_title(node.title, prefix)
            yield from _published_nodes([c for c in node.children if c is not index_child], prefix)
        else:
            yield node, published_title(node.title, prefix)


def build_link_map(nav_nodes: list[NavNode], prefix: str = "") -> dict[str, str]:
    """Return a ``{docs_path: published title}`` mapping for every page in the nav.

    Internal links resolve through this map in ``publish``, which passes
    ``title_prefix``, and in ``preview`` and ``pdf``, which pass none.
    A section's ``index.md`` is published as the section's landing page, under
    the section's title, so links to it resolve to that title rather than the
    index page's own nav title.
    """
    return {
        node.docs_path: title
        for node, title in _published_nodes(nav_nodes, prefix)
        if node.docs_path is not None
    }


def title_warnings(
    nav_nodes: list[NavNode], prefix: str = "", changelog_title: str | None = None
) -> list[str]:
    """Return warnings about published titles that Confluence cannot hold apart.

    Two pages with the same final title resolve to the same Confluence page,
    so one overwrites the other; titles over :data:`TITLE_MAX_LENGTH` are
    rejected by Confluence. *changelog_title*, the changelog page's final
    title, is checked alongside the nav titles.
    """
    entries = [
        (f"section '{node.title}'" if node.is_section else str(node.docs_path), title)
        for node, title in _published_nodes(nav_nodes, prefix)
    ]
    if changelog_title is not None:
        entries.append(("the changelog", changelog_title))
    by_title: dict[str, list[str]] = defaultdict(list)
    warnings: list[str] = []
    for origin, title in entries:
        by_title[title].append(origin)
        if len(title) > TITLE_MAX_LENGTH:
            warnings.append(
                f"title of {origin} is {len(title)} characters; "
                f"Confluence allows at most {TITLE_MAX_LENGTH}: '{title[:60]}...'"
            )
    for title, origins in by_title.items():
        if len(origins) > 1:
            warnings.append(
                f"{len(origins)} pages publish as '{title}' and will overwrite each other "
                f"in Confluence: {', '.join(origins)}"
            )
    return warnings
