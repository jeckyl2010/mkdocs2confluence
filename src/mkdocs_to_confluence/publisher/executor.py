"""Execution helpers for the nav-driven publish pipeline."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mkdocs_to_confluence.publisher.client import ConfluenceError
from mkdocs_to_confluence.publisher.digest import file_digest
from mkdocs_to_confluence.publisher.models import DescendantPage, PageAction, PublishReport
from mkdocs_to_confluence.publisher.titles import published_title
from mkdocs_to_confluence.transforms.assets import make_attachment_name

if TYPE_CHECKING:
    from mkdocs_to_confluence.publisher.client import ConfluenceClient


def upload_assets(
    page_id: str,
    attachments: list[Path],
    docs_dir: Path,
    client: ConfluenceClient,
    *,
    quiet: bool = False,
) -> tuple[int, int, list[tuple[str, str]]]:
    """Upload attachments for one page sequentially."""
    pairs = [(make_attachment_name(p, docs_dir), p) for p in attachments]
    uploaded = 0
    skipped = 0
    errors: list[tuple[str, str]] = []

    # Fetch once; reuse across all uploads (read-only).
    existing = client.list_attachments(page_id)
    stored = client.get_attachment_hashes(page_id)
    current: dict[str, str] = {}

    for name, path in pairs:
        try:
            digest = file_digest(path)
        except OSError as exc:
            errors.append((name, str(exc)))
            continue
        # Skip upload when Confluence already holds this exact content.
        if name in existing and stored.get(name) == digest:
            if not quiet:
                print(f"        skipping   {name} (unchanged)")
            skipped += 1
            current[name] = digest
            continue

        if not quiet:
            print(f"        uploading  {name}")
        try:
            client.upload_attachment(page_id, path, name, existing)
            uploaded += 1
            current[name] = digest
        except Exception as exc:
            errors.append((name, str(exc)))

    if current != stored:
        try:
            client.set_attachment_hashes(page_id, current)
        except Exception as exc:
            print(
                f"  [warn] could not store attachment hashes on page {page_id!r}: {exc}"
                " — unchanged attachments will be uploaded again next run",
                file=sys.stderr,
            )

    return uploaded, skipped, errors


def _find_legacy_page(
    action: PageAction,
    client: ConfluenceClient,
    space_id: str,
) -> dict[str, Any] | None:
    """Return the page this action may rename in place, or ``None``.

    That is the page still published under the title without ``title_prefix``,
    and only when mk2conf created it and it sits under this page's parent.
    A same-titled page anywhere else may belong to someone else, and a page
    whose folder was recreated under the prefixed title is recreated too.
    """
    legacy_title = published_title(action.node.title)
    if legacy_title == action.title:
        return None
    legacy = client.find_page(space_id, legacy_title)
    if legacy is None:
        return None
    if action.parent_id is None or str(legacy.get("parentId")) != action.parent_id:
        print(
            f"  [note] not renaming '{legacy_title}' to '{action.title}':"
            " it is not under the expected parent",
            file=sys.stderr,
        )
        return None
    if not client.is_managed(str(legacy["id"])):
        print(
            f"  [note] not renaming '{legacy_title}' to '{action.title}':"
            " mk2conf did not create it",
            file=sys.stderr,
        )
        return None
    return legacy


def _uses_stub_page(action: PageAction, root_page_id: str | None) -> bool:
    """Return whether a folder action's parent is a page, so a stub page stands in.

    Confluence folders cannot be nested under pages (e.g. a section-index page).
    """
    return not (action.parent_is_folder or action.parent_id == root_page_id)


def _find_existing_folder(
    action: PageAction,
    client: ConfluenceClient,
    space_id: str,
    root_page_id: str | None,
) -> str | None:
    """Return the ID of the folder, or stub page, a folder action reuses (read-only)."""
    if _uses_stub_page(action, root_page_id):
        existing = client.find_page(space_id, action.title)
        return str(existing["id"]) if existing is not None else None
    # Parent is a Confluence folder, or this is a top-level section
    # directly under the configured root page — use native folder API.
    if action.parent_id is None:
        return None
    try:
        existing_folder = client.find_folder_under(
            action.parent_id,
            action.title,
            parent_is_folder=action.parent_is_folder,
        )
    except Exception as find_exc:
        print(
            f"  [warn] find_folder_under failed "
            f"(parent_id={action.parent_id}): {find_exc}",
            file=sys.stderr,
        )
        return None
    return str(existing_folder["id"]) if existing_folder is not None else None


def _execute_folder_action(
    action: PageAction,
    client: ConfluenceClient,
    space_id: str,
    root_page_id: str | None,
    report: PublishReport,
    *,
    quiet: bool = False,
) -> None:
    """Handle folder create/find for a single folder action."""
    if action.page_id is not None:
        # Already found at plan time — reuse.
        report.updated += 1
        return
    stub = _uses_stub_page(action, root_page_id)
    if stub:
        action.is_folder = False
    existing_id = _find_existing_folder(action, client, space_id, root_page_id)
    if existing_id is not None:
        action.page_id = existing_id
        report.updated += 1
    elif not stub:
        folder_parent = (
            action.parent_id if action.parent_is_folder else None
        )
        folder = client.create_folder(
            space_id, action.title, parent_id=folder_parent
        )
        action.page_id = str(folder["id"])
        report.created += 1
        if not quiet:
            print(
                f"         folder id={action.page_id}"
                f"  parent_id={action.parent_id}"
                f"  parent_is_folder={action.parent_is_folder}"
            )
    else:
        stub_page = client.create_page(
            space_id, action.title, "", parent_id=action.parent_id,
        )
        action.page_id = str(stub_page["id"])
        report.created += 1


def _execute_page_action(
    action: PageAction,
    client: ConfluenceClient,
    space_id: str,
    report: PublishReport,
) -> None:
    """Handle create/update (with stale fallback) for a single page action."""
    legacy = _find_legacy_page(action, client, space_id) if action.action == "create" else None
    if legacy is not None:
        # title_prefix migration: rename the unprefixed page in place so it
        # keeps its ID, history, comments and inbound links.
        action.page_id = str(legacy["id"])
        client.update_page(
            action.page_id,
            action.title,
            action.xhtml or "",
            legacy["version"]["number"] + 1,
            parent_id=action.parent_id,
            version_message=action.version_message,
        )
        report.updated += 1
        print(f"         renamed '{published_title(action.node.title)}' → '{action.title}'  (id={action.page_id})")
    elif action.action == "create":
        page = client.create_page(
            space_id,
            action.title,
            action.xhtml or "",
            parent_id=action.parent_id,
        )
        action.page_id = str(page["id"])
        report.created += 1
        try:
            client.stamp_managed(action.page_id)
        except Exception:
            pass  # non-fatal
    elif action.action == "update":
        if action.page_id is None or action.version is None:
            raise RuntimeError(
                f"Update action for '{action.title}' is missing page_id or version"
            )
        try:
            client.update_page(
                action.page_id,
                action.title,
                action.xhtml or "",
                action.version + 1,
                parent_id=action.parent_id,
                version_message=action.version_message,
            )
            report.updated += 1
        except ConfluenceError as upd_exc:
            err = str(upd_exc)
            # 404 = page deleted; 400 "another space" = stale page_id
            # from a different Confluence space. Both mean the existing
            # page can't be updated — fall back to create a fresh one.
            is_stale = "HTTP 404" in err or (
                "HTTP 400" in err and "another space" in err.lower()
            )
            if not is_stale:
                raise
            print(
                f"  [warn] update failed ({err[:80].strip()}) —"
                " stale page_id; falling back to create",
                file=sys.stderr,
            )
            action.page_id = None
            page = client.create_page(
                space_id,
                action.title,
                action.xhtml or "",
                parent_id=action.parent_id,
            )
            action.page_id = str(page["id"])
            report.created += 1
            try:
                client.stamp_managed(action.page_id)
            except Exception:
                pass  # non-fatal


def _wire_children(
    action: PageAction,
    action_by_node: dict[int, PageAction],
) -> None:
    """Propagate a section's resolved page_id to all its direct children."""
    if action.page_id is None:
        return
    for child_node in action.node.children:
        child_action = action_by_node.get(id(child_node))
        if child_action is not None:
            child_action.parent_id = action.page_id
            child_action.parent_is_folder = action.is_folder


