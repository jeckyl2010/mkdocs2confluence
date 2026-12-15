"""Tests for confluence.title_prefix and the published-title fixes it exposed (issue #59)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mkdocs_to_confluence.loader.config import ConfigError, ConfluenceConfig, MkDocsConfig, load_config
from mkdocs_to_confluence.loader.nav import NavNode
from mkdocs_to_confluence.publisher.changelog import publish_changelog
from mkdocs_to_confluence.publisher.executor import execute_publish
from mkdocs_to_confluence.publisher.models import PageAction
from mkdocs_to_confluence.publisher.planner import plan_publish
from mkdocs_to_confluence.publisher.titles import (
    build_link_map,
    published_title,
    title_warnings,
)

PREFIX = "Acme — "

# ── Helpers ───────────────────────────────────────────────────────────────────


def _conf(prefix: str = "", **kwargs: object) -> ConfluenceConfig:
    return ConfluenceConfig(
        base_url="https://example.atlassian.net",
        space_key="TECH",
        email="user@example.com",
        token="tok",
        parent_page_id="ROOT",
        title_prefix=prefix,
        **kwargs,  # type: ignore[arg-type]
    )


def _config(docs: Path) -> MkDocsConfig:
    return MkDocsConfig(site_name="T", docs_dir=docs, repo_url=None, edit_uri=None, nav=None)


def _page(docs: Path, rel: str, title: str, body: str = "Body.\n", level: int = 0) -> NavNode:
    src = docs / rel
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(body, encoding="utf-8")
    return NavNode(title=title, docs_path=rel, source_path=src, level=level)


def _section(title: str, *children: NavNode) -> NavNode:
    return NavNode(title=title, docs_path=None, source_path=None, level=0, children=children)


def _plan_client() -> MagicMock:
    client = MagicMock()
    client.find_page.return_value = None
    return client


def _write_yml(tmp_path: Path, conf_extra: str) -> Path:
    (tmp_path / "docs").mkdir(exist_ok=True)
    yml = tmp_path / "mkdocs.yml"
    yml.write_text(
        "site_name: Test\n"
        "confluence:\n"
        "  base_url: https://example.atlassian.net\n"
        "  space_key: TECH\n"
        "  email: user@example.com\n"
        "  token: tok\n" + conf_extra,
        encoding="utf-8",
    )
    return yml


# ── Config validation ─────────────────────────────────────────────────────────


def test_title_prefix_defaults_to_empty(tmp_path: Path) -> None:
    conf = load_config(_write_yml(tmp_path, "")).confluence
    assert conf is not None and conf.title_prefix == ""


def test_title_prefix_keeps_trailing_space(tmp_path: Path) -> None:
    conf = load_config(_write_yml(tmp_path, '  title_prefix: "Acme — "\n')).confluence
    assert conf is not None and conf.title_prefix == "Acme — "


@pytest.mark.parametrize("value", ["42", "[a, b]"])
def test_title_prefix_rejects_non_strings(tmp_path: Path, value: str) -> None:
    with pytest.raises(ConfigError, match="must be a string"):
        load_config(_write_yml(tmp_path, f"  title_prefix: {value}\n"))


# ── published_title / link map ────────────────────────────────────────────────


def test_published_title_applies_prefix_after_resolving_icons() -> None:
    assert published_title(":material-star: Icon Page", PREFIX) == "Acme — ★ Icon Page"
    assert published_title("  Plain  ") == "Plain"


def test_link_map_points_section_index_at_section_title(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    section = _section(
        "Getting Started",
        _page(docs, "getting-started/index.md", "Overview", level=1),
        _page(docs, "getting-started/installation.md", "Installation", level=1),
    )
    assert build_link_map([section]) == {
        "getting-started/index.md": "Getting Started",
        "getting-started/installation.md": "Installation",
    }
    assert build_link_map([section], PREFIX) == {
        "getting-started/index.md": "Acme — Getting Started",
        "getting-started/installation.md": "Acme — Installation",
    }


# ── plan_publish: titles ──────────────────────────────────────────────────────


def _three_kinds(docs: Path) -> list[NavNode]:
    """A page, a section with index.md, and a section without one."""
    return [
        _page(docs, "home.md", "Home"),
        _section(
            "Getting Started",
            _page(docs, "getting-started/index.md", "Overview", level=1),
            _page(docs, "getting-started/installation.md", "Installation", level=1),
        ),
        _section("Reference", _page(docs, "reference/api.md", "API", level=1)),
    ]


def test_plan_prefixes_page_folder_and_section_index_titles(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    plan, _ = plan_publish(_three_kinds(docs), _plan_client(), _config(docs), _conf(PREFIX), space_id="42", quiet=True)

    assert [(a.title, a.is_folder) for a in plan] == [
        ("Acme — Home", False),
        ("Acme — Getting Started", False),
        ("Acme — Installation", False),
        ("Acme — Reference", True),
        ("Acme — API", False),
    ]


def test_plan_without_prefix_keeps_nav_titles(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    plan, _ = plan_publish(_three_kinds(docs), _plan_client(), _config(docs), _conf(), space_id="42", quiet=True)

    assert [a.title for a in plan] == ["Home", "Getting Started", "Installation", "Reference", "API"]


def test_plan_looks_up_prefixed_title_for_skipped_page(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    node = _page(docs, "draft.md", "Draft", body="---\nready: false\n---\n# Draft\n")
    client = MagicMock()
    client.find_page.side_effect = lambda sid, title: {"id": "7"} if title == "Acme — Draft" else None

    plan, _ = plan_publish([node], client, _config(docs), _conf(PREFIX), space_id="42", quiet=True)

    assert plan[0].action == "skip"
    assert plan[0].title == "Acme — Draft"
    assert plan[0].page_id == "7"


@pytest.mark.parametrize(("managed", "expected_id"), [(True, "8"), (False, None)])
def test_skipped_page_keeps_managed_unprefixed_page(tmp_path: Path, managed: bool, expected_id: str | None) -> None:
    """A not-ready page not yet renamed keeps its unprefixed page out of --prune."""
    docs = tmp_path / "docs"
    node = _page(docs, "draft.md", "Draft", body="---\nready: false\n---\n# Draft\n")
    client = MagicMock()
    client.find_page.side_effect = lambda sid, title: {"id": "8"} if title == "Draft" else None
    client.is_managed.return_value = managed

    plan, _ = plan_publish([node], client, _config(docs), _conf(PREFIX), space_id="42", quiet=True)

    assert plan[0].page_id == expected_id


# ── Links equal published titles (regressions) ────────────────────────────────


def _linking_nav(docs: Path) -> list[NavNode]:
    return [
        _page(
            docs,
            "home.md",
            "Home",
            body="See [start](getting-started/index.md) and [icons](icon.md) and [x](plain.md).\n",
        ),
        _section(
            "Getting Started",
            _page(docs, "getting-started/index.md", "Overview", level=1),
        ),
        _page(docs, "icon.md", ":material-star: Icon Page"),
        _page(docs, "plain.md", "Plain"),
    ]


def test_link_to_section_index_uses_published_section_title(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    plan, _ = plan_publish(_linking_nav(docs), _plan_client(), _config(docs), _conf(), space_id="42", quiet=True)
    home = plan[0].xhtml or ""

    assert 'ri:content-title="Getting Started"' in home
    assert 'ri:content-title="Overview"' not in home


def test_link_to_icon_titled_page_uses_published_title(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    plan, _ = plan_publish(_linking_nav(docs), _plan_client(), _config(docs), _conf(), space_id="42", quiet=True)
    home = plan[0].xhtml or ""
    icon_action = next(a for a in plan if a.node.docs_path == "icon.md")

    assert icon_action.title == "★ Icon Page"
    assert f'ri:content-title="{icon_action.title}"' in home
    assert ":material-star:" not in home


def test_every_link_title_is_a_published_title_with_prefix(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    plan, _ = plan_publish(_linking_nav(docs), _plan_client(), _config(docs), _conf(PREFIX), space_id="42", quiet=True)
    home = plan[0].xhtml or ""
    published = {a.title for a in plan}

    for title in ("Acme — Getting Started", "Acme — ★ Icon Page", "Acme — Plain"):
        assert title in published
        assert f'ri:content-title="{title}"' in home


def test_section_preview_links_to_section_index_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Preview shares the link map, so its page links resolve by the same titles."""
    docs = tmp_path / "docs"
    (docs / "guide").mkdir(parents=True)
    (docs / "guide" / "index.md").write_text("# Overview\n", encoding="utf-8")
    (docs / "guide" / "setup.md").write_text("See [the guide](index.md).\n", encoding="utf-8")
    yml = _write_yml(
        tmp_path, "nav:\n  - Guide:\n      - Overview: guide/index.md\n      - Setup: guide/setup.md\n"
    )
    monkeypatch.setattr("webbrowser.open", lambda url: True)
    from mkdocs_to_confluence.cli import main

    main(["preview", "--config", str(yml), "--section", "Guide", "--out", str(tmp_path / "site" / "toc.html")])

    assert 'href="index.html"' in (tmp_path / "site" / "setup.html").read_text(encoding="utf-8")


