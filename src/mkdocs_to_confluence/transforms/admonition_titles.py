"""Degrade Markdown links inside admonition titles.

A Confluence macro title is an ``<ac:parameter>`` and holds plain text only —
it cannot contain ``<ac:link>`` or any markup. A Markdown link written in an
admonition title therefore cannot render. This transform replaces each inline
link ``[text](target)`` in an ``Admonition`` title with its ``text`` and warns
to stderr so the author can adjust the source.

Images (``![alt](src)``) are deliberately left untouched (negative lookbehind on
``!``). Reference-style links and autolinks are out of scope.

The parser keeps a backslash in front of each ``\\ [ ] ( )`` that is literal text
(an escape, a code span or math), so ``\\[x\\](y)`` is not a link; this
transform removes those backslashes once links are gone.
"""

from __future__ import annotations

import dataclasses
import re

from mkdocs_to_confluence.ir.nodes import Admonition, IRNode, walk
from mkdocs_to_confluence.ir.treeutil import replace_nodes
from mkdocs_to_confluence.transforms._kroki import warn as _warn

# A literal character the parser escaped, or an inline Markdown link [text](target)
# that is not an image (no leading '!').
_LINK_RE = re.compile(
    r"\\[\\\[\]()]|(?<!!)\[((?:\\[\\\[\]()]|[^\]\\])+)\]\(((?:\\[\\\[\]()]|[^)\\])+)\)"
)
_ESCAPE_RE = re.compile(r"\\([\\\[\]()])")


def _unescape(title: str) -> str:
    return _ESCAPE_RE.sub(r"\1", title)


def _strip_links(title: str) -> tuple[str, int]:
    """Return *title* with each link replaced by its text, and the number of links."""
    links = 0

    def link_text(m: re.Match[str]) -> str:
        nonlocal links
        if m.group(1) is None:  # an escaped literal, unescaped below
            return m.group(0)
        links += 1
        return m.group(1)

    return _unescape(_LINK_RE.sub(link_text, title)), links


def strip_links_in_admonition_titles(
    nodes: tuple[IRNode, ...], page_path: str
) -> tuple[IRNode, ...]:
    """Replace inline links in admonition titles with their link text.

    Emits a transpiler warning to stderr for each affected title. Returns the
    original *nodes* unchanged when no title contained a link or an escape.
    """
    replacements: dict[int, IRNode] = {}

    for top in nodes:
        for node in walk(top):
            if not isinstance(node, Admonition) or node.title is None:
                continue
            new_title, links = _strip_links(node.title)
            if new_title == node.title:
                continue
            if links:
                _warn(
                    "link in admonition title not supported by Confluence "
                    f'(using link text): "{_unescape(node.title)}" in {page_path}'
                )
            replacements[id(node)] = dataclasses.replace(node, title=new_title)

    if not replacements:
        return nodes
    return replace_nodes(nodes, replacements)

