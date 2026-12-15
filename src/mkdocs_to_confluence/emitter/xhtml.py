"""Emit IR nodes as Confluence storage XHTML.

Confluence storage format is an XML dialect accepted by the Confluence REST
API and renderable inside the editor.  Key constructs:

* ``<ac:structured-macro>`` — wraps built-in macros (code, info, warning …)
* ``<ac:rich-text-body>`` — macro body rendered as wiki content
* ``<ac:plain-text-body>`` — macro body treated as literal text (code)
* ``<ac:parameter>`` — a named macro parameter
* ``<ri:url>`` / ``<ri:attachment>`` — resource identifiers

References
----------
https://developer.atlassian.com/server/confluence/confluence-storage-format/
"""

from __future__ import annotations

import html
import sys
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from mkdocs_to_confluence.ir.nodes import (
    AbbrevFootnoteNode,
    AbbrevGlossaryBlock,
    Admonition,
    AnchorNode,
    AttachmentPreview,
    BlockQuote,
    BoldNode,
    BulletList,
    ChildrenMacro,
    CodeBlock,
    CodeInlineNode,
    ContentTabs,
    DefinitionList,
    Expandable,
    FootnoteBlock,
    FootnoteRef,
    FrontMatter,
    GridCards,
    HorizontalRule,
    ImageNode,
    InlineHtmlNode,
    InsertNode,
    IRNode,
    ItalicNode,
    LineBreakNode,
    LinkNode,
    ListItem,
    MathBlock,
    MathInlineNode,
    MermaidDiagram,
    OrderedList,
    Paragraph,
    PlantUMLDiagram,
    RawHTML,
    RawInlineHtml,
    Section,
    SourceFooter,
    StrikethroughNode,
    SubscriptNode,
    SuperscriptNode,
    Table,
    TableCell,
    TableRow,
    TextNode,
    UnsupportedBlock,
)
from mkdocs_to_confluence.loader.extra_css import ExtraStyles, styles_to_attr

# ── Emit options (config-driven, scoped to one emit() call) ────────────────────


@dataclass(frozen=True)
class EmitOptions:
    """Config-driven settings the emitter applies to a page.

    Attributes:
        styles: Extra-CSS styles inlined into headings, table cells and inline code.
        admonition_aliases: Custom admonition kinds mapped onto built-in ones,
            from ``confluence.admonitions``.
    """

    styles: ExtraStyles | None = None
    admonition_aliases: Mapping[str, str] = field(default_factory=dict)


_DEFAULT_OPTIONS = EmitOptions()

# The options of the emit() call in progress. Only emit() sets it, and it resets
# it when it returns, so no setting outlives the call that passed it.
_current_options: ContextVar[EmitOptions | None] = ContextVar("_current_options", default=None)


def _options() -> EmitOptions:
    return _current_options.get() or _DEFAULT_OPTIONS


def warn_unknown_admonition_kinds(aliases: Mapping[str, str]) -> None:
    """Warn about ``confluence.admonitions`` targets that name no built-in kind.

    Such targets are kept: they resolve through the same fallback as any
    unknown kind, so a typo degrades rather than fails the build.
    """
    unknown = sorted(f"{k} -> {v}" for k, v in aliases.items() if v not in _KNOWN_ADMONITION_KINDS)
    if unknown:
        print(
            "warning: confluence.admonitions targets an unknown admonition kind: "
            + ", ".join(unknown)
            + f". Known kinds: {', '.join(sorted(_KNOWN_ADMONITION_KINDS))}.",
            file=sys.stderr,
        )


# ── Admonition kind → Confluence macro name ───────────────────────────────────

# Types that map to Confluence's four native panel macros (include built-in icons).
_ADMONITION_MACRO: dict[str, str] = {
    "note": "info",
    "abstract": "info",
    "summary": "info",
    "tldr": "info",
    "info": "info",
    "todo": "info",
    "tip": "tip",
    "hint": "tip",
    "important": "tip",
    "success": "tip",
    "check": "tip",
    "done": "tip",
    "warning": "warning",
    "caution": "warning",
    "attention": "warning",
    "example": "note",
    "quote": "note",
    "cite": "note",
}

# Types that need a custom-coloured panel macro (red — no native equivalent).
# Title is prefixed with an emoji since the panel macro has no built-in icon.
_ADMONITION_DANGER_KINDS: frozenset[str] = frozenset(
    {"danger", "error", "bug", "failure", "fail", "missing"}
)
# Every kind the emitter understands as an alias target.
_KNOWN_ADMONITION_KINDS: frozenset[str] = (
    frozenset(_ADMONITION_MACRO) | _ADMONITION_DANGER_KINDS
)

