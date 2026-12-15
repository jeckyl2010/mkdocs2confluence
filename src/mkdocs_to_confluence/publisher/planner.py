"""Planning helpers for the nav-driven publish pipeline."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from mkdocs_to_confluence.compiler.page import compile_page
from mkdocs_to_confluence.loader.config import ConfluenceConfig, MkDocsConfig
from mkdocs_to_confluence.loader.nav import NavNode
from mkdocs_to_confluence.loader.page import PageLoadError
from mkdocs_to_confluence.preprocess.frontmatter import _FRONT_MATTER_RE
from mkdocs_to_confluence.publisher.changelog import changelog_title
from mkdocs_to_confluence.publisher.digest import page_content_hash
from mkdocs_to_confluence.publisher.models import PageAction
from mkdocs_to_confluence.publisher.titles import (
    build_link_map,
    find_section_index,
    published_title,
    title_warnings,
)

if TYPE_CHECKING:
    from mkdocs_to_confluence.publisher.client import ConfluenceClient


class TitleConflictError(Exception):
    """Raised when two planned actions would write the same Confluence page."""


def _extract_ready_flag(raw: str | None) -> bool | None:
    """Return the ``ready`` value from front matter, or ``None`` if absent or *raw* is ``None``."""
    m = _FRONT_MATTER_RE.match(raw) if raw is not None else None
    if not m:
        return None
    try:
        fm: object = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        return None
    if not isinstance(fm, dict):
        return None
    val = fm.get("ready")
    if val is None:
        return None
    return bool(val)


def _find_page_or_unprefixed(
    client: ConfluenceClient, space_id: str, title: str, node: NavNode
) -> tuple[dict[str, Any] | None, str]:
    """Return the page titled *title*, else mk2conf's page under the unprefixed title, and its title.

    Before a page is first published under a new ``title_prefix`` it still
    has the title without it; that page counts only when mk2conf manages it.
    With no page found, the title returned is *title*.
    """
    existing = client.find_page(space_id, title)
    unprefixed = published_title(node.title)
    if existing is None and unprefixed != title:
        legacy = client.find_page(space_id, unprefixed)
        if legacy is not None and client.is_managed(str(legacy["id"])):
            return legacy, unprefixed
    return existing, title


def _read_source(page: NavNode) -> str | None:
    """Return *page*'s Markdown source, or ``None`` when it has no file or the file cannot be read."""
    if page.source_path is None:
        return None
    try:
        return page.source_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _is_skipped(page: NavNode) -> bool:
    """Return whether the planner skips *page* this run (``ready: false`` or unreadable)."""
    raw = _read_source(page)
    return raw is None or _extract_ready_flag(raw) is False


def _link_skipped_pages_to_current_titles(
    nodes: list[NavNode],
    client: ConfluenceClient,
    space_id: str,
    prefix: str,
    link_map: dict[str, str],
) -> None:
    """Point links to a page skipped this run at the title its Confluence page has now.

    A page is renamed to its prefixed title only when it is published, so
    while it is skipped it still has the unprefixed title.
    """
    for node in nodes:
        index_child = find_section_index(node) if node.is_section else None
        page = index_child if node.is_section else node
        if page is not None and page.docs_path is not None and _is_skipped(page):
            title = published_title(node.title, prefix)
            _, current = _find_page_or_unprefixed(client, space_id, title, node)
            if current != title:
                link_map[page.docs_path] = current
        if node.is_section:
            _link_skipped_pages_to_current_titles(
                [c for c in node.children if c is not index_child], client, space_id, prefix, link_map
            )


def _plan_skipped_page_action(
    node: NavNode,
    client: ConfluenceClient,
    *,
    space_id: str,
    title: str,
    parent_id: str | None,
) -> PageAction:
    """Build a skip action for a nav page that is not being published this run.

    Carries the existing page's ID so ``--prune`` keeps it: the page is still
    in ``nav:``, only skipped (``ready: false`` or a load error).
    """
    existing, _ = _find_page_or_unprefixed(client, space_id, title, node)
    return PageAction(
        node=node,
        title=title,
        action="skip",
        parent_id=parent_id,
        page_id=str(existing["id"]) if existing is not None else None,
    )


