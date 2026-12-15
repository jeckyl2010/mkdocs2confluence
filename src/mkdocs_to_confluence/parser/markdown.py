"""Markdown-to-IR parser.

Supported inline constructs
----------------------------
* ``**bold**`` / ``__bold__`` → :class:`~ir.BoldNode`
* ``*italic*`` → :class:`~ir.ItalicNode`
* ``~~strikethrough~~`` → :class:`~ir.StrikethroughNode`
* ``~subscript~`` → :class:`~ir.SubscriptNode`
* ``^superscript^`` → :class:`~ir.SuperscriptNode`
* ``^^insert^^`` (underline) → :class:`~ir.InsertNode`
* `` `code` `` → :class:`~ir.CodeInlineNode`
* ``[text](url)`` → :class:`~ir.LinkNode`
* Bare ``https://`` / ``http://`` URLs → :class:`~ir.LinkNode`
* ``![alt](src)`` → :class:`~ir.ImageNode`
* ``<br>`` / ``<br/>`` / trailing ``\\`` → :class:`~ir.LineBreakNode`
* ``<mark>``, ``<kbd>``, ``<sub>``, ``<sup>``, ``<u>``, ``<s>``, ``<small>`` → :class:`~ir.InlineHtmlNode`
* ``++key+key++`` → :class:`~ir.InlineHtmlNode` ``kbd`` (pymdownx.keys)
* ``[^label]`` footnote references → :class:`~ir.FootnoteRef`

Supported block constructs
---------------------------
* ATX headings (``# H1`` … ``###### H6``) → :class:`~ir.Section`
* Fenced code blocks (`` ``` `` or ``~~~``) → :class:`~ir.CodeBlock`
  with full Material attribute parsing (language, title, linenums, hl_lines)
* Paragraphs (consecutive non-blank lines) → :class:`~ir.Paragraph`
* Admonitions (``!!!``/``???``/``???+``) → :class:`~ir.Admonition`
* Content tabs (``=== "Label"``) → :class:`~ir.ContentTabs`
* Ordered and unordered lists, incl. task lists (``- [x]``) → :class:`~ir.BulletList` / :class:`~ir.OrderedList`
* Tables → :class:`~ir.Table`
* Definition lists → :class:`~ir.DefinitionList`
* Block quotes → :class:`~ir.BlockQuote`
* Horizontal rules → :class:`~ir.HorizontalRule`
* Mermaid fenced blocks → :class:`~ir.MermaidDiagram`

Architecture notes
------------------
The parser is a two-phase pipeline:

1. :func:`_tokenize` — single left-to-right pass over lines; yields typed
   ``_Token`` objects with no IR dependency.
2. :func:`_build_tree` — consumes the token stream, maintains a heading
   stack to build the nested :class:`~ir.Section` tree, and returns the
   top-level ``tuple[IRNode, ...]``.

This separation makes each phase independently testable and lets us swap in
a proper library (e.g. ``markdown-it-py``) later without touching the IR.
"""

from __future__ import annotations

import contextlib
import html
import re
import textwrap
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Union

from mkdocs_to_confluence.ir.nodes import (
    Admonition,
    AnchorNode,
    BlockQuote,
    BoldNode,
    BulletList,
    CodeBlock,
    CodeInlineNode,
    ContentTabs,
    DefinitionItem,
    DefinitionList,
    FootnoteBlock,
    FootnoteDef,
    FootnoteRef,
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
    RawInlineHtml,
    Section,
    StrikethroughNode,
    SubscriptNode,
    SuperscriptNode,
    Tab,
    Table,
    TableCell,
    TableRow,
    TextNode,
)
from mkdocs_to_confluence.loader.config import ArithmatexConfig

# ── Public API ────────────────────────────────────────────────────────────────


def parse(text: str, *, math: ArithmatexConfig | None = None) -> tuple[IRNode, ...]:
    """Parse *text* (preprocessed markdown) into a tuple of top-level IR nodes.

    Args:
        text: Preprocessed markdown content (includes already resolved).
        math: The pymdownx.arithmatex syntax to recognise, or ``None`` when the
            extension is not enabled (dollars and ``\\(`` are then plain text).

    Returns:
        A tuple of top-level :class:`~ir.IRNode` instances.  Headings create
        nested :class:`~ir.Section` trees; everything else becomes a direct
        child of its enclosing section or of the document root.
    """
    tokens = _tokenize(text, math=math)
    return _build_tree(tokens, math=math)


def parse_inline(text: str, *, math: ArithmatexConfig | None = None) -> tuple[IRNode, ...]:
    """Parse a standalone snippet of inline markdown into IR inline nodes.

    Used for one-line fragments that live outside the main document flow,
    e.g. abbreviation definitions, where links and other inline formatting
    must still be honoured.  *math* is as for :func:`parse`.
    """
    return _parse_inline(text, math=math)


# ── Internal token types ──────────────────────────────────────────────────────


@dataclass
class _HeadingToken:
    level: int
    text: str  # raw heading text, stripped of leading # characters
    explicit_anchor: str | None = None  # id from a trailing {#id} attr-list


@dataclass
class _CodeToken:
    code: str
    language: str | None
    title: str | None
    linenums: bool
    linenums_start: int
    highlight_lines: tuple[int, ...]


@dataclass
class _ParagraphToken:
    lines: list[str]  # non-blank lines forming one paragraph


@dataclass
class _AdmonitionToken:
    kind: str
    title: str | None       # None → use the kind's default Confluence title
    collapsible: bool       # True for ??? and ???+
    expanded: bool          # True for ???+ (expanded by default)
    body_tokens: list[_Token]


@dataclass
class _HRToken:
    """A horizontal rule (``---``, ``***``, ``___``)."""


@dataclass
class _BlockQuoteToken:
    body_tokens: list["_Token"]


@dataclass
class _ListItemData:
    text: str
    task: bool | None = None  # None=regular, True=checked, False=unchecked
    sub_tokens: list[_Token] = field(default_factory=list)


@dataclass
class _BulletListToken:
    items: list[_ListItemData]


@dataclass
class _OrderedListToken:
    start: int
    items: list[_ListItemData]


@dataclass
class _TabData:
    label: str
    body_tokens: list["_Token"]


@dataclass
class _ContentTabsToken:
    tabs: list[_TabData]


@dataclass
class _TableToken:
    header_cells: list[str]
    aligns: list[str | None]
    rows: list[list[str]]


@dataclass
class _FootnoteDefToken:
    label: str
    content: str  # raw inline content of the definition


@dataclass
class _DefListItemData:
    term: str
    definitions: list[str]


@dataclass
class _DefListToken:
    items: list[_DefListItemData]


@dataclass
class _GridCardsToken:
    cards: list[list[_Token]]  # each inner list = tokens for one card


@dataclass
class _MathBlockToken:
    source: str  # TeX between the delimiters (the whole environment for \begin)
    raw: str  # the block as written


_Token = Union[
    _HeadingToken,
    _CodeToken,
    _ParagraphToken,
    _AdmonitionToken,
    _HRToken,
    _BlockQuoteToken,
    _BulletListToken,
    _OrderedListToken,
    _ContentTabsToken,
    _TableToken,
    _FootnoteDefToken,
    _DefListToken,
    _GridCardsToken,
    _MathBlockToken,
]


# ── Tokenizer ─────────────────────────────────────────────────────────────────