_DANGER_EMOJI = "🚨"
_DANGER_COLOURS = {
    "borderColor": "#DE350B",
    "titleBGColor": "#DE350B",
    "bgColor": "#FFEBE6",
}

_DEFAULT_ADMONITION_TITLES: dict[str, str] = {
    "note": "Note",
    "abstract": "Abstract",
    "summary": "Summary",
    "tldr": "TL;DR",
    "info": "Info",
    "todo": "Todo",
    "tip": "Tip",
    "hint": "Hint",
    "important": "Important",
    "success": "Success",
    "check": "Check",
    "done": "Done",
    "warning": "Warning",
    "caution": "Caution",
    "attention": "Attention",
    "failure": "Failure",
    "fail": "Fail",
    "missing": "Missing",
    "danger": "Danger",
    "error": "Error",
    "bug": "Bug",
    "example": "Example",
    "quote": "Quote",
    "cite": "Cite",
}


# ── Public API ─────────────────────────────────────────────────────────────────


def emit(nodes: Sequence[IRNode], options: EmitOptions | None = None) -> str:
    """Convert a sequence of top-level IR nodes to Confluence storage XHTML.

    Args:
        nodes: Top-level IR nodes as returned by the parser.
        options: Config-driven settings for this page; defaults apply none.

    Returns:
        A UTF-8 string of valid Confluence storage format XML, without an XML
        declaration (Confluence expects the body fragment only).
    """
    token = _current_options.set(options or _DEFAULT_OPTIONS)
    try:
        return _emit_blocks(nodes)
    finally:
        _current_options.reset(token)


def _emit_blocks(nodes: Sequence[IRNode]) -> str:
    return "".join(_emit_node(node) for node in nodes)


# ── Node dispatch ─────────────────────────────────────────────────────────────


def _emit_node(node: IRNode) -> str:
    if isinstance(node, Section):
        return _emit_section(node)
    if isinstance(node, Paragraph):
        return _emit_paragraph(node)
    if isinstance(node, CodeBlock):
        return _emit_code_block(node)
    if isinstance(node, Admonition):
        return _emit_admonition(node)
    if isinstance(node, BulletList):
        return _emit_bullet_list(node)
    if isinstance(node, OrderedList):
        return _emit_ordered_list(node)
    if isinstance(node, DefinitionList):
        return _emit_definition_list(node)
    if isinstance(node, Table):
        return _emit_table(node)
    if isinstance(node, BlockQuote):
        return _emit_blockquote(node)
    if isinstance(node, HorizontalRule):
        return "<hr/>\n"
    if isinstance(node, RawHTML):
        return _emit_raw_html(node)
    if isinstance(node, MermaidDiagram):
        return _emit_mermaid(node)
    if isinstance(node, PlantUMLDiagram):
        return _emit_plantuml(node)
    if isinstance(node, MathBlock):
        return _emit_math_block(node)
    if isinstance(node, ContentTabs):
        return _emit_content_tabs(node)
    if isinstance(node, Expandable):
        return _emit_expandable(node)
    if isinstance(node, FrontMatter):
        return _emit_front_matter(node)
    if isinstance(node, FootnoteBlock):
        return _emit_footnote_block(node)
    if isinstance(node, AbbrevGlossaryBlock):
        return _emit_abbrev_glossary_block(node)
    if isinstance(node, GridCards):
        return _emit_grid_cards(node)
    if isinstance(node, SourceFooter):
        return _emit_source_footer(node)
    if isinstance(node, ChildrenMacro):
        return _emit_children_macro()
    if isinstance(node, UnsupportedBlock):
        return _emit_unsupported(node)
    # Inline nodes at block level (shouldn't normally appear, but be safe)
    return _emit_inline(node)


# ── Block emitters ────────────────────────────────────────────────────────────


def _emit_section(node: Section) -> str:
    tag = f"h{node.level}"
    title_html = _emit_inlines(node.title)
    style_attr = ""
    styles = _options().styles
    if styles:
        style_attr = styles_to_attr(styles.headings.get(f"h{node.level}", {}))
    anchor = ""
    # Emit an anchor macro for every heading so links resolve to the section.
    # Confluence's auto heading-anchors use a different naming scheme than the
    # MkDocs slug our links carry, so without an explicit named anchor a
    # `#slug` link lands at the top of the page instead of the section.
    name = node.explicit_anchor or node.anchor
    if name:
        anchor = _anchor_macro(name)
    heading = f"{anchor}<{tag}{style_attr}>{title_html}</{tag}>\n"
    body = _emit_blocks(node.children)
    return heading + body