def _plan_compiled_page_action(
    node: NavNode,
    client: ConfluenceClient,
    *,
    space_id: str,
    title: str,
    parent_id: str | None,
    parent_is_folder: bool,
    xhtml: str,
    attachments: list[Path],
    docs_dir: Path,
    labels: tuple[str, ...],
    confluence_status: str | None,
    version_message: str | None,
    quiet: bool = False,
) -> PageAction:
    """Build the PageAction for a compiled page or section index."""
    existing = client.find_page(space_id, title)
    content_h = page_content_hash(xhtml, attachments, docs_dir)
    if (
        existing is not None
        and content_h is not None
        and client.get_content_hash(str(existing["id"])) == content_h
    ):
        if not quiet:
            print(f"  unchanged  '{title}'  (content unchanged)")
        return PageAction(
            node=node,
            title=title,
            action="skip",
            parent_id=parent_id,
            parent_is_folder=parent_is_folder,
            page_id=str(existing["id"]),
            confluence_status=confluence_status,
        )

    return PageAction(
        node=node,
        title=title,
        action="create" if existing is None else "update",
        parent_id=parent_id,
        parent_is_folder=parent_is_folder,
        xhtml=xhtml,
        attachments=attachments,
        labels=labels,
        confluence_status=confluence_status,
        version_message=version_message,
        page_id=str(existing["id"]) if existing is not None else None,
        version=(
            existing["version"]["number"] if existing is not None else None
        ),
        is_folder=False,
        content_hash=content_h,
    )


def _check_rename_conflicts(actions: list[PageAction], client: ConfluenceClient) -> None:
    """Stop before any write when a page that one action renames is another action's page.

    Under ``title_prefix``, a create renames mk2conf's page under its old,
    unprefixed title in place. When that old title is also another page's new
    title, both actions would write the same page and the other page's own
    page would be left behind for ``--prune`` to trash.
    """
    claimed = {a.title: a for a in actions if a.page_id is not None and not a.is_folder}
    for action in actions:
        if action.action != "create" or action.is_folder:
            continue
        old_title = published_title(action.node.title)
        other = claimed.get(old_title)
        if old_title == action.title or other is None or other.page_id is None:
            continue
        if client.is_managed(other.page_id):
            renamed = action.node.docs_path or action.title
            raise TitleConflictError(
                f"'{old_title}' is the new title of {other.node.docs_path or other.title} and the old"
                f" title of {renamed}, so both would write page {other.page_id}. If that page holds"
                f" {renamed}, rename it to '{action.title}' in Confluence, then publish again."
            )


def plan_publish(
    nav_nodes: list[NavNode],
    client: ConfluenceClient,
    config: MkDocsConfig,
    conf_config: ConfluenceConfig,
    *,
    space_id: str,
    quiet: bool = False,
    full_nav_nodes: list[NavNode] | None = None,
) -> tuple[list[PageAction], dict[str, str]]:
    """Build a publish plan for the entire nav tree.

    Section nodes become native Confluence folders so the hierarchy is
    preserved visually. The actual find-or-create for folders is deferred
    to execute time once parent folder IDs are known.

    ``full_nav_nodes``, when provided, is used to build the link map so that
    cross-section internal links resolve correctly even when publishing only a
    subset of the nav (e.g. ``--section``).
    """
    actions: list[PageAction] = []
    all_nodes = full_nav_nodes if full_nav_nodes is not None else nav_nodes
    prefix = conf_config.title_prefix
    link_map = build_link_map(all_nodes, prefix)
    if prefix:
        _link_skipped_pages_to_current_titles(all_nodes, client, space_id, prefix, link_map)
    for warning in title_warnings(all_nodes, prefix, changelog_title(config, conf_config)):
        print(f"  [warn] {warning}", file=sys.stderr)
    if not quiet:
        print("Planning...")
    _plan_nodes(
        nav_nodes, client, config, space_id, conf_config.parent_page_id, False, actions, link_map,
        prefix=prefix, quiet=quiet,
    )
    _check_rename_conflicts(actions, client)
    return actions, link_map