# Matches ATX headings: optional leading whitespace, 1–6 '#', space, text.
_HEADING_RE = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<text>.+?)(?:\s+#+\s*)?$")

# Matches a trailing attr-list carrying an id at the end of a heading line, e.g.
# ``Test me { #test-me }``, ``{: #test-me }``, or ``{#test-me}``.  Only the id
# attribute is captured; other attr-list content is ignored.
_HEADING_ATTR_ID_RE = re.compile(r"\s*\{:?\s*#(?P<id>[\w-]+)\s*\}\s*$")

# Matches the opening line of a fenced code block.
_FENCE_OPEN_RE = re.compile(r"^(?P<fence>`{3,}|~{3,})(?P<info>.*)$")

# Matches an admonition opener:  !!! kind  /  !!! kind "title"  /  ??? kind  /  ???+ kind
_ADMONITION_RE = re.compile(
    r"""^[ ]{0,3}(?P<marker>!{3}|\?{3}\+?)\s+(?P<kind>[\w-]+)(?:\s+(?P<q>["'])(?P<title>.*?)(?P=q))?\s*$"""
)

# Characters of Markdown link syntax, escaped in admonition titles when literal.
_LINK_CHAR_RE = re.compile(r"[\\\[\]()]")

# Matches a Material for MkDocs content tab opener:  === "Label"
_TAB_RE = re.compile(r'^===\s+["\'](?P<label>[^"\']*)["\']$')

def _strip_md_inline(
    text: str, math: ArithmatexConfig | None, *, escape_links: bool = False
) -> str:
    """Remove inline Markdown formatting markers from a plain-text string.

    Used for titles that land in ``ac:parameter`` elements (plain text only).
    ``**bold**`` → ``bold``, ``*italic*`` → ``italic``, etc.  Code spans keep
    their content as written, a backslash escape becomes its character, and
    inline math keeps its source; none of them is read for formatting markers.

    With *escape_links*, the ``\\ [ ] ( )`` those three produce keep a backslash
    in front, so a later transform can tell a literal ``[x](y)`` from a link
    (see :mod:`~mkdocs_to_confluence.transforms.admonition_titles`).
    """

    def literal(s: str) -> str:
        return _LINK_CHAR_RE.sub(r"\\\g<0>", s) if escape_links else s

    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        end = _skip_protected(text, i, math)
        if end is not None:
            if text[i] == "`":
                ticks = _backtick_run(text, i)
                out.append(literal(text[i:end] if end == i + ticks else text[i + ticks : end - ticks]))
            elif text[i] == "\\" and end == i + 2:
                out.append(literal(text[i + 1]))
            else:
                out.append(literal(text[i:end]))
            i = end
            continue
        marker = next((m for m in ("**", "__", "*", "_") if text.startswith(m, i)), None)
        if marker is not None and i + len(marker) < n:
            start = i + len(marker)
            first = _skip_protected(text, start, math) or start + 1
            close = _find_closer(text, marker, first, math)
            if close != -1:
                out.append(_strip_md_inline(text[start:close], math, escape_links=escape_links))
                i = close + len(marker)
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


# Matches a horizontal rule (3+ dashes, stars, or underscores alone on a line).
_HR_RE = re.compile(r'^(?:-{3,}|\*{3,}|_{3,})\s*$')

# Matches a bullet list item: optional leading spaces, then - / * / +, then space.
_BULLET_RE = re.compile(r'^(?P<indent>\s*)(?P<marker>[-*+])\s+(?P<text>.+)$')

# Matches an ordered list item: digits, dot, space.
_ORDERED_RE = re.compile(r'^(?P<indent>\s*)(?P<num>\d+)\.\s+(?P<text>.+)$')

# Matches a task checkbox at the start of a list item body.
_TASK_RE = re.compile(r'^\[(?P<state>[xX ])\]\s+(?P<rest>.+)$')


# Matches a footnote definition: [^label]: content (at line start)
_FOOTNOTE_DEF_RE = re.compile(r'^\[\^(?P<label>[^\]]+)\]:\s+(?P<content>.+)$')

# Matches an inline footnote reference: [^label]
_FOOTNOTE_REF_RE = re.compile(r'^\[\^(?P<label>[^\]]+)\]')

# Matches a definition list definition line:  :   text
_DEFLIST_DEF_RE = re.compile(r'^:\s+(?P<text>.+)$')

# Matches any <div ... class="..."> opener, capturing the class list.  Material has
# two grid flavours: ``grid cards`` (each list item / admonition is a card) and a
# plain ``grid`` (each top-level block is one grid item).
_DIV_CLASS_RE = re.compile(
    r'^\s*<div\b[^>]*\bclass=["\'](?P<classes>[^"\']*)["\'][^>]*>\s*$',
    re.IGNORECASE,
)
# Any <div> opener, used only for nesting depth so an inner div cannot close the grid.
_ANY_DIV_OPEN_RE = re.compile(r'^\s*<div\b[^>]*>\s*$', re.IGNORECASE)
_CLOSE_DIV_RE = re.compile(r'^\s*</div>\s*$', re.IGNORECASE)

# An attr-list line opting a block into card styling:  { .card }
_CARD_ATTR_RE = re.compile(r'^\s*\{:?\s*\.card\b[^}]*\}\s*$')


def _grid_kind(line: str) -> str | None:
    """Return ``"cards"``, ``"grid"``, or ``None`` for a ``<div>`` opener line.

    ``grid cards`` wins over ``grid``; a div without a ``grid`` class is not ours.
    """
    m = _DIV_CLASS_RE.match(line)
    if m is None:
        return None
    classes = m.group("classes").split()
    if "grid" not in classes:
        return None
    return "cards" if "cards" in classes else "grid"


# Matches a top-level card bullet (no leading indent): ``- ``, ``* ``, ``+ ``.
_CARD_BULLET_RE = re.compile(r'^(?P<marker>[-*+]\s+)(?P<text>.*)$')


def _dedent_body(lines: list[str]) -> str:
    """Join admonition/tab body *lines* and drop any indent they all share.

    The collector strips the 4 columns that delimit the body, but authors often
    indent the content further (8 spaces is a common habit). That residual indent
    is invisible to the author and would stop a list, fence or heading from being
    recognised, since those anchor at column 0.
    """
    return textwrap.dedent("\n".join(_expand_leading_tabs(ln) for ln in lines))


def _expand_leading_tabs(line: str) -> str:
    """Expand tabs in *line*'s leading whitespace to 4-space tab stops.

    Indent width drives every block decision below, and Markdown counts a tab as
    4 columns.  Only the indent is touched — tabs inside code or text are content.
    """
    stripped = line.lstrip(" \t")
    indent = line[: len(line) - len(stripped)]
    return indent.expandtabs(4) + stripped


def _split_card_blocks(lines: list[str]) -> list[list[str]] | None:
    """Split *lines* into one block of lines per top-level bullet.

    The bullet marker is removed from the first line of each block and its
    continuation lines are dedented by the marker width, so each block reads as
    standalone Markdown.  Returns ``None`` when there are no top-level bullets,
    leaving the caller on its non-bullet path.
    """
    starts = [
        (i, m) for i, ln in enumerate(lines) if (m := _CARD_BULLET_RE.match(ln)) is not None
    ]
    if not starts:
        return None

    blocks: list[list[str]] = []
    for n, (start, m) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        dedent = len(m.group("marker"))
        body: list[str] = []
        for raw in lines[start + 1:end]:
            ln = _expand_leading_tabs(raw)
            # Only strip indentation that is actually whitespace; a line that is
            # under-indented keeps whatever it has rather than losing content.
            body.append(ln[dedent:] if ln[:dedent].isspace() else ln)
        blocks.append([m.group("text"), *_strip_insignificant_indent(body)])
    return blocks


def _strip_insignificant_indent(lines: list[str]) -> list[str]:
    """Remove a common leading indent of 1-3 spaces from *lines*.

    Authors routinely indent card bodies by 4 while the list marker is only 2
    wide, leaving 2 stray spaces after the marker dedent.  Markdown treats fewer
    than 4 spaces as insignificant, but our block patterns anchor at ``^``, so
    those strays would stop a ``---``, a code fence or a heading from being
    recognised.  An indent of 4+ is left alone: that is what delimits an
    admonition body, and removing it would detach the body from its opener.
    """
    indents = [len(ln) - len(ln.lstrip()) for ln in lines if ln.strip()]
    common = min(indents, default=0)
    if not 0 < common < 4:
        return lines
    return [ln[common:] if ln.strip() else ln for ln in lines]


def _tokenize_grid(
    inner_lines: list[str], *, kind: str, math: ArithmatexConfig | None
) -> _GridCardsToken:
    """Convert the inner lines of a Material grid div into a ``_GridCardsToken``.

    *kind* is ``"cards"`` for ``<div class="grid cards">`` or ``"grid"`` for a
    plain ``<div class="grid">``.  Both map onto the same Confluence layout; they
    differ only in what counts as one item:

    * ``cards`` — each top-level bullet is a card, and the bullet marker is
      stripped so the item's own block content (admonition, nested list, code
      block) parses normally::

        - :icon: **Title** — description text
        - !!! tip "Title"

      With no bullets present, each top-level block is a card instead, which is
      the admonition-list form::

        !!! tip "Title"
            Body content

    * ``grid`` — each top-level block is one grid item and keeps its own
      rendering; a bullet list is a single item, not one item per bullet.
      ``{ .card }`` styling hints are dropped, having no Confluence equivalent.
    """
    if kind == "cards":
        blocks = _split_card_blocks(inner_lines)
        if blocks is not None:
            return _GridCardsToken(cards=[_tokenize("\n".join(b), math=math) for b in blocks])
    else:
        inner_lines = [ln for ln in inner_lines if not _CARD_ATTR_RE.match(ln)]

    inner_tokens = _tokenize("\n".join(inner_lines), math=math)

    # Each top-level token is one item.
    return _GridCardsToken(cards=[[tok] for tok in inner_tokens])


def _tokenize(text: str, *, math: ArithmatexConfig | None) -> list[_Token]:
    """Convert *text* into a flat list of tokens.

    The tokenizer has two states: NORMAL and IN_FENCE.
    """
    lines = text.splitlines()
    tokens: list[_Token] = []

    i = 0
    while i < len(lines):
        line = lines[i]

        # ── Grid div (``grid cards`` or plain ``grid``) ──────────────────────
        grid_kind = _grid_kind(line)
        if grid_kind is not None:
            i += 1
            inner_lines: list[str] = []
            depth = 1
            while i < len(lines) and depth > 0:
                # Any nested <div> must be counted, or its </div> closes the grid early.
                if _ANY_DIV_OPEN_RE.match(lines[i]):
                    depth += 1
                elif _CLOSE_DIV_RE.match(lines[i]):
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                if depth > 0:
                    inner_lines.append(lines[i])
                i += 1
            tokens.append(_tokenize_grid(inner_lines, kind=grid_kind, math=math))
            continue

        # ── Fenced code block ────────────────────────────────────────────────
        fence_m = _FENCE_OPEN_RE.match(line)
        if fence_m:
            fence_char = fence_m.group("fence")[0]
            fence_min = len(fence_m.group("fence"))
            info = fence_m.group("info").strip()
            code_lines: list[str] = []
            i += 1
            while i < len(lines):
                close_m = re.match(
                    rf"^(?P<close>[{re.escape(fence_char)}]{{{fence_min},}})\s*$",
                    lines[i],
                )
                if close_m:
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            # Strip a single leading/trailing blank line from the code body
            # (common formatting convention).
            code = "\n".join(code_lines)
            lang, title, linenums, ln_start, hl = _parse_info_string(info)
            tokens.append(
                _CodeToken(
                    code=code,
                    language=lang,
                    title=title,
                    linenums=linenums,
                    linenums_start=ln_start,
                    highlight_lines=hl,
                )
            )
            continue

        # ── Block math (pymdownx.arithmatex) ─────────────────────────────────
        math_block = _match_math_block(lines, i, math)
        if math_block is not None:
            math_token, i = math_block
            tokens.append(math_token)
            continue

        # ── ATX heading ──────────────────────────────────────────────────────
        heading_m = _HEADING_RE.match(line)
        if heading_m:
            level = len(heading_m.group("hashes"))
            heading_text = heading_m.group("text").strip()
            explicit_anchor: str | None = None
            attr_m = _HEADING_ATTR_ID_RE.search(heading_text)
            if attr_m:
                explicit_anchor = attr_m.group("id")
                heading_text = heading_text[: attr_m.start()].rstrip()
            tokens.append(
                _HeadingToken(level=level, text=heading_text, explicit_anchor=explicit_anchor)
            )
            i += 1
            continue

        # ── Blank line ───────────────────────────────────────────────────────
        if not line.strip():
            i += 1
            continue

        # ── Admonition ───────────────────────────────────────────────────────
        adm_m = _ADMONITION_RE.match(line)
        if adm_m:
            marker = adm_m.group("marker")
            kind = adm_m.group("kind")
            title = adm_m.group("title")    # None if no quoted title given
            if title is not None:
                title = _strip_md_inline(title, math, escape_links=True)
            collapsible = marker.startswith("?")
            expanded = marker == "???+"
            i += 1
            # Collect body: blank lines or lines indented by ≥4 spaces / 1 tab.
            body_raw: list[str] = []
            while i < len(lines):
                bl = lines[i]
                if not bl.strip():
                    body_raw.append("")
                    i += 1
                elif bl.startswith("    ") or bl.startswith("\t"):
                    body_raw.append(bl[4:] if bl.startswith("    ") else bl[1:])
                    i += 1
                else:
                    break
            # Drop trailing blank lines so the recursive tokenizer stays clean.
            while body_raw and not body_raw[-1].strip():
                body_raw.pop()
            body_tokens = _tokenize(_dedent_body(body_raw), math=math)
            tokens.append(
                _AdmonitionToken(
                    kind=kind,
                    title=title,
                    collapsible=collapsible,
                    expanded=expanded,
                    body_tokens=body_tokens,
                )
            )
            continue

        # ── Content tabs (=== "Label") ────────────────────────────────────────
        tab_m = _TAB_RE.match(line)
        if tab_m:
            tabs: list[_TabData] = []
            while i < len(lines):
                tm = _TAB_RE.match(lines[i])
                if not tm:
                    break
                label = _strip_md_inline(tm.group("label"), math)
                i += 1
                body_raw_tab: list[str] = []
                while i < len(lines):
                    bl = lines[i]
                    if not bl.strip():
                        body_raw_tab.append("")
                        i += 1
                    elif bl.startswith("    ") or bl.startswith("\t"):
                        body_raw_tab.append(bl[4:] if bl.startswith("    ") else bl[1:])
                        i += 1
                    else:
                        break
                while body_raw_tab and not body_raw_tab[-1].strip():
                    body_raw_tab.pop()
                tabs.append(_TabData(label=label, body_tokens=_tokenize(_dedent_body(body_raw_tab), math=math)))
            if tabs:
                tokens.append(_ContentTabsToken(tabs=tabs))
            continue

        # ── Horizontal rule ───────────────────────────────────────────────────
        if _HR_RE.match(line):
            tokens.append(_HRToken())
            i += 1
            continue

        # ── Blockquote ────────────────────────────────────────────────────────
        if line.startswith("> ") or line == ">":
            bq_lines: list[str] = []
            while i < len(lines) and (lines[i].startswith("> ") or lines[i] == ">"):
                stripped = lines[i][2:] if lines[i].startswith("> ") else ""
                bq_lines.append(stripped)
                i += 1
            body_tokens_bq = _tokenize("\n".join(bq_lines), math=math)
            tokens.append(_BlockQuoteToken(body_tokens=body_tokens_bq))
            continue

        # ── Bullet list ───────────────────────────────────────────────────────
        bullet_m = _BULLET_RE.match(line)
        if bullet_m and not bullet_m.group("indent"):
            list_items: list[_ListItemData] = []
            while i < len(lines):
                bm = _BULLET_RE.match(lines[i])
                if not bm or bm.group("indent"):
                    # Loose list: blank line(s) followed by another bullet item.
                    if not lines[i].strip():
                        j = i + 1
                        while j < len(lines) and not lines[j].strip():
                            j += 1
                        if j < len(lines):
                            peek = _BULLET_RE.match(lines[j])
                            if peek and not peek.group("indent"):
                                i = j  # skip blanks, resume at next item
                                continue
                    break
                item_text = bm.group("text")
                task: bool | None = None
                task_m = _TASK_RE.match(item_text)
                if task_m:
                    task = task_m.group("state").lower() == "x"
                    item_text = task_m.group("rest")
                i += 1
                # Collect continuation and indented sub-list lines.
                text_lines = [item_text]
                sub_lines: list[str] = []
                while i < len(lines) and lines[i].strip():
                    cont = lines[i]
                    bullet_m = _BULLET_RE.match(cont)
                    ordered_m2 = _ORDERED_RE.match(cont)
                    if (bullet_m and not bullet_m.group("indent")) or (
                        ordered_m2 and not ordered_m2.group("indent")
                    ):
                        break
                    if (bullet_m and bullet_m.group("indent")) or (
                        ordered_m2 and ordered_m2.group("indent")
                    ) or sub_lines:
                        sub_lines.append(cont)
                    else:
                        text_lines.append(cont.strip())
                    i += 1
                if len(text_lines) > 1:
                    item_text = _join_lines([ln.rstrip() for ln in text_lines], math)
                _sub: list[_Token] = []
                if sub_lines:
                    _ind = min(len(ln) - len(ln.lstrip()) for ln in sub_lines if ln.strip())
                    _sub = _tokenize("\n".join(ln[_ind:] for ln in sub_lines), math=math)
                list_items.append(_ListItemData(text=item_text, task=task, sub_tokens=_sub))
            tokens.append(_BulletListToken(items=list_items))
            continue

        # ── Ordered list ──────────────────────────────────────────────────────
        ordered_m = _ORDERED_RE.match(line)
        if ordered_m and not ordered_m.group("indent"):
            start = int(ordered_m.group("num"))
            ord_items: list[_ListItemData] = []
            while i < len(lines):
                om = _ORDERED_RE.match(lines[i])
                if not om or om.group("indent"):
                    # Loose list: blank line(s) followed by another ordered item.
                    if not lines[i].strip():
                        j = i + 1
                        while j < len(lines) and not lines[j].strip():
                            j += 1
                        if j < len(lines):
                            peek = _ORDERED_RE.match(lines[j])
                            if peek and not peek.group("indent"):
                                i = j  # skip blanks, resume at next item
                                continue
                    break
                item_text = om.group("text")
                i += 1
                # Collect continuation and indented sub-list lines.
                text_lines_ord = [item_text]
                sub_lines_ord: list[str] = []
                while i < len(lines) and lines[i].strip():
                    cont = lines[i]
                    ordered_m3 = _ORDERED_RE.match(cont)
                    bullet_m2 = _BULLET_RE.match(cont)
                    if (ordered_m3 and not ordered_m3.group("indent")) or (
                        bullet_m2 and not bullet_m2.group("indent")
                    ):
                        break
                    if (ordered_m3 and ordered_m3.group("indent")) or (
                        bullet_m2 and bullet_m2.group("indent")
                    ) or sub_lines_ord:
                        sub_lines_ord.append(cont)
                    else:
                        text_lines_ord.append(cont.strip())
                    i += 1
                if len(text_lines_ord) > 1:
                    item_text = _join_lines([ln.rstrip() for ln in text_lines_ord], math)
                _sub_ord: list[_Token] = []
                if sub_lines_ord:
                    _ind_ord = min(len(ln) - len(ln.lstrip()) for ln in sub_lines_ord if ln.strip())
                    _sub_ord = _tokenize("\n".join(ln[_ind_ord:] for ln in sub_lines_ord), math=math)
                ord_items.append(_ListItemData(text=item_text, sub_tokens=_sub_ord))
            tokens.append(_OrderedListToken(start=start, items=ord_items))
            continue

        # ── Table ─────────────────────────────────────────────────────────────
        if line.strip().startswith("|") and i + 1 < len(lines):
            sep = lines[i + 1]
            if re.match(r"^[\|\s\-:]+$", sep) and "|" in sep and "-" in sep:
                header_cells = _split_table_row(line)
                aligns = _parse_table_aligns(sep)
                table_rows: list[list[str]] = []
                i += 2  # skip header and separator
                while i < len(lines) and "|" in lines[i]:
                    table_rows.append(_split_table_row(lines[i]))
                    i += 1
                tokens.append(
                    _TableToken(
                        header_cells=header_cells,
                        aligns=aligns,
                        rows=table_rows,
                    )
                )
                continue

        # ── Footnote definition ───────────────────────────────────────────────
        fn_def_m = _FOOTNOTE_DEF_RE.match(line)
        if fn_def_m:
            tokens.append(_FootnoteDefToken(
                label=fn_def_m.group("label"),
                content=fn_def_m.group("content"),
            ))
            i += 1
            continue

        # ── Definition list ──────────────────────────────────────────────────
        # A definition list starts when a non-blank, non-special line is
        # immediately followed by a `:   definition` line.
        if (
            line.strip()
            and not _HEADING_RE.match(line)
            and not _FENCE_OPEN_RE.match(line)
            and not _ADMONITION_RE.match(line)
            and not _HR_RE.match(line)
            and not (line.startswith("> ") or line == ">")
            and not (_BULLET_RE.match(line) and not _BULLET_RE.match(line).group("indent"))  # type: ignore[union-attr]
            and not (_ORDERED_RE.match(line) and not _ORDERED_RE.match(line).group("indent"))  # type: ignore[union-attr]
            and not line.strip().startswith("|")
            and not _TAB_RE.match(line)
            and i + 1 < len(lines)
            and _DEFLIST_DEF_RE.match(lines[i + 1])
        ):
            dl_items: list[_DefListItemData] = []
            while i < len(lines) and lines[i].strip():
                term_line = lines[i]
                # term must not itself be a definition line
                if _DEFLIST_DEF_RE.match(term_line):
                    break
                defs: list[str] = []
                i += 1
                while i < len(lines):
                    def_m = _DEFLIST_DEF_RE.match(lines[i])
                    if def_m:
                        defs.append(def_m.group("text"))
                        i += 1
                    else:
                        break
                if defs:
                    dl_items.append(_DefListItemData(term=term_line.strip(), definitions=defs))
                else:
                    # Not actually a def-list item; rewind and fall through to paragraph
                    break
            if dl_items:
                tokens.append(_DefListToken(items=dl_items))
                continue

        # ── Paragraph accumulation ───────────────────────────────────────────
        para_lines: list[str] = []
        while i < len(lines):
            current = lines[i]
            if not current.strip() or _interrupts_paragraph(current):
                break
            para_lines.append(current)
            i += 1
        if para_lines:
            tokens.append(_ParagraphToken(lines=para_lines))

    return tokens


def _single_line_block(line: str) -> bool:
    """Return whether *line* is a heading, a rule, or a fence, admonition or tab opener.

    Inline text never runs on from such a line into the next one.
    """
    return any(
        rx.match(line) for rx in (_HEADING_RE, _FENCE_OPEN_RE, _ADMONITION_RE, _HR_RE, _TAB_RE)
    )


def _interrupts_paragraph(line: str) -> bool:
    """Return whether *line* starts a block, so it ends the paragraph before it."""
    bullet = _BULLET_RE.match(line)
    ordered = _ORDERED_RE.match(line)
    return (
        _single_line_block(line)
        or line.startswith("> ")
        or line == ">"
        or (bullet is not None and not bullet.group("indent"))
        or (ordered is not None and not ordered.group("indent"))
        or line.strip().startswith("|")
    )


# ── Info-string parser ────────────────────────────────────────────────────────

# Matches key="value" or key='value' attribute pairs.
_ATTR_RE = re.compile(r'(\w+)=["\']([^"\']*)["\']')


def _parse_info_string(
    info: str,
) -> tuple[str | None, str | None, bool, int, tuple[int, ...]]:
    """Parse the info string that follows a code fence opening.

    Handles::

        python
        python title="example.py"
        python linenums="1"
        python title="main.py" linenums="5" hl_lines="2 3"

    Returns:
        ``(language, title, linenums, linenums_start, highlight_lines)``
    """
    info = info.strip()
    if not info:
        return None, None, False, 1, ()

    attrs: dict[str, str] = {}
    for m in _ATTR_RE.finditer(info):
        attrs[m.group(1)] = m.group(2)

    # Language is the first whitespace-delimited token *before* any key= pair.
    first_attr = _ATTR_RE.search(info)
    lang_part = info[: first_attr.start()].strip() if first_attr else info
    language: str | None = lang_part if lang_part else None

    title: str | None = attrs.get("title")

    linenums_val = attrs.get("linenums")
    if linenums_val is not None:
        linenums = True
        try:
            linenums_start = max(1, int(linenums_val))
        except ValueError:
            linenums_start = 1
    else:
        linenums = False
        linenums_start = 1

    hl_raw = attrs.get("hl_lines", "")
    highlight_lines = tuple(int(n) for n in hl_raw.split() if n.isdigit())

    return language, title, linenums, linenums_start, highlight_lines


# ── Table helpers ─────────────────────────────────────────────────────────────


def _split_table_row(line: str) -> list[str]:
    """Split a GFM table row into trimmed cell strings.

    As in Python-Markdown's tables extension, an escaped pipe (``\\|``) and a
    pipe inside a code span do not split; both stay in the cell as written, for
    the inline parser to resolve.
    """
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not _is_escaped(s, len(s) - 1):
        s = s[:-1]
    cells: list[str] = []
    current: list[str] = []
    i = 0
    while i < len(s):
        # Math is not protected here: as in MkDocs, a pipe in table-cell math splits.
        end = _skip_protected(s, i, None)
        if end is not None:
            current.append(s[i:end])
            i = end
            continue
        if s[i] == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(s[i])
        i += 1
    cells.append("".join(current).strip())
    return cells


def _is_escaped(text: str, index: int) -> bool:
    """True when *text[index]* is preceded by an odd number of backslashes."""
    run = len(text[:index]) - len(text[:index].rstrip("\\"))
    return run % 2 == 1


def _parse_table_aligns(sep_line: str) -> list[str | None]:
    """Extract per-column alignment from a GFM separator row."""
    aligns: list[str | None] = []
    for cell in _split_table_row(sep_line):
        c = cell.strip()
        if c.startswith(":") and c.endswith(":"):
            aligns.append("center")
        elif c.endswith(":"):
            aligns.append("right")
        elif c.startswith(":"):
            aligns.append("left")
        else:
            aligns.append(None)
    return aligns


# ── Keyboard key names (pymdownx.keys) ───────────────────────────────────────

# Maps lowercase pymdownx.keys key identifiers to their display strings.
# Keys not in this dict fall back to .title() (e.g. "shift" → "Shift").
_KEY_NAMES: dict[str, str] = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "cmd": "⌘",
    "meta": "⌘",
    "win": "Win",
    "enter": "Enter",
    "return": "Enter",
    "backspace": "Backspace",
    "tab": "Tab",
    "esc": "Esc",
    "escape": "Esc",
    "space": "Space",
    "delete": "Del",
    "del": "Del",
    "insert": "Ins",
    "home": "Home",
    "end": "End",
    "page-up": "PgUp",
    "page-down": "PgDn",
    "up": "↑",
    "down": "↓",
    "left": "←",
    "right": "→",
    "plus": "+",
    "minus": "-",
    "f1": "F1", "f2": "F2", "f3": "F3", "f4": "F4",
    "f5": "F5", "f6": "F6", "f7": "F7", "f8": "F8",
    "f9": "F9", "f10": "F10", "f11": "F11", "f12": "F12",
}