def _emit_front_matter(node: FrontMatter) -> str:
    """Emit front matter as an optional subtitle paragraph + Page Properties macro."""
    parts: list[str] = []

    if node.subtitle:
        parts.append(f"<p><em>{html.escape(node.subtitle)}</em></p>\n")

    has_table = node.properties or node.site_url
    if has_table:
        rows = "".join(
            f"    <tr><th>{html.escape(display)}</th>"
            f"<td>{html.escape(value)}</td></tr>\n"
            for display, value in node.properties
        )
        if node.site_url:
            href = html.escape(node.site_url)
            rows += (
                f'    <tr><th>Published Page</th>'
                f'<td><a href="{href}">View published page</a></td></tr>\n'
            )
        parts.append(
            '<ac:structured-macro ac:name="details">\n'
            "  <ac:rich-text-body>\n"
            "    <table><tbody>\n"
            f"{rows}"
            "    </tbody></table>\n"
            "  </ac:rich-text-body>\n"
            "</ac:structured-macro>\n"
        )

    return "".join(parts)


def _anchor_macro(name: str) -> str:
    """Confluence anchor macro for *name*.

    The name sits in CDATA, which is not entity-decoded, so it must not be
    HTML-escaped — only a literal ``]]>`` needs splitting.
    """
    safe = name.replace("]]>", "]]]]><![CDATA[>")
    return (
        f'<ac:structured-macro ac:name="anchor">'
        f'<ac:parameter ac:name=""><![CDATA[{safe}]]></ac:parameter>'
        f"</ac:structured-macro>"
    )


def _xml_safe(text: str) -> str:
    """HTML-escape *text* and encode non-ASCII as XML numeric character references.

    Confluence storage format is XML; raw non-ASCII bytes (e.g. UTF-8 encoded ·)
    can be misinterpreted as Latin-1 by some Confluence versions, producing artefacts
    like ``Â·``.  Encoding everything outside ASCII as ``&#NNN;`` entities is safe
    for all Confluence deployments.
    """
    return html.escape(text).encode("ascii", "xmlcharrefreplace").decode()


def _emit_children_macro() -> str:
    """Emit the Confluence Children Display macro for section index pages."""
    return (
        '<ac:structured-macro ac:name="children">'
        '<ac:parameter ac:name="depth">1</ac:parameter>'
        "</ac:structured-macro>"
    )


def _emit_source_footer(node: SourceFooter) -> str:
    """Emit a borderless panel macro with edit/history links and last-commit info."""
    edit_href = html.escape(node.edit_url)
    links = f'<a href="{edit_href}">Edit this page</a>'
    if node.history_url:
        hist_href = html.escape(node.history_url)
        links += f' &#xB7; <a href="{hist_href}">View history</a>'
    body = f"<p>{links}</p>\n"
    if node.commit_sha or node.commit_summary:
        if node.commit_sha and node.commit_url:
            sha_href = html.escape(node.commit_url)
            sha_part = f'<a href="{sha_href}">{html.escape(node.commit_sha)}</a>'
        elif node.commit_sha:
            sha_part = html.escape(node.commit_sha)
        else:
            sha_part = ""
        summary_part = _xml_safe(node.commit_summary) if node.commit_summary else ""
        detail = " &#xB7; ".join(p for p in [sha_part, summary_part] if p)
        body += f"<p><strong>Last commit:</strong> {detail}</p>\n"
    return (
        '<ac:structured-macro ac:name="panel">\n'
        '  <ac:parameter ac:name="borderStyle">solid</ac:parameter>\n'
        "  <ac:rich-text-body>\n"
        f"    {body}"
        "  </ac:rich-text-body>\n"
        "</ac:structured-macro>\n"
    )


def _emit_paragraph(node: Paragraph) -> str:
    return f"<p>{_emit_inlines(node.children)}</p>\n"