def _apply_page_presentation(
    action: PageAction,
    client: ConfluenceClient,
    *,
    full_width: bool,
    space_key: str | None = None,
    suppress_full_width_errors: bool = False,
) -> None:
    """Apply page status and full-width presentation updates."""
    if action.page_id and action.confluence_status and not action.is_folder:
        try:
            print(f"  [status] setting '{action.confluence_status}' on page {action.page_id!r}...")
            client.set_page_status(action.page_id, action.confluence_status, space_key=space_key)
            print("  [status] ok")
        except Exception as exc:
            # Always print status errors — user configured status explicitly
            print(f"  [warn] could not set page status '{action.confluence_status}': {exc}")

    # Set full-width LAST — Confluence's state/label PUTs can reset the appearance property.
    if full_width and action.page_id and not action.is_folder:
        try:
            client.set_page_full_width(action.page_id)
        except Exception as exc:
            if not suppress_full_width_errors:
                print(f"  [warn] could not set full-width on page {action.page_id!r}: {exc}")


def _post_process_action(
    action: PageAction,
    client: ConfluenceClient,
    *,
    full_width: bool,
    docs_dir: Path,
    report: PublishReport,
    space_key: str | None = None,
    quiet: bool = False,
) -> None:
    """Run all non-fatal post-create/update work for a single action."""
    # Apply labels (tags) from front matter — non-fatal on failure, but warn:
    # labels are user-configured, so a silent failure would be confusing.
    if action.page_id and action.labels and not action.is_folder:
        try:
            client.set_page_labels(action.page_id, action.labels)
        except Exception as exc:
            print(
                f"  [warn] could not set labels on page {action.page_id!r}: {exc}",
                file=sys.stderr,
            )

    _apply_page_presentation(
        action,
        client,
        full_width=full_width,
        space_key=space_key,
        suppress_full_width_errors=True,
    )

    # Upload assets — skip files whose content Confluence already holds.
    asset_errors: list[tuple[str, str]] = []
    if action.page_id and action.attachments:
        uploaded, asset_skipped, asset_errors = upload_assets(
            action.page_id, action.attachments, docs_dir, client, quiet=quiet
        )
        report.assets_uploaded += uploaded
        report.assets_skipped += asset_skipped
        for name, msg in asset_errors:
            report.errors.append((f"{action.title} / {name}", msg))

    # Store the content hash only once the page and all its attachments are in
    # Confluence; after a failed upload the next run must not skip the page.
    if action.page_id and action.content_hash and action.action in ("create", "update") and not asset_errors:
        try:
            client.set_content_hash(action.page_id, action.content_hash)
        except Exception:
            pass  # non-fatal: the next run republishes the page