# Matches ++key++ or ++key1+key2++ (pymdownx.keys syntax).
_KEYS_RE = re.compile(r"\+\+([a-z][a-z0-9-]*(?:\+[a-z][a-z0-9-]*)*)\+\+")


def _normalize_key(key: str) -> str:
    return _KEY_NAMES.get(key.lower(), key.title())


# ── Backslash escapes and math ────────────────────────────────────────────────

# Characters a backslash escapes: Python-Markdown's ESCAPED_CHARS, plus ``|``
# (added by its tables extension) and ``~`` / ``^`` (added by pymdownx.tilde and
# pymdownx.caret, whose syntax mk2conf implements).  ``<`` is not escapable, as in
# Python-Markdown, so ``\\<`` keeps its backslash.
_ESCAPABLE: frozenset[str] = frozenset("\\`*_{}[]()>#+-.!|~^")
# pymdownx.arithmatex adds ``$``, so ``\\$`` is a literal dollar when math is on.
_ESCAPABLE_WITH_MATH: frozenset[str] = _ESCAPABLE | {"$"}


def _escapable(math: ArithmatexConfig | None) -> frozenset[str]:
    return _ESCAPABLE_WITH_MATH if math is not None else _ESCAPABLE


def _backtick_run(text: str, i: int) -> int:
    """Return the length of the run of backticks starting at *text[i]*."""
    return len(text) - i - len(text[i:].lstrip("`"))