def _emit_code_block(node: CodeBlock) -> str:
    parts = ['<ac:structured-macro ac:name="code">\n']
    if node.language:
        parts.append(
            f'  <ac:parameter ac:name="language">{html.escape(node.language)}</ac:parameter>\n'
        )
    if node.title:
        parts.append(
            f'  <ac:parameter ac:name="title">{html.escape(node.title)}</ac:parameter>\n'
        )
    if node.linenums:
        parts.append('  <ac:parameter ac:name="linenumbers">true</ac:parameter>\n')
        if node.linenums_start != 1:
            parts.append(
                f'  <ac:parameter ac:name="firstline">{node.linenums_start}</ac:parameter>\n'
            )
    if node.highlight_lines:
        hl = ",".join(str(n) for n in node.highlight_lines)
        parts.append(f'  <ac:parameter ac:name="highlight">{hl}</ac:parameter>\n')
    # Escape ]]> sequences inside CDATA to avoid breaking the block
    safe_code = node.code.replace("]]>", "]]]]><![CDATA[>")
    parts.append(f"  <ac:plain-text-body><![CDATA[{safe_code}]]></ac:plain-text-body>\n")
    parts.append("</ac:structured-macro>\n")
    return "".join(parts)


def _resolve_admonition_kind(kind: str) -> str:
    """Resolve *kind* to the built-in kind that decides its Confluence rendering.

    Order: an explicit ``confluence.admonitions`` alias, then the built-in kinds,
    then ``success`` for anything unrecognised.
    """
    alias = _options().admonition_aliases.get(kind)
    if alias is not None:
        return alias
    if kind in _KNOWN_ADMONITION_KINDS:
        return kind
    return "success"


def _emit_admonition(node: Admonition) -> str:
    # The title keeps the author's own kind ("Value-driver"), only the styling
    # follows the resolved kind.
    title = node.title or _DEFAULT_ADMONITION_TITLES.get(node.kind, node.kind.capitalize())
    kind = _resolve_admonition_kind(node.kind)
    body = _emit_blocks(node.children)

    # ??? and ???+ → Confluence expand macro (collapsible)
    # ???+ means "expanded by default" — Confluence expand has no such option,
    # so degrade to a regular admonition macro (always visible).
    if node.collapsible and not node.expanded:
        return (
            '<ac:structured-macro ac:name="expand">\n'
            f'  <ac:parameter ac:name="title">{html.escape(title)}</ac:parameter>\n'
            f"  <ac:rich-text-body>\n{body}  </ac:rich-text-body>\n"
            "</ac:structured-macro>\n"
        )

    # Fall through for ???+ (expanded=True) — render as a regular admonition below.

    if kind in _ADMONITION_DANGER_KINDS:
        colours = "".join(
            f'  <ac:parameter ac:name="{k}">{v}</ac:parameter>\n'
            for k, v in _DANGER_COLOURS.items()
        )
        prefixed_title = html.escape(f"{_DANGER_EMOJI} {title}")
        return (
            '<ac:structured-macro ac:name="panel">\n'
            f'  <ac:parameter ac:name="title">{prefixed_title}</ac:parameter>\n'
            f"{colours}"
            f"  <ac:rich-text-body>\n{body}  </ac:rich-text-body>\n"
            "</ac:structured-macro>\n"
        )

    macro_name = _ADMONITION_MACRO.get(kind, "tip")
    return (
        f'<ac:structured-macro ac:name="{macro_name}">\n'
        f'  <ac:parameter ac:name="title">{html.escape(title)}</ac:parameter>\n'
        f"  <ac:rich-text-body>\n{body}  </ac:rich-text-body>\n"
        f"</ac:structured-macro>\n"
    )


def _emit_bullet_list(node: BulletList) -> str:
    # If any item is a task item, render the whole list as an ac:task-list.
    if any(i.task is not None for i in node.items):
        items = "".join(_emit_task_item(i) for i in node.items)
        return f"<ac:task-list>\n{items}</ac:task-list>\n"
    items = "".join(_emit_list_item(i) for i in node.items)
    return f"<ul>\n{items}</ul>\n"


def _emit_ordered_list(node: OrderedList) -> str:
    items = "".join(_emit_list_item(i) for i in node.items)
    start_attr = f' start="{node.start}"' if node.start != 1 else ""
    return f"<ol{start_attr}>\n{items}</ol>\n"


def _emit_definition_list(node: DefinitionList) -> str:
    parts = ["<dl>\n"]
    for item in node.items:
        parts.append(f"<dt>{_emit_inlines(item.term)}</dt>\n")
        for defn in item.definitions:
            parts.append(f"<dd>{_emit_inlines(defn)}</dd>\n")
    parts.append("</dl>\n")
    return "".join(parts)


