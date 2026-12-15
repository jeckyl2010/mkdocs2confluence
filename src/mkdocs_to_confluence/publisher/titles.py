"""Published Confluence page titles.

Confluence identifies a page by its title within a space, so every place that
looks a page up, links to it or creates it must agree on that title. This
module is the one source of it: the nav title with icon shortcodes resolved,
behind the optional ``title_prefix``.
"""

from __future__ import annotations

from mkdocs_to_confluence.loader.nav import NavNode
from mkdocs_to_confluence.preprocess.icons import strip_icon_shortcodes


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


def build_link_map(nav_nodes: list[NavNode], prefix: str = "") -> dict[str, str]:
    """Return a ``{docs_path: published title}`` mapping for every page in the nav.

    Internal links resolve through this map in ``publish``, which passes
    ``title_prefix``, and in ``preview`` and ``pdf``, which pass none.
    A section's ``index.md`` is published as the section's landing page, under
    the section's title, so links to it resolve to that title rather than the
    index page's own nav title.
    """
    link_map: dict[str, str] = {}
    for node in nav_nodes:
        if node.is_section:
            index_child = find_section_index(node)
            if index_child is not None and index_child.docs_path is not None:
                link_map[index_child.docs_path] = published_title(node.title, prefix)
            rest = [c for c in node.children if c is not index_child]
            link_map.update(build_link_map(rest, prefix))
        elif node.docs_path is not None:
            link_map[node.docs_path] = published_title(node.title, prefix)
    return link_map