def execute_publish(
    plan: list[PageAction],
    client: ConfluenceClient,
    *,
    dry_run: bool = False,
    space_id: str,
    space_key: str | None = None,
    docs_dir: Path,
    full_width: bool = True,
    root_page_id: str | None = None,
    prune: bool = False,
    keep_page_ids: frozenset[str] = frozenset(),
    quiet: bool = False,
) -> PublishReport:
    """Execute the publish plan.

    ``--prune`` keeps the pages the plan publishes or keeps and *keep_page_ids*.
    """
    report = PublishReport()

    if dry_run:
        report.skipped = sum(1 for a in plan if a.action == "skip")
        report.created = sum(1 for a in plan if a.action == "create")
        report.updated = sum(1 for a in plan if a.action == "update")
        return report

    # Index: nav node id → PageAction, used to wire child parent_ids after
    # each section is created/updated.
    action_by_node: dict[int, PageAction] = {id(a.node): a for a in plan}

    active = [a for a in plan if a.action != "skip"]
    total = len(active)
    if not quiet:
        print(f"\nPublishing {total} page(s)...")
    counter = 0

    for action in plan:
        if action.action == "skip":
            report.skipped += 1
            _apply_page_presentation(action, client, full_width=full_width, space_key=space_key)
            continue

        counter += 1
        if not quiet:
            print(f"  [{counter}/{total}] {action.action:<6}  '{action.title}'")

        try:
            if action.is_folder:
                _execute_folder_action(action, client, space_id, root_page_id, report, quiet=quiet)
            else:
                _execute_page_action(action, client, space_id, report)
        except Exception as exc:
            report.errors.append((action.title, str(exc)))
            # Do NOT `continue` — all post-execute blocks below are guarded by
            # action.page_id checks, so they are safely skipped on failure.
            # Critically, child parent_id wiring must still run for section
            # pages whose children were planned with parent_id=None.

        if action.node.is_section and action.page_id:
            _wire_children(action, action_by_node)

        _post_process_action(
            action, client,
            full_width=full_width, docs_dir=docs_dir, space_key=space_key, report=report, quiet=quiet,
        )

    if prune and root_page_id:
        _prune_orphans(client, root_page_id, published_page_ids(plan) | keep_page_ids, report, quiet=quiet)

    return report