_LIST_BLOCK_TYPES = (
    Section,
    Paragraph,
    CodeBlock,
    Admonition,
    BulletList,
    OrderedList,
    Table,
    BlockQuote,
    ContentTabs,
    Expandable,
)


def _emit_task_item(item: ListItem) -> str:
    status = "complete" if item.task else "incomplete"
    inner = _emit_inlines(item.children)
    return (
        f"  <ac:task>\n"
        f"    <ac:task-status>{status}</ac:task-status>\n"
        f"    <ac:task-body>{inner}</ac:task-body>\n"
        f"  </ac:task>\n"
    )


def _emit_list_item(item: ListItem) -> str:
    first_block = next(
        (i for i, c in enumerate(item.children) if isinstance(c, _LIST_BLOCK_TYPES)), None
    )
    if first_block is None:
        # All inline — standard tight rendering.
        inner = _emit_inlines(item.children)
        return f"  <li><p>{inner}</p></li>\n"
    # Mixed: inline prefix (if any) wrapped in <p>, followed by block children.
    parts: list[str] = []
    if first_block > 0:
        parts.append(f"<p>{_emit_inlines(item.children[:first_block])}</p>\n")
    parts.append(_emit_blocks(item.children[first_block:]))
    return f"  <li>{''.join(parts).strip()}</li>\n"


def _emit_table(node: Table) -> str:
    parts = ["<table>\n  <tbody>\n"]
    parts.append(_emit_table_row(node.header, is_header=True))
    for row in node.rows:
        parts.append(_emit_table_row(row, is_header=False))
    parts.append("  </tbody>\n</table>\n")
    return "".join(parts)


def _emit_table_row(row: TableRow, *, is_header: bool) -> str:
    cells = "".join(_emit_table_cell(c, force_header=is_header) for c in row.cells)
    return f"    <tr>\n{cells}    </tr>\n"


def _emit_table_cell(cell: TableCell, *, force_header: bool) -> str:
    tag = "th" if (cell.is_header or force_header) else "td"
    props: dict[str, str] = {}
    styles = _options().styles
    if styles:
        props = dict(styles.th if tag == "th" else styles.td)
    if cell.align:
        props["text-align"] = cell.align
    style_attr = styles_to_attr(props)
    content = _emit_inlines(cell.children)
    return f"      <{tag}{style_attr}>{content}</{tag}>\n"


def _emit_blockquote(node: BlockQuote) -> str:
    body = _emit_blocks(node.children)
    return f"<blockquote>\n{body}</blockquote>\n"


def _emit_raw_html(node: RawHTML) -> str:
    safe = node.html.replace("]]>", "]]]]><![CDATA[>")
    return (
        '<ac:structured-macro ac:name="html">\n'
        f"  <ac:plain-text-body><![CDATA[{safe}]]></ac:plain-text-body>\n"
        "</ac:structured-macro>\n"
    )


def _emit_mermaid(node: MermaidDiagram) -> str:
    if node.attachment_name is not None:
        filename = html.escape(node.attachment_name)
        local_attr = (
            f' data-local-path="{html.escape(str(node.local_path))}"'
            if node.local_path is not None
            else ""
        )
        return f'<ac:image ac:align="center"{local_attr}><ri:attachment ri:filename="{filename}"/></ac:image>\n'
    # Fallback: show source as a code block when rendering was skipped/disabled.
    safe = node.source.replace("]]>", "]]]]><![CDATA[>")
    return (
        '<ac:structured-macro ac:name="code">\n'
        '  <ac:parameter ac:name="language">mermaid</ac:parameter>\n'
        f"  <ac:plain-text-body><![CDATA[{safe}]]></ac:plain-text-body>\n"
        "</ac:structured-macro>\n"
    )


def _emit_plantuml(node: PlantUMLDiagram) -> str:
    if node.attachment_name is not None:
        filename = html.escape(node.attachment_name)
        local_attr = (
            f' data-local-path="{html.escape(str(node.local_path))}"'
            if node.local_path is not None
            else ""
        )
        return f'<ac:image ac:align="center"{local_attr}><ri:attachment ri:filename="{filename}"/></ac:image>\n'
    # Fallback: show source as a code block when rendering was skipped/disabled.
    safe = node.source.replace("]]>", "]]]]><![CDATA[>")
    return (
        '<ac:structured-macro ac:name="code">\n'
        '  <ac:parameter ac:name="language">text</ac:parameter>\n'
        f"  <ac:plain-text-body><![CDATA[{safe}]]></ac:plain-text-body>\n"
        "</ac:structured-macro>\n"
    )