def _code_span_end(text: str, i: int) -> int | None:
    """Return the index just past the code span opening at *text[i]*, or ``None``."""
    j = i + _backtick_run(text, i)
    close_idx = text.find(text[i:j], j)
    return None if close_idx == -1 else close_idx + (j - i)


def _math_content_end(text: str, start: int, closer: str) -> int:
    """Return where inline math content that starts at *start* stops.

    Mirrors pymdownx.arithmatex: dollar content is ``(?:\\.|[^\\$])*`` and round
    content is ``(?:\\[^)]|[^\\])*``.  A code span also stops it, because
    Python-Markdown matches code spans before math.
    """
    k = start
    n = len(text)
    while k < n:
        ch = text[k]
        if ch == "\\":
            if k + 1 >= n or (closer == ")" and text[k + 1] == ")"):
                break
            k += 2
            continue
        if (closer == "$" and ch == "$") or (ch == "`" and _code_span_end(text, k) is not None):
            break
        k += 1
    return k


def _match_inline_math(text: str, i: int, math: ArithmatexConfig) -> tuple[str, int] | None:
    """Return ``(tex, end)`` for inline math opening at *text[i]*, else ``None``.

    Follows pymdownx.arithmatex: the closer must sit where the content stops.
    With smart dollars a ``$`` must hug its content on both sides, so
    ``$5 and $10`` is not math.
    """
    if text[i] == "$":
        start = i + 1
        if math.smart_dollar and start < len(text) and text[start].isspace():
            return None
        stop = _math_content_end(text, start, "$")
        if (
            stop > start
            and text.startswith("$", stop)
            and not (math.smart_dollar and text[stop - 1].isspace())
        ):
            return text[start:stop], stop + 1
        return None
    if text.startswith("\\(", i):
        start = i + 2
        stop = _math_content_end(text, start, ")")
        if stop > start and text.startswith("\\)", stop):
            return text[start:stop], stop + 2
    return None