def test_link_to_skipped_page_uses_its_current_unprefixed_title(tmp_path: Path) -> None:
    """On the first prefixed run a skipped page keeps its old title, so links must use it."""
    docs = tmp_path / "docs"
    nav = [
        _page(docs, "home.md", "Home", body="See [the guide](guide.md).\n"),
        _page(docs, "guide.md", "Guide", body="---\nready: false\n---\n\n# Guide\n"),
        _section("Admin", _page(docs, "admin/index.md", "Overview", body="---\nready: false\n---\n", level=1)),
        _page(docs, "about.md", "About", body="See [admin](admin/index.md).\n"),
    ]
    old_pages = {"Guide": {"id": "7", "version": {"number": 1}}, "Admin": {"id": "8", "version": {"number": 1}}}
    client = _plan_client()
    client.find_page.side_effect = lambda sid, title: old_pages.get(title)
    client.is_managed.return_value = True

    plan, link_map = plan_publish(nav, client, _config(docs), _conf(PREFIX), space_id="42", quiet=True)

    by_title = {a.title: a for a in plan}
    assert 'ri:content-title="Guide"' in (by_title["Acme — Home"].xhtml or "")
    assert 'ri:content-title="Admin"' in (by_title["Acme — About"].xhtml or "")
    assert link_map["guide.md"] == "Guide" and link_map["home.md"] == "Acme — Home"