def _math_image(source: str, attachment_name: str, local_path: Path | None, align: str) -> str:
    """An ``ac:image`` for a rendered formula, with the TeX source as its alt text."""
    alt = html.escape(" ".join(source.split()))
    align_attr = f' ac:align="{align}"' if align else ""
    local_attr = f' data-local-path="{html.escape(str(local_path))}"' if local_path is not None else ""
    filename = html.escape(attachment_name)
    return (
        f'<ac:image{align_attr} ac:alt="{alt}"{local_attr}>'
        f'<ri:attachment ri:filename="{filename}"/></ac:image>'
    )


def _emit_math_block(node: MathBlock) -> str:
    if node.attachment_name is not None:
        return _math_image(node.source, node.attachment_name, node.local_path, "center") + "\n"
    # Fallback: show the formula as written when it was not rendered.
    safe = node.raw.replace("]]>", "]]]]><![CDATA[>")
    return (
        '<ac:structured-macro ac:name="code">\n'
        '  <ac:parameter ac:name="language">text</ac:parameter>\n'
        f"  <ac:plain-text-body><![CDATA[{safe}]]></ac:plain-text-body>\n"
        "</ac:structured-macro>\n"
    )


def _emit_content_tabs(node: ContentTabs) -> str:
    # Degrade to a series of expand macros (one per tab)
    parts: list[str] = []
    for tab in node.tabs:
        body = _emit_blocks(tab.children)
        parts.append(
            '<ac:structured-macro ac:name="expand">\n'
            f'  <ac:parameter ac:name="title">{html.escape(tab.label)}</ac:parameter>\n'
            f"  <ac:rich-text-body>\n{body}  </ac:rich-text-body>\n"
            "</ac:structured-macro>\n"
        )
    return "".join(parts)


def _emit_expandable(node: Expandable) -> str:
    body = _emit_blocks(node.children)
    return (
        '<ac:structured-macro ac:name="expand">\n'
        f'  <ac:parameter ac:name="title">{html.escape(node.title)}</ac:parameter>\n'
        f"  <ac:rich-text-body>\n{body}  </ac:rich-text-body>\n"
        "</ac:structured-macro>\n"
    )


def _grid_layout_type(n: int) -> str:
    """Choose an ``ac:layout-section`` type for *n* grid cards.

    Rules (minimise empty cells, prefer fewer rows):
    - 1 card  → ``single``
    - divisible by 3 → ``three_equal``
    - otherwise → ``two_equal``
    """
    if n == 1:
        return "single"
    if n % 3 == 0:
        return "three_equal"
    return "two_equal"


def _emit_grid_cards(node: GridCards) -> str:
    """Emit a Material grid cards block as a native ``ac:layout`` section.

    Each card maps to one ``ac:layout-cell``.  The column count is auto-detected
    from the number of cards: 1 → single, 3/6/9/… → three_equal, else two_equal.
    Empty padding cells are added when the last row is not full.
    """
    items = node.items
    layout_type = _grid_layout_type(len(items))
    cols = 1 if layout_type == "single" else (3 if layout_type == "three_equal" else 2)

    rows: list[list[tuple[IRNode, ...]]] = []
    for start in range(0, len(items), cols):
        rows.append(list(items[start : start + cols]))

    parts: list[str] = ["<ac:layout>\n"]
    for row in rows:
        parts.append(f'  <ac:layout-section ac:type="{layout_type}">\n')
        for card_nodes in row:
            parts.append("    <ac:layout-cell>\n")
            parts.append(_emit_blocks(card_nodes))
            parts.append("    </ac:layout-cell>\n")
        # Pad last row with empty cells if needed.
        for _ in range(cols - len(row)):
            parts.append("    <ac:layout-cell><p /></ac:layout-cell>\n")
        parts.append("  </ac:layout-section>\n")
    parts.append("</ac:layout>\n")
    return "".join(parts)


def _emit_unsupported(node: UnsupportedBlock) -> str:
    safe = html.escape(node.raw)
    return (
        '<ac:structured-macro ac:name="warning">\n'
        '  <ac:parameter ac:name="title">Unsupported block</ac:parameter>\n'
        f"  <ac:rich-text-body><pre>{safe}</pre></ac:rich-text-body>\n"
        "</ac:structured-macro>\n"
    )


