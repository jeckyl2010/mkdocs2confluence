"""Content digests that decide whether a page or an attachment must be republished."""

from __future__ import annotations

import hashlib
from pathlib import Path

from mkdocs_to_confluence.transforms.assets import make_attachment_name


def file_digest(path: Path) -> str:
    """Return the SHA-256 hex digest of the bytes in *path*.

    Raises
    ------
    OSError
        If *path* cannot be read.
    """
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def page_content_hash(xhtml: str, attachments: list[Path], docs_dir: Path) -> str | None:
    """Return the hash that says whether a page, attachments included, has changed.

    A page without attachments hashes its XHTML alone. With attachments, each
    one's name and content digest are folded in, so a changed file changes the
    hash even when the XHTML that references it does not.

    Returns ``None`` when an attachment cannot be read: an unknown hash never
    matches the stored one, so the page is published.
    """
    digest = hashlib.sha256(xhtml.encode())
    if not attachments:
        return digest.hexdigest()
    try:
        entries = sorted((make_attachment_name(p, docs_dir), file_digest(p)) for p in attachments)
    except OSError:
        return None
    for name, file_hash in entries:
        digest.update(f"\0{name}\0{file_hash}".encode())
    return digest.hexdigest()