# pymdownx.arithmatex's block patterns, used as written there so a block is math
# exactly when MkDocs would render it as math.  A block is a run of non-blank
# lines, and the pattern must match all of it.
_DOLLAR_BLOCK = r"(?P<dollar>[$]{2})(?P<math>((?:\\.|[^\\])+?))(?P=dollar)"
_TEX_BLOCK = r"(?P<math2>\\begin\{(?P<env>[a-z]+\*?)\}(?:\\.|[^\\])+?\\end\{(?P=env)\})"
_BRACKET_BLOCK = r"\\\[(?P<math3>(?:\\[^\]]|[^\\])+?)\\\]"


_MATH_BLOCK_RE = re.compile(
    r"(?s)^(?:%s)[ ]*$" % "|".join((_DOLLAR_BLOCK, _BRACKET_BLOCK, _TEX_BLOCK))
)


def _match_math_block(
    lines: list[str], i: int, math: ArithmatexConfig | None
) -> tuple[_MathBlockToken, int] | None:
    """Return the block math token starting at *lines[i]* and the next line index."""
    if math is None or not lines[i].startswith(("$$", "\\[", "\\begin{")):
        return None
    end = i
    while end < len(lines) and lines[end].strip():
        end += 1
    raw = "\n".join(lines[i:end])
    m = _MATH_BLOCK_RE.match(raw)
    if m is None:
        return None
    groups = m.groupdict()
    source = groups.get("math") or groups.get("math2") or groups.get("math3") or ""
    return _MathBlockToken(source=source, raw=raw.rstrip()), end