def _emit_footnote_ref(node: FootnoteRef) -> str:
    """Inline superscript that links to the footnote definition anchor."""
    anchor = html.escape(f"fn-{node.label}")
    num = html.escape(str(node.number))
    return (
        f"<sup>"
        f'<ac:link ac:anchor="{anchor}">'
        f"<ac:plain-text-link-body><![CDATA[{num}]]></ac:plain-text-link-body>"
        f"</ac:link>"
        f"</sup>"
    )


def _emit_abbrev_footnote(node: AbbrevFootnoteNode) -> str:
    """Inline: ABBR + superscript anchor-link to the glossary entry."""
    anchor = html.escape(f"abbr-{node.number}")
    num = html.escape(str(node.number))
    term = html.escape(node.abbr)
    return (
        f"{term}"
        f"<sup>"
        f'<ac:link ac:anchor="{anchor}">'
        f"<ac:plain-text-link-body><![CDATA[{num}]]></ac:plain-text-link-body>"
        f"</ac:link>"
        f"</sup>"
    )


def _emit_abbrev_glossary_block(node: AbbrevGlossaryBlock) -> str:
    """End-of-page abbreviations list with Confluence anchor targets."""
    parts: list[str] = ["<hr />\n<h6>Abbreviations</h6>\n<ol>\n"]
    for fn in node.footnoted:
        anchor_macro = _anchor_macro(f"abbr-{fn.number}")
        abbr = html.escape(fn.abbr)
        defn = _emit_inlines(fn.definition)
        parts.append(f"<li>{anchor_macro}<strong>{abbr}</strong> — {defn}</li>\n")
    for fn in node.extras:
        # No anchor — these only appeared in headings/titles, no inline superscript links here.
        parts.append(f"<li><strong>{html.escape(fn.abbr)}</strong> — {_emit_inlines(fn.definition)}</li>\n")
    parts.append("</ol>\n")
    return "".join(parts)


def _emit_footnote_block(node: FootnoteBlock) -> str:
    """Footnotes section: heading + ordered list with anchor targets."""
    items: list[str] = []
    for fn in node.items:
        anchor_macro = _anchor_macro(f"fn-{fn.label}")
        content = _emit_inlines(fn.children)
        items.append(f"<li>{anchor_macro}{content}</li>\n")
    return "<h2>Footnotes</h2>\n<ol>\n" + "".join(items) + "</ol>\n"


# ── Inline emitters ───────────────────────────────────────────────────────────

# Confluence storage-format mapping for inline HTML tags.
# Each value is (open_tag, close_tag); confirmed valid per official docs.
_INLINE_HTML_MAP: dict[str, tuple[str, str]] = {
    "sub":   ("<sub>", "</sub>"),
    "sup":   ("<sup>", "</sup>"),
    "u":     ("<u>", "</u>"),
    "small": ("<small>", "</small>"),
    "s":     ('<span style="text-decoration: line-through;">', "</span>"),
    "mark":  ('<span style="background-color: yellow;">', "</span>"),
    "kbd":   ("<code>", "</code>"),
}


def _emit_inlines(nodes: Sequence[IRNode]) -> str:
    return "".join(_emit_inline(n) for n in nodes)


def _emit_inline(node: IRNode) -> str:
    if isinstance(node, TextNode):
        return html.escape(node.text)
    if isinstance(node, BoldNode):
        return f"<strong>{_emit_inlines(node.children)}</strong>"
    if isinstance(node, ItalicNode):
        return f"<em>{_emit_inlines(node.children)}</em>"
    if isinstance(node, StrikethroughNode):
        return f"<s>{_emit_inlines(node.children)}</s>"
    if isinstance(node, SubscriptNode):
        return f"<sub>{_emit_inlines(node.children)}</sub>"
    if isinstance(node, SuperscriptNode):
        return f"<sup>{_emit_inlines(node.children)}</sup>"
    if isinstance(node, InsertNode):
        return f"<u>{_emit_inlines(node.children)}</u>"
    if isinstance(node, CodeInlineNode):
        styles = _options().styles
        style_attr = styles_to_attr(styles.code_inline) if styles else ""
        return f"<code{style_attr}>{html.escape(node.code)}</code>"
    if isinstance(node, MathInlineNode):
        if node.attachment_name is not None:
            return _math_image(node.source, node.attachment_name, node.local_path, "")
        # Fallback: the formula as written, delimiters included, as inline code.
        return _emit_inline(CodeInlineNode(code=node.raw))
    if isinstance(node, LinkNode):
        return _emit_link(node)
    if isinstance(node, AttachmentPreview):
        return _emit_attachment_preview(node)
    if isinstance(node, ImageNode):
        return _emit_image(node)
    if isinstance(node, FootnoteRef):
        return _emit_footnote_ref(node)
    if isinstance(node, AbbrevFootnoteNode):
        return _emit_abbrev_footnote(node)
    if isinstance(node, LineBreakNode):
        return "<br />"
    if isinstance(node, InlineHtmlNode):
        open_tag, close_tag = _INLINE_HTML_MAP.get(node.tag, ("<span>", "</span>"))
        return f"{open_tag}{_emit_inlines(node.children)}{close_tag}"
    if isinstance(node, RawInlineHtml):
        return node.html_str
    if isinstance(node, AnchorNode):
        return _anchor_macro(node.name)
    # Fallback: emit unknown inline nodes as escaped repr
    return html.escape(repr(node))