def resolve_existing_page_ids(
    plan: list[PageAction],
    client: ConfluenceClient,
    *,
    space_id: str,
    root_page_id: str | None,
) -> None:
    """Fill in the page IDs ``execute_publish`` would reuse, using read-only calls only.

    Mirrors execution for the ``--dry-run --prune`` preview: a create renamed
    in place under ``title_prefix``, and a folder action that reuses an
    existing folder or page, get their ID only while the plan runs.
    """
    action_by_node: dict[int, PageAction] = {id(a.node): a for a in plan}
    for action in plan:
        if action.action == "skip":
            continue
        if action.page_id is None:
            if action.is_folder:
                if _uses_stub_page(action, root_page_id):
                    action.is_folder = False
                action.page_id = _find_existing_folder(action, client, space_id, root_page_id)
            elif action.action == "create":
                legacy = _find_legacy_page(action, client, space_id)
                if legacy is not None:
                    action.page_id = str(legacy["id"])
        if action.node.is_section and action.page_id:
            _wire_children(action, action_by_node)


def published_page_ids(plan: list[PageAction]) -> set[str]:
    """Return the Confluence IDs the plan publishes or keeps (prune must spare them)."""
    return {a.page_id for a in plan if a.page_id}


def find_orphan_pages(
    client: ConfluenceClient,
    root_page_id: str,
    published_ids: set[str],
) -> list[DescendantPage]:
    """Return managed pages under *root_page_id* that are not in *published_ids*.

    Read-only.  Raises when the descendant tree cannot be fetched completely,
    so prune never acts on a partial tree.  A page whose managed flag cannot
    be read is left alone.
    """
    orphans: list[DescendantPage] = []
    for page in client.get_descendant_pages(root_page_id):
        if page.id in published_ids:
            continue
        try:
            managed = client.is_managed(page.id)
        except Exception as exc:
            print(f"  [warn] prune: could not check page {page.id} — {exc}", file=sys.stderr)
            continue
        if managed:
            orphans.append(page)
    return orphans


def _prune_orphans(
    client: ConfluenceClient,
    root_page_id: str,
    published_ids: set[str],
    report: PublishReport,
    *,
    quiet: bool = False,
) -> None:
    """Trash managed descendant pages that are no longer in the publish plan."""
    try:
        orphans = find_orphan_pages(client, root_page_id, published_ids)
    except Exception as exc:
        print(f"  [warn] prune: could not fetch descendants — {exc}", file=sys.stderr)
        return

    if not orphans:
        return

    if not quiet:
        print(f"\nPruning {len(orphans)} orphaned page(s)...")
    for page in orphans:
        try:
            client.delete_page(page.id)
            report.pruned += 1
            if not quiet:
                print(f"  trashed  '{page.title}'  (id={page.id})")
        except Exception as exc:
            print(f"  [warn] prune: failed to delete page {page.id} — {exc}", file=sys.stderr)