def math_spans(text: str, math: ArithmatexConfig) -> list[tuple[int, int]]:
    """Return the ``(start, end)`` offsets of each math formula in *text*.

    Lets text-level preprocessing leave formulas alone.  Lines are grouped the
    way the parser groups paragraphs: a run of non-blank lines, broken before a
    line that starts a block and after a heading, fence or admonition line.
    Each group is a block formula when it matches as one, after removing its
    first line's indent; otherwise it is scanned for inline math.
    """
    spans: list[tuple[int, int]] = []
    lines = text.split("\n")
    offset = 0
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            offset += len(lines[i]) + 1
            i += 1
            continue
        end = i + 1
        if _is_quote_line(lines[i]):
            while end < len(lines) and _is_quote_line(lines[end]):
                end += 1
            spans.extend(_quoted_math_spans(lines[i:end], offset, math))
            offset += sum(len(ln) + 1 for ln in lines[i:end])
            i = end
            continue
        if not _single_line_block(lines[i]):
            while end < len(lines) and lines[end].strip() and not _interrupts_paragraph(lines[end]):
                end += 1
        chunk = "\n".join(lines[i:end])
        indent = lines[i][: len(lines[i]) - len(lines[i].lstrip())]
        dedented = [ln[len(indent):] if ln.startswith(indent) else ln for ln in lines[i:end]]
        if _match_math_block(dedented, 0, math) is not None:
            spans.append((offset, offset + len(chunk)))
        else:
            spans.extend((offset + s, offset + e) for s, e in _inline_math_spans(chunk, math))
        offset += len(chunk) + 1
        i = end
    return spans


def _is_quote_line(line: str) -> bool:
    """Return whether *line* belongs to a blockquote, as the parser reads one."""
    return line.startswith("> ") or line == ">"


def _quoted_math_spans(lines: list[str], offset: int, math: ArithmatexConfig) -> list[tuple[int, int]]:
    """Return the math offsets in blockquote *lines*, which start at *offset* in the page.

    The parser removes the ``> `` markers and parses the body on its own, so
    the formulas are found in that body and mapped back to page offsets.
    """
    body: list[str] = []
    pos: list[int] = []  # pos[k] is the page offset of the body's character k
    at = offset
    for ln in lines:
        cut = 2 if ln.startswith("> ") else len(ln)
        body.append(ln[cut:])
        pos.extend(range(at + cut, at + len(ln) + 1))  # the line's text and its newline
        at += len(ln) + 1
    return [(pos[s], pos[e - 1] + 1) for s, e in math_spans("\n".join(body), math) if e > s]


def _inline_math_spans(text: str, math: ArithmatexConfig) -> Iterator[tuple[int, int]]:
    """Yield the ``(start, end)`` offsets of each inline formula in *text*.

    Code spans and escapes are skipped, so a ``$`` inside them opens nothing.
    """
    i = 0
    while i < len(text):
        span = _match_inline_math(text, i, math)
        if span is not None:
            yield i, span[1]
            i = span[1]
        else:
            i = _skip_protected(text, i, math) or i + 1


def _skip_protected(text: str, i: int, math: ArithmatexConfig | None) -> int | None:
    """Return the end of the protected construct opening at *text[i]*, or ``None``.

    Protected constructs are read as written, never for other syntax: a code
    span, inline math (when *math* is set) and a backslash escape.  A backtick
    run that closes no code span is protected too: it is literal text, and none
    of its backticks can open a span.  Math is matched before escapes, as
    pymdownx.arithmatex runs ahead of Python-Markdown's escape pattern.
    """
    if text[i] == "`":
        end = _code_span_end(text, i)
        return end if end is not None else i + _backtick_run(text, i)
    if math is not None:
        span = _match_inline_math(text, i, math)
        if span is not None:
            return span[1]
    if text[i] == "\\" and i + 1 < len(text) and text[i + 1] in _escapable(math):
        return i + 2
    return None


def _find_closer(text: str, delim: str, start: int, math: ArithmatexConfig | None) -> int:
    """Return the index of the first *delim* at or after *start*, or -1.

    A delimiter inside a protected construct (see :func:`_skip_protected`) does
    not count.
    """
    k = start
    while k < len(text):
        end = _skip_protected(text, k, math)
        if end is not None:
            k = end
            continue
        if text.startswith(delim, k):
            return k
        k += 1
    return -1


# ── Inline parser ─────────────────────────────────────────────────────────────


def _parse_inline(
    text: str, fn_map: dict[str, int] | None = None, *, math: ArithmatexConfig | None
) -> tuple[IRNode, ...]:
    """Parse inline markdown into a tuple of IR inline nodes.

    Handles: backtick code spans, images, links, bold (``**``/``__``),
    strikethrough (``~~``), italic (``*``/``_``), footnote refs, and plain text.
    """
    return tuple(_scan_inline(text, fn_map or {}, math))