def _emit_attachment_preview(node: AttachmentPreview) -> str:
    filename = html.escape(node.filename, quote=True)
    return (
        '<ac:structured-macro ac:name="view-file">'
        f'<ac:parameter ac:name="name"><ri:attachment ri:filename="{filename}"/></ac:parameter>'
        "</ac:structured-macro>"
    )


def _emit_link(node: LinkNode) -> str:
    # Same-page anchor link: [text](#id) → ac:link with only ac:anchor.
    # Confluence strips a raw <a href="#id">, so it must use the anchor form.
    if node.href.startswith("#") and not node.is_internal:
        anchor = html.escape(node.href[1:])
        label = _emit_inlines(node.children)
        return (
            f'<ac:link ac:anchor="{anchor}">'
            f"<ac:link-body>{label}</ac:link-body>"
            "</ac:link>"
        )
    # Internal page link: resolved by the internallinks transform
    if node.is_internal:
        label = _emit_inlines(node.children)
        page_title = html.escape(node.href)
        anchor_attr = f' ac:anchor="{html.escape(node.anchor)}"' if node.anchor else ""
        return (
            f"<ac:link{anchor_attr}>"
            f'<ri:page ri:content-title="{page_title}"/>'
            f"<ac:link-body>{label}</ac:link-body>"
            "</ac:link>"
        )
    # Attachment link: local non-Markdown file with a resolved attachment name
    if node.attachment_name is not None:
        label = _emit_inlines(node.children)
        filename = html.escape(node.attachment_name)
        return (
            "<ac:link>"
            f'<ri:attachment ri:filename="{filename}"/>'
            f"<ac:link-body>{label}</ac:link-body>"
            "</ac:link>"
        )
    # Unresolved .md link: Confluence strips <a href="...md"> entirely because
    # relative markdown paths are not valid Storage Format URLs.  Degrade to
    # the label text so content is never silently lost.
    if node.href.lower().endswith(".md") or ".md#" in node.href.lower():
        return _emit_inlines(node.children)
    label = _emit_inlines(node.children)
    escaped_href = html.escape(node.href)
    return f'<a href="{escaped_href}">{label}</a>'


def _emit_image(node: ImageNode) -> str:
    alt_attr = f' ac:alt="{html.escape(node.alt)}"' if node.alt else ""
    title_attr = f' ac:title="{html.escape(node.title)}"' if node.title else ""
    width_attr = f' ac:width="{node.width}"' if node.width is not None else ""
    height_attr = f' ac:height="{node.height}"' if node.height is not None else ""
    align_attr = f' ac:align="{html.escape(node.align)}"' if node.align else ""
    size_attrs = width_attr + height_attr + align_attr
    caption = (
        f"<ac:caption><p>{html.escape(node.caption)}</p></ac:caption>"
        if node.caption
        else ""
    )
    # Local file → attachment reference; URL → external ri:url
    src = node.src
    if src.startswith(("http://", "https://", "//", "data:")):
        ref = f'<ri:url ri:value="{html.escape(src)}"/>'
        return f"<ac:image{alt_attr}{title_attr}{size_attrs}>{ref}{caption}</ac:image>"
    else:
        filename = html.escape(node.attachment_name or Path(src).name)
        # data-local-path is used by the preview renderer only (not valid XHTML)
        local_attr = f' data-local-path="{html.escape(src)}"'
        ref = f'<ri:attachment ri:filename="{filename}"/>'
        return f"<ac:image{alt_attr}{title_attr}{size_attrs}{local_attr}>{ref}{caption}</ac:image>"