def test_undecodable_unselected_page_does_not_stop_planning(tmp_path: Path) -> None:
    """A file outside the selection with invalid UTF-8 must not stop the selected page."""
    docs = tmp_path / "docs"
    home = _page(docs, "home.md", "Home", body="# Home\n")
    broken = _page(docs, "broken.md", "Broken")
    (docs / "broken.md").write_bytes(b"\xff\xfe not utf-8")
    client = _plan_client()
    client.find_page.return_value = None

    plan, _ = plan_publish(
        [home], client, _config(docs), _conf(PREFIX), space_id="42", quiet=True, full_nav_nodes=[home, broken]
    )

    assert [a.title for a in plan] == ["Acme — Home"]


# ── Title warnings ────────────────────────────────────────────────────────────


def test_duplicate_final_titles_are_named_in_a_warning(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    nav = [
        _section("Guide", _page(docs, "guide/setup.md", "Setup", level=1)),
        _section("Admin", _page(docs, "admin/setup.md", "Setup", level=1)),
    ]
    warnings = title_warnings(nav, PREFIX)

    assert len(warnings) == 1
    assert "'Acme — Setup'" in warnings[0]
    assert "guide/setup.md" in warnings[0] and "admin/setup.md" in warnings[0]


def test_section_index_and_folder_titles_count_as_duplicates(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    nav = [
        _section("Guide", _page(docs, "guide/index.md", "Overview", level=1)),
        _section("Guide", _page(docs, "other/a.md", "A", level=1)),
    ]
    warnings = title_warnings(nav)

    assert len(warnings) == 1
    assert "guide/index.md" in warnings[0] and "section 'Guide'" in warnings[0]


def test_icon_resolution_can_create_a_duplicate(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    nav = [_page(docs, "a.md", ":star: Top"), _page(docs, "b.md", "★ Top")]
    assert len(title_warnings(nav)) == 1


def test_overlong_title_warns(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    nav = [_page(docs, "a.md", "x" * 250)]
    assert title_warnings(nav) == []
    warnings = title_warnings(nav, PREFIX)
    assert len(warnings) == 1 and "257 characters" in warnings[0]


def test_plan_publish_prints_duplicate_warning_without_failing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docs = tmp_path / "docs"
    nav = [_page(docs, "a.md", "Same"), _page(docs, "b.md", "Same")]

    plan, _ = plan_publish(nav, _plan_client(), _config(docs), _conf(), space_id="42", quiet=True)

    assert len(plan) == 2
    assert "[warn] 2 pages publish as 'Same'" in capsys.readouterr().err


def test_nav_page_sharing_the_changelog_title_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """publish_changelog finds its page by title, so a nav page with that title is overwritten."""
    docs = tmp_path / "docs"
    nav = [_page(docs, "news.md", "What's New")]
    (docs / "CHANGELOG.md").write_text("## 2026-12-01\n\nChange.\n", encoding="utf-8")

    plan_publish(
        nav, _plan_client(), _config(docs), _conf(changelog_file="CHANGELOG.md"), space_id="42", quiet=True
    )

    err = capsys.readouterr().err
    assert "[warn] 2 pages publish as 'What's New'" in err
    assert "news.md" in err and "the changelog" in err


def test_overlong_changelog_title_warns(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "CHANGELOG.md").write_text(f"---\ntitle: {'x' * 250}\n---\n\nChange.\n", encoding="utf-8")

    plan_publish(
        [], _plan_client(), _config(docs), _conf(PREFIX, changelog_file="CHANGELOG.md"), space_id="42", quiet=True
    )

    assert "title of the changelog is 257 characters" in capsys.readouterr().err


def test_dry_run_warns_when_nav_page_shares_the_changelog_title(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "news.md").write_text("# News\n", encoding="utf-8")
    (docs / "CHANGELOG.md").write_text("## 2026-12-01\n\nChange.\n", encoding="utf-8")
    yml = _write_yml(tmp_path, "  changelog: CHANGELOG.md\nnav:\n  - \"What's New\": news.md\n")
    from mkdocs_to_confluence.cli import main

    main(["publish", "--config", str(yml), "--dry-run"])

    assert "2 pages publish as 'What's New'" in capsys.readouterr().err


# ── Migration: rename in place ────────────────────────────────────────────────


def _exec_client(pages: dict[str, dict[str, object]], managed: set[str]) -> MagicMock:
    client = MagicMock()
    counter = {"n": 500}

    def _new(*_args: object, **_kwargs: object) -> dict[str, object]:
        counter["n"] += 1
        return {"id": str(counter["n"])}

    client.find_page.side_effect = lambda sid, title: pages.get(title)
    client.is_managed.side_effect = lambda pid: pid in managed
    client.create_page.side_effect = _new
    client.create_folder.side_effect = _new
    client.find_folder_under.return_value = None
    client.find_folder_in_space.return_value = None
    client.list_attachments.return_value = {}
    return client


def _create_action(node: NavNode, title: str, parent: str | None = "ROOT") -> PageAction:
    return PageAction(node=node, title=title, action="create", parent_id=parent, xhtml="<p>x</p>")


def _execute(plan: list[PageAction], client: MagicMock, docs: Path) -> object:
    return execute_publish(
        plan, client, space_id="42", docs_dir=docs, full_width=False, root_page_id="ROOT", quiet=True
    )


def test_managed_unprefixed_page_is_renamed_in_place(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    node = _page(docs, "home.md", "Home")
    client = _exec_client({"Home": {"id": "11", "parentId": "ROOT", "version": {"number": 4}}}, managed={"11"})
    action = _create_action(node, "Acme — Home")

    report = _execute([action], client, docs)

    client.create_page.assert_not_called()
    client.update_page.assert_called_once()
    args, kwargs = client.update_page.call_args
    assert args[:2] == ("11", "Acme — Home")
    assert args[3] == 5
    assert kwargs["parent_id"] == "ROOT"
    assert action.page_id == "11"
    assert report.updated == 1 and report.created == 0  # type: ignore[attr-defined]


def test_without_prefix_create_does_not_rename(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    node = _page(docs, "home.md", "Home")
    client = _exec_client({"Home": {"id": "11", "parentId": "ROOT", "version": {"number": 4}}}, managed={"11"})

    _execute([_create_action(node, "Home")], client, docs)

    client.update_page.assert_not_called()
    client.create_page.assert_called_once()


def test_unmanaged_unprefixed_page_is_not_touched(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    node = _page(docs, "home.md", "Home")
    client = _exec_client({"Home": {"id": "11", "parentId": "ROOT", "version": {"number": 4}}}, managed=set())

    _execute([_create_action(node, "Acme — Home")], client, docs)

    client.update_page.assert_not_called()
    client.create_page.assert_called_once()
    assert client.create_page.call_args.args[1] == "Acme — Home"


def test_managed_page_elsewhere_in_space_is_not_renamed(tmp_path: Path) -> None:
    """Another project's managed 'Home' must not be taken over."""
    docs = tmp_path / "docs"
    node = _page(docs, "home.md", "Home")
    client = _exec_client({"Home": {"id": "11", "parentId": "OTHER", "version": {"number": 4}}}, managed={"11"})

    _execute([_create_action(node, "Acme — Home")], client, docs)

    client.update_page.assert_not_called()
    client.create_page.assert_called_once()


def test_page_at_space_root_without_parent_is_not_renamed(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    node = _page(docs, "home.md", "Home")
    client = _exec_client({"Home": {"id": "11", "parentId": None, "version": {"number": 4}}}, managed={"11"})

    _execute([_create_action(node, "Acme — Home", parent=None)], client, docs)

    client.update_page.assert_not_called()


def test_page_in_a_recreated_folder_is_recreated(tmp_path: Path) -> None:
    """Folders cannot be renamed, so a page in the old folder is not under the new parent."""
    docs = tmp_path / "docs"
    child = _page(docs, "guide/a.md", "A", level=1)
    section = _section("Guide", child)
    client = _exec_client(
        {"A": {"id": "21", "parentId": "OLD-FOLDER", "version": {"number": 2}}}, managed={"21"}
    )
    folder = PageAction(node=section, title="Acme — Guide", action="create", parent_id="ROOT", is_folder=True)
    page = _create_action(child, "Acme — A", parent=None)

    _execute([folder, page], client, docs)

    client.update_page.assert_not_called()
    assert client.create_page.call_args.args[1] == "Acme — A"
    assert client.create_page.call_args.kwargs["parent_id"] == folder.page_id


def _conflict_yml(tmp_path: Path) -> Path:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (docs / "acme-guide.md").write_text("# Acme guide\n", encoding="utf-8")
    return _write_yml(
        tmp_path,
        "  parent_page_id: ROOT\n"
        '  title_prefix: "Acme — "\n'
        "nav:\n"
        "  - Guide: guide.md\n"
        '  - "Acme — Guide": acme-guide.md\n',
    )


def test_prefix_rename_onto_another_pages_old_title_stops_before_writing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """'Guide' becomes 'Acme — Guide', the old title of the page 'Acme — Guide' renames."""
    from unittest.mock import patch

    from mkdocs_to_confluence.cli import main
    from mkdocs_to_confluence.publisher.models import DescendantPage

    yml = _conflict_yml(tmp_path)
    pages = {
        "Guide": {"id": "1", "parentId": "ROOT", "version": {"number": 1}},
        "Acme — Guide": {"id": "2", "parentId": "ROOT", "version": {"number": 1}},
    }
    client = _exec_client(pages, managed={"1", "2"})
    client.__enter__ = MagicMock(return_value=client)
    client.__exit__ = MagicMock(return_value=False)
    client.get_space_id_from_page.return_value = "42"
    client.get_content_hash.return_value = None
    client.get_descendant_pages.return_value = [DescendantPage("1", "Guide"), DescendantPage("2", "Acme — Guide")]

    with patch("mkdocs_to_confluence.publisher.client.ConfluenceClient", return_value=client), \
         pytest.raises(SystemExit) as exc_info:
        main(["publish", "--config", str(yml), "--prune"])

    assert exc_info.value.code == 1
    assert "both would write page 2" in capsys.readouterr().err
    for write_call in (client.update_page, client.create_page, client.delete_page, client.create_folder):
        write_call.assert_not_called()


# ── Changelog ─────────────────────────────────────────────────────────────────


def test_changelog_page_title_gets_prefix(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "CHANGELOG.md").write_text("## 2026-12-01\n\nChange.\n", encoding="utf-8")
    client = MagicMock()
    client.find_page.return_value = None
    client.create_page.return_value = {"id": "9"}

    publish_changelog(_config(docs), _conf(PREFIX, changelog_file="CHANGELOG.md"), client, "42", quiet=True)

    client.find_page.assert_called_once_with("42", "Acme — What's New")
    assert client.create_page.call_args.args[1] == "Acme — What's New"


# ── Dry run ───────────────────────────────────────────────────────────────────


def test_dry_run_shows_final_titles(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    docs = tmp_path / "docs"
    (docs / "getting-started").mkdir(parents=True)
    (docs / "getting-started" / "index.md").write_text("# Overview\n", encoding="utf-8")
    (docs / "getting-started" / "installation.md").write_text("# Install\n", encoding="utf-8")
    yml = _write_yml(
        tmp_path,
        '  title_prefix: "Acme — "\n'
        "nav:\n"
        "  - Getting Started:\n"
        "      - Overview: getting-started/index.md\n"
        "      - Installation: getting-started/installation.md\n",
    )
    from mkdocs_to_confluence.cli import main

    main(["publish", "--config", str(yml), "--dry-run"])

    out = capsys.readouterr().out
    assert "getting-started/index.md → 'Acme — Getting Started'" in out
    assert "getting-started/installation.md → 'Acme — Installation'" in out