def _scan_inline(
    text: str, fn_map: dict[str, int], math: ArithmatexConfig | None
) -> list[IRNode]:
    _fn = fn_map
    nodes: list[IRNode] = []
    buf = ""
    i = 0
    n = len(text)

    def flush() -> None:
        nonlocal buf
        if buf:
            nodes.append(TextNode(text=html.unescape(buf)))
            buf = ""

    while i < n:
        # Code spans, inline math and backslash escapes come before every other
        # rule, as in Python-Markdown where they bind first.
        end = _skip_protected(text, i, math)
        if end is not None:
            if text[i] == "`":
                ticks = _backtick_run(text, i)
                if end == i + ticks:  # a run that closes no span is literal
                    buf += text[i:end]
                else:
                    flush()
                    nodes.append(CodeInlineNode(code=text[i + ticks : end - ticks].strip()))
            elif text[i] == "\\" and end == i + 2:
                # Escaped character: literal, and as an entity html.unescape in
                # flush() decodes it without reading it as part of another entity.
                buf += f"&#{ord(text[i + 1])};"
            else:
                flush()
                fence = 1 if text[i] == "$" else 2  # "$" or "\\(" and its closer
                nodes.append(MathInlineNode(source=text[i + fence : end - fence], raw=text[i:end]))
            i = end
            continue

        # Keyboard keys: ++ctrl+alt+del++ (pymdownx.keys)
        if text[i] == "+" and text[i : i + 2] == "++":
            m = _KEYS_RE.match(text, i)
            if m:
                flush()
                keys = m.group(1).split("+")
                for idx, key in enumerate(keys):
                    if idx > 0:
                        nodes.append(TextNode(text="+"))
                    nodes.append(InlineHtmlNode(tag="kbd", children=(TextNode(text=_normalize_key(key)),)))
                i = m.end()
                continue

        # Image: ![alt](src) or ![alt](src "title")
        # Optionally followed by a Python-Markdown attribute block { ... }
        if text[i : i + 2] == "![":
            m = re.match(
                r'!\[([^\]]*)\]\(([^\s)]+)(?:\s+"([^"]*)")?\s*\)', text[i:]
            )
            if m:
                flush()
                i += len(m.group(0))
                # Parse optional attribute block: { key="value" key=value ... }
                width: int | None = None
                height: int | None = None
                align: str | None = None
                attr_m = re.match(r'\s*\{([^}]*)\}', text[i:])
                if attr_m:
                    attr_str = attr_m.group(1)
                    for kv in re.finditer(r'(\w+)\s*=\s*["\']?(\w+)["\']?', attr_str):
                        key, val = kv.group(1).lower(), kv.group(2)
                        if key == "width":
                            with contextlib.suppress(ValueError):
                                width = int(val)
                        elif key == "height":
                            with contextlib.suppress(ValueError):
                                height = int(val)
                        elif key == "align":
                            align = val
                    i += len(attr_m.group(0))
                nodes.append(
                    ImageNode(
                        src=m.group(2),
                        alt=m.group(1),
                        title=m.group(3),
                        width=width,
                        height=height,
                        align=align,
                    )
                )
                continue

        # Footnote reference: [^label] — must be checked before generic link
        if text[i] == "[" and i + 1 < n and text[i + 1] == "^":
            fn_m = _FOOTNOTE_REF_RE.match(text[i:])
            if fn_m:
                label = fn_m.group("label")
                flush()
                nodes.append(FootnoteRef(label=label, number=_fn.get(label, 0)))
                i += len(fn_m.group(0))
                continue

        # Link: [text](href)
        if text[i] == "[":
            m = re.match(r"\[((?:\\.|[^\]\\])*)\]\(([^)]*)\)", text[i:])
            if m:
                flush()
                inner = _scan_inline(m.group(1), _fn, math)
                nodes.append(LinkNode(href=m.group(2), children=tuple(inner)))
                i += len(m.group(0))
                continue

        # Bold: **text** or __text__
        if text[i : i + 2] in ("**", "__"):
            delim = text[i : i + 2]
            close_idx = _find_closer(text, delim, i + 2, math)
            if close_idx != -1:
                flush()
                inner = _scan_inline(text[i + 2 : close_idx], _fn, math)
                nodes.append(BoldNode(children=tuple(inner)))
                i = close_idx + 2
                continue

        # Strikethrough: ~~text~~
        if text[i : i + 2] == "~~":
            close_idx = _find_closer(text, "~~", i + 2, math)
            if close_idx != -1:
                flush()
                inner = _scan_inline(text[i + 2 : close_idx], _fn, math)
                nodes.append(StrikethroughNode(children=tuple(inner)))
                i = close_idx + 2
                continue

        # Subscript: ~text~ (single tilde, checked after ~~ strikethrough)
        if text[i] == "~" and (i + 1 >= len(text) or text[i + 1] != "~"):
            close_idx = _find_closer(text, "~", i + 1, math)
            if close_idx != -1 and close_idx > i + 1:
                flush()
                inner = _scan_inline(text[i + 1 : close_idx], _fn, math)
                nodes.append(SubscriptNode(children=tuple(inner)))
                i = close_idx + 1
                continue

        # Insert (underline): ^^text^^  — checked before single ^
        if text[i : i + 2] == "^^":
            close_idx = _find_closer(text, "^^", i + 2, math)
            if close_idx != -1:
                flush()
                inner = _scan_inline(text[i + 2 : close_idx], _fn, math)
                nodes.append(InsertNode(children=tuple(inner)))
                i = close_idx + 2
                continue

        # Superscript: ^text^
        if text[i] == "^":
            close_idx = _find_closer(text, "^", i + 1, math)
            if close_idx != -1 and close_idx > i + 1:
                flush()
                inner = _scan_inline(text[i + 1 : close_idx], _fn, math)
                nodes.append(SuperscriptNode(children=tuple(inner)))
                i = close_idx + 1
                continue

        # Italic: *text* — only for *, not _ (avoids false positives in code)
        if text[i] == "*":
            close_idx = _find_closer(text, "*", i + 1, math)
            if close_idx != -1 and close_idx > i + 1:
                flush()
                inner = _scan_inline(text[i + 1 : close_idx], _fn, math)
                nodes.append(ItalicNode(children=tuple(inner)))
                i = close_idx + 1
                continue

        # Inline HTML: <br>, <br/>, <br /> and paired tags
        if text[i] == "<":
            # Hard line break
            br_m = re.match(r"<br\s*/?\s*>", text[i:], re.IGNORECASE)
            if br_m:
                flush()
                nodes.append(LineBreakNode())
                i += len(br_m.group(0))
                continue
            # Paired inline tags
            tag_m = re.match(
                r"<(mark|kbd|sub|sup|u|s|del|small)>", text[i:], re.IGNORECASE
            )
            if tag_m:
                raw_tag = tag_m.group(1).lower()
                tag = "s" if raw_tag == "del" else raw_tag
                close = f"</{raw_tag}>"
                close_idx = text.lower().find(close, i + len(tag_m.group(0)))
                if close_idx != -1:
                    flush()
                    inner = _scan_inline(text[i + len(tag_m.group(0)) : close_idx], _fn, math)
                    nodes.append(InlineHtmlNode(tag=tag, children=tuple(inner)))
                    i = close_idx + len(close)
                    continue

            # Anchor target: <a id="..."> / <a name="..."> (all forms)
            anchor_m = re.match(
                r'<a\s+(?:id|name)="([^"]+)"[^>]*/?>(?:\s*</a>)?',
                text[i:],
                re.IGNORECASE,
            )
            if anchor_m:
                flush()
                nodes.append(AnchorNode(name=anchor_m.group(1)))
                i += len(anchor_m.group(0))
                continue

            # Generic inline HTML with attributes (e.g. <span class="...">) — pass through verbatim
            generic_m = re.match(
                r"<([a-z][a-z0-9]*)\b[^>]*>.*?</\1>", text[i:], re.DOTALL | re.IGNORECASE
            )
            if generic_m:
                flush()
                nodes.append(RawInlineHtml(html_str=generic_m.group(0)))
                i += len(generic_m.group(0))
                continue

        # Bare URL autolink: https:// or http://
        if text[i : i + 4] in ("http", "ftp:"):
            url_m = re.match(r"(https?://|ftp://)[^\s<>\[\]\"']+", text[i:])
            if url_m:
                flush()
                url = url_m.group(0)
                nodes.append(LinkNode(href=url, children=(TextNode(text=url),)))
                i += len(url)
                continue

        buf += text[i]
        i += 1

    flush()
    return nodes


@dataclass
class _OpenSection:
    """Mutable accumulator for a heading that has not yet been closed."""

    level: int
    title_text: str
    explicit_anchor: str | None = None
    children: list[IRNode] = field(default_factory=list)


def _build_sub_list_nodes(
    tokens: list[_Token], fn_map: dict[str, int] | None, math: ArithmatexConfig | None
) -> tuple[IRNode, ...]:
    """Recursively convert sub-list tokens (from indented continuation) to IR nodes."""
    nodes: list[IRNode] = []
    for token in tokens:
        if isinstance(token, _BulletListToken):
            items = tuple(
                ListItem(
                    children=_parse_inline(item.text, fn_map=fn_map, math=math)
                    + _build_sub_list_nodes(item.sub_tokens, fn_map, math),
                    task=item.task,
                )
                for item in token.items
            )
            nodes.append(BulletList(items=items))
        elif isinstance(token, _OrderedListToken):
            items = tuple(
                ListItem(
                    children=_parse_inline(item.text, fn_map=fn_map, math=math)
                    + _build_sub_list_nodes(item.sub_tokens, fn_map, math),
                )
                for item in token.items
            )
            nodes.append(OrderedList(items=items, start=token.start))
    return tuple(nodes)