def _plan_nodes(
    nodes: list[NavNode],
    client: ConfluenceClient,
    config: MkDocsConfig,
    space_id: str,
    parent_id: str | None,
    parent_is_folder: bool,
    actions: list[PageAction],
    link_map: dict[str, str] | None = None,
    *,
    prefix: str = "",
    quiet: bool = False,
) -> None:
    for node in nodes:
        clean_title = published_title(node.title, prefix)
        if node.is_section:
            index_child = find_section_index(node)
            if index_child is not None:
                # Section has an index.md — compile it as the section landing page
                # (mirrors Material for MkDocs section index behaviour).
                ready = _extract_ready_flag(_read_source(index_child))
                if ready is not False and index_child.source_path is not None:
                    if not quiet:
                        print(f"  compiling  '{clean_title}'  (section index)")
                    try:
                        result = compile_page(
                            index_child, config, link_map, is_section_index=True, quiet=quiet
                        )
                        page_action = _plan_compiled_page_action(
                            node,
                            client,
                            space_id=space_id,
                            title=clean_title,
                            parent_id=parent_id,
                            parent_is_folder=parent_is_folder,
                            xhtml=result.xhtml,
                            attachments=result.attachments,
                docs_dir=config.docs_dir,
                            labels=result.labels,
                            confluence_status=result.confluence_status,
                            version_message=result.version_message,
                            quiet=quiet,
                        )
                        actions.append(page_action)
                        # Recurse remaining children — index.md is already consumed.
                        non_index = [c for c in node.children if c is not index_child]
                        _plan_nodes(
                            non_index,
                            client,
                            config,
                            space_id,
                            page_action.page_id if page_action.action == "skip" else None,
                            False,
                            actions,
                            link_map,
                            prefix=prefix,
                            quiet=quiet,
                        )
                        continue
                    except (PageLoadError, OSError) as exc:
                        print(
                            f"  [warn] '{clean_title}'  index.md load error ({exc}),"
                            " falling back to folder",
                            file=sys.stderr,
                        )
                # The landing page is still in nav:, so --prune must keep it.
                # A stand-in node (no children, no source file) neither
                # re-parents the section's children nor enters the page map.
                kept = _plan_skipped_page_action(
                    NavNode(title=node.title, docs_path=None, source_path=None, level=node.level),
                    client,
                    space_id=space_id,
                    title=clean_title,
                    parent_id=parent_id,
                )
                if kept.page_id is not None:
                    actions.append(kept)

            if not quiet:
                print(f"  compiling  '{clean_title}'  (folder)")
            # Folder find-or-create is deferred to execute_publish once the
            # parent folder ID is known (nested folders don't have a parent ID
            # yet at plan time).
            page_action = PageAction(
                node=node,
                title=clean_title,
                action="create",
                parent_id=parent_id,
                parent_is_folder=parent_is_folder,
                xhtml=None,
                is_folder=True,
                page_id=None,
            )
            actions.append(page_action)
            # Children will be placed under this folder's ID (resolved at execute)
            _plan_nodes(
                list(node.children), client, config, space_id, None, True, actions, link_map,
                prefix=prefix, quiet=quiet,
            )
        else:
            # Page node — read raw to check ready flag
            if _extract_ready_flag(_read_source(node)) is False:
                if not quiet:
                    print(f"  skipping   '{clean_title}'  (ready: false)")
                actions.append(
                    _plan_skipped_page_action(
                        node, client, space_id=space_id, title=clean_title, parent_id=parent_id
                    )
                )
                continue

            if not quiet:
                print(f"  compiling  '{clean_title}'")
            try:
                result = compile_page(node, config, link_map, quiet=quiet)
            except (PageLoadError, OSError) as exc:
                if not quiet:
                    print(f"  skipping   '{clean_title}'  (error: {exc})")
                actions.append(
                    _plan_skipped_page_action(
                        node, client, space_id=space_id, title=clean_title, parent_id=parent_id
                    )
                )
                continue

            page_action = _plan_compiled_page_action(
                node,
                client,
                space_id=space_id,
                title=clean_title,
                parent_id=parent_id,
                parent_is_folder=False,
                xhtml=result.xhtml,
                attachments=result.attachments,
                docs_dir=config.docs_dir,
                labels=result.labels,
                confluence_status=result.confluence_status,
                version_message=result.version_message,
                quiet=quiet,
            )
            actions.append(page_action)