def _build_tree(
    tokens: list[_Token],
    fn_map: dict[str, int] | None = None,
    *,
    math: ArithmatexConfig | None,
) -> tuple[IRNode, ...]:
    """Convert a flat token list into a nested IR node tree.

    Headings open :class:`_OpenSection` entries on the stack.  A heading of
    level N closes all open sections with level >= N (building nested
    :class:`~ir.Section` nodes), then opens a new section at level N.
    Block content (paragraphs, code blocks) goes into the innermost open
    section, or directly onto the root list if no section is open.
    """
    # Top-level call: extract footnote definitions and assign numbers.
    fn_defs: list[_FootnoteDefToken] = []
    if fn_map is None:
        fn_defs = [t for t in tokens if isinstance(t, _FootnoteDefToken)]
        fn_map = {t.label: i + 1 for i, t in enumerate(fn_defs)}
        tokens = [t for t in tokens if not isinstance(t, _FootnoteDefToken)]
    _fn = fn_map
    root: list[IRNode] = []
    stack: list[_OpenSection] = []

    for token in tokens:
        if isinstance(token, _HeadingToken):
            _close_from_level(token.level, stack, root, math)
            stack.append(
                _OpenSection(
                    level=token.level,
                    title_text=token.text,
                    explicit_anchor=token.explicit_anchor,
                )
            )

        elif isinstance(token, _ParagraphToken):
            node = _paragraph_node(token, fn_map=_fn, math=math)
            _append_content(node, stack, root)

        elif isinstance(token, _CodeToken):
            lang = token.language.lower() if token.language else ""
            if lang in ("mermaid", "kroki-mermaid"):
                _append_content(MermaidDiagram(source=token.code), stack, root)
            elif lang in ("plantuml", "kroki-plantuml"):
                _append_content(PlantUMLDiagram(source=token.code), stack, root)
            else:
                _append_content(
                    CodeBlock(
                        code=token.code,
                        language=token.language,
                        title=token.title,
                        linenums=token.linenums,
                        linenums_start=token.linenums_start,
                        highlight_lines=token.highlight_lines,
                    ),
                    stack,
                    root,
                )

        elif isinstance(token, _AdmonitionToken):
            body_nodes = _build_tree(token.body_tokens, fn_map=_fn, math=math)
            _append_content(
                Admonition(
                    kind=token.kind,
                    title=token.title,
                    collapsible=token.collapsible,
                    expanded=token.expanded,
                    children=body_nodes,
                ),
                stack,
                root,
            )

        elif isinstance(token, _HRToken):
            _append_content(HorizontalRule(), stack, root)

        elif isinstance(token, _BlockQuoteToken):
            body_nodes_bq = _build_tree(token.body_tokens, fn_map=_fn, math=math)
            _append_content(BlockQuote(children=body_nodes_bq), stack, root)

        elif isinstance(token, _BulletListToken):
            items = tuple(
                ListItem(
                    children=_parse_inline(item.text, fn_map=_fn, math=math)
                    + _build_sub_list_nodes(item.sub_tokens, _fn, math),
                    task=item.task,
                )
                for item in token.items
            )
            _append_content(BulletList(items=items), stack, root)

        elif isinstance(token, _OrderedListToken):
            items = tuple(
                ListItem(
                    children=_parse_inline(item.text, fn_map=_fn, math=math)
                    + _build_sub_list_nodes(item.sub_tokens, _fn, math),
                )
                for item in token.items
            )
            _append_content(OrderedList(items=items, start=token.start), stack, root)

        elif isinstance(token, _TableToken):
            aligns = token.aligns

            def _make_cell(
                text: str, col: int, is_header: bool = False
            ) -> TableCell:
                # B023 is suppressed below: _make_cell is defined and fully consumed
                # inside a single loop iteration, so aligns cannot be rebound under it.
                align = aligns[col] if col < len(aligns) else None  # noqa: B023
                return TableCell(
                    children=_parse_inline(text, fn_map=_fn, math=math),
                    align=align,
                    is_header=is_header,
                )

            header = TableRow(
                cells=tuple(
                    _make_cell(c, j, is_header=True)
                    for j, c in enumerate(token.header_cells)
                )
            )
            body_rows = tuple(
                TableRow(
                    cells=tuple(_make_cell(c, j) for j, c in enumerate(row))
                )
                for row in token.rows
            )
            _append_content(Table(header=header, rows=body_rows), stack, root)

        elif isinstance(token, _ContentTabsToken):
            tab_nodes = tuple(
                Tab(label=t.label, children=_build_tree(t.body_tokens, fn_map=_fn, math=math))
                for t in token.tabs
            )
            _append_content(ContentTabs(tabs=tab_nodes), stack, root)

        elif isinstance(token, _DefListToken):
            dl_items = tuple(
                DefinitionItem(
                    term=_parse_inline(item.term, fn_map=_fn, math=math),
                    definitions=tuple(
                        _parse_inline(d, fn_map=_fn, math=math) for d in item.definitions
                    ),
                )
                for item in token.items
            )
            _append_content(DefinitionList(items=dl_items), stack, root)

        elif isinstance(token, _MathBlockToken):
            _append_content(MathBlock(source=token.source, raw=token.raw), stack, root)

        elif isinstance(token, _GridCardsToken):
            card_ir = tuple(
                _build_tree(card_tokens, fn_map=_fn, math=math)
                for card_tokens in token.cards
            )
            _append_content(GridCards(items=card_ir), stack, root)

    # Close all remaining open sections.
    _close_from_level(0, stack, root, math)

    # Append footnote block at the document root (top-level call only).
    if fn_defs:
        footnote_items = tuple(
            FootnoteDef(
                label=t.label,
                number=_fn[t.label],
                children=_parse_inline(t.content, fn_map=_fn, math=math),
            )
            for t in fn_defs
        )
        root.append(FootnoteBlock(items=footnote_items))

    return tuple(root)


def _close_from_level(
    level: int, stack: list[_OpenSection], root: list[IRNode], math: ArithmatexConfig | None
) -> None:
    """Close (and emit) every open section with ``section.level >= level``."""
    while stack and stack[-1].level >= level:
        closed = stack.pop()
        section = Section(
            level=closed.level,
            anchor=_make_anchor(closed.title_text),
            title=_parse_inline(closed.title_text, math=math),
            children=tuple(closed.children),
            explicit_anchor=closed.explicit_anchor,
        )
        _append_content(section, stack, root)


def _append_content(
    node: IRNode, stack: list[_OpenSection], root: list[IRNode]
) -> None:
    """Add *node* to the innermost open section's children, or to *root*."""
    if stack:
        stack[-1].children.append(node)
    else:
        root.append(node)


def _paragraph_node(
    token: _ParagraphToken, fn_map: dict[str, int] | None = None, *, math: ArithmatexConfig | None
) -> Paragraph:
    """Convert a paragraph token into a :class:`~ir.Paragraph` node."""
    # Trailing backslash on a line is a hard line break (CommonMark / pymdownx.escapeall).
    # Preserve it as <br> so the inline parser can detect it.  Only an odd run
    # breaks: in ``a\\\\`` the backslashes escape each other into one literal ``\\``.
    parts: list[str] = []
    for line in token.lines:
        stripped = line.strip()
        if _is_escaped(stripped, len(stripped)):
            parts.append(stripped[:-1] + "<br>")
        else:
            parts.append(stripped)
    text = _join_lines(parts, math)
    return Paragraph(children=_parse_inline(text, fn_map=fn_map, math=math))


def _join_lines(lines: list[str], math: ArithmatexConfig | None) -> str:
    """Join paragraph or list item *lines* with spaces, but keep line breaks inside inline math.

    A TeX ``%`` comment runs to the end of its line, so joining a formula's
    lines would comment out the rest of it.
    """
    text = "\n".join(lines)
    if math is None:
        return text.replace("\n", " ")
    out: list[str] = []
    last = 0
    for start, end in _inline_math_spans(text, math):
        out.append(text[last:start].replace("\n", " "))
        out.append(text[start:end])
        last = end
    out.append(text[last:].replace("\n", " "))
    return "".join(out)


# ── Anchor generation ─────────────────────────────────────────────────────────

_NON_WORD_RE = re.compile(r"[^\w\s-]")
_WHITESPACE_RE = re.compile(r"\s+")


def _make_anchor(text: str) -> str:
    """Convert heading text to a URL-safe fragment identifier.

    Follows MkDocs' default anchor-generation rules:
    - Lowercase
    - Strip non-word characters (keep ``-`` and word chars)
    - Replace whitespace runs with a single ``-``
    - Strip leading/trailing ``-``
    """
    anchor = text.lower()
    anchor = _NON_WORD_RE.sub("", anchor)
    anchor = _WHITESPACE_RE.sub("-", anchor.strip())
    return anchor.strip("-")
