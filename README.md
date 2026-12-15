# mk2conf — MkDocs / Zensical to Confluence

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![PyPI](https://img.shields.io/pypi/v/mkdocs2confluence)](https://pypi.org/project/mkdocs2confluence/)
[![Downloads](https://img.shields.io/pypi/dm/mkdocs2confluence)](https://pypi.org/project/mkdocs2confluence/)
[![Latest Release](https://img.shields.io/github/v/release/jeckyl2010/mkdocs2confluence)](https://github.com/jeckyl2010/mkdocs2confluence/releases/latest)
[![CI](https://github.com/jeckyl2010/mkdocs2confluence/actions/workflows/ci.yml/badge.svg)](https://github.com/jeckyl2010/mkdocs2confluence/actions/workflows/ci.yml)
[![Release](https://github.com/jeckyl2010/mkdocs2confluence/actions/workflows/release.yml/badge.svg)](https://github.com/jeckyl2010/mkdocs2confluence/actions/workflows/release.yml)
[![codecov](https://codecov.io/gh/jeckyl2010/mkdocs2confluence/graph/badge.svg)](https://codecov.io/gh/jeckyl2010/mkdocs2confluence)
[![Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![mypy](https://img.shields.io/badge/type--checked-mypy-blue.svg)](https://mypy-lang.org/)
[![security: bandit](https://img.shields.io/badge/security-bandit-yellow.svg)](https://github.com/PyCQA/bandit)
[![imports: import-linter](https://img.shields.io/badge/imports-linted-blue.svg)](https://github.com/seddonym/import-linter)
[![SLSA Level 3](https://slsa.dev/images/gh-badge-level3.svg)](https://slsa.dev)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/jeckyl2010/mkdocs2confluence/badge)](https://securityscorecards.dev/viewer/?uri=github.com/jeckyl2010/mkdocs2confluence)

A Python CLI tool that compiles MkDocs-flavoured Markdown into **native Confluence storage XHTML** and publishes it directly to Confluence Cloud. It is a **compiler/transpiler**, not an HTML converter — every construct maps to its native Confluence equivalent, so pages look and behave like hand-authored Confluence content.

- **Publish** — compiles your full `nav:` tree and pushes only changed pages (SHA-256 skip, no unnecessary version bumps or notifications).
- **What's New page** — designate a `CHANGELOG.md` with `confluence.changelog` and mk2conf publishes it as a pinned top-level page on every run, so Confluence readers always have one place to see what changed.
- **AI changelog skill** — `mk2conf install-skill` installs a bundled AI skill into your editor (Claude Code, Copilot, Cursor, Hermes). It extracts git changes deterministically, decides whether they are significant, and drafts a dated entry in `CHANGELOG.md` — with selective links to the pages that carry the main changes. Bootstrap a project with `--since 2026-05-01` to generate the initial changelog from a date.
- **Review bridge** — `sync-comments` turns open Confluence page comments into GitHub pull request review threads and auto-resolves them in Confluence when the PR is merged.

> **Zensical compatible** — [Zensical](https://zensical.org/) is the modern successor to MkDocs + Material for MkDocs. It reads either `mkdocs.yml` or its own `zensical.toml`, and mk2conf reads both. Without `--config`, mk2conf uses `zensical.toml` only when the directory has no `properdocs.yml` or `mkdocs.yml`. See [zensical.toml](#zensicaltoml) for where the `confluence` block goes.

> **ProperDocs compatible** — [ProperDocs](https://properdocs.org/) is a fork of MkDocs that reads `properdocs.yml`, which has the same format as `mkdocs.yml`. Without `--config`, mk2conf looks in the current directory for `properdocs.yml` first, then `mkdocs.yml`, the same order ProperDocs uses. All `mkdocs.yml` settings in this README, including the `confluence:` block, work the same in `properdocs.yml`.

---

## Installation

Requires Python 3.12+. The PyPI package is `mkdocs2confluence`; the CLI command is `mk2conf`.

```bash
pip install mkdocs2confluence
# or, for an isolated install:
pipx install mkdocs2confluence
```

**From source** (see [Setup.md](Setup.md)):

```bash
git clone https://github.com/jeckyl2010/mkdocs2confluence.git
cd mkdocs2confluence && uv sync
```

---

## GitHub Actions

Publish docs automatically on every push — no local install needed:

```yaml
- name: Publish docs to Confluence
  uses: jeckyl2010/mkdocs2confluence@v1
  with:
    token: ${{ secrets.CONFLUENCE_API_TOKEN }}
```

**Full workflow** — triggers on changes to `docs/` or `mkdocs.yml`:

```yaml
name: Publish docs

on:
  push:
    branches: [main]
    paths: ['docs/**', 'mkdocs.yml', 'properdocs.yml', 'zensical.toml']

# One publish at a time: overlapping runs can race to create the same page.
concurrency:
  group: confluence-publish
  cancel-in-progress: false

jobs:
  publish:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: jeckyl2010/mkdocs2confluence@v1
        with:
          token: ${{ secrets.CONFLUENCE_API_TOKEN }}
          prune: 'true'
```

Available inputs: `token` (required), `config`, `version`, `dry-run`, `section`, `page`, `prune`, `quiet`. See [docs/commands.md](docs/commands.md) for details.

`prune: 'true'` moves mk2conf-created pages under `parent_page_id` that are no longer in `nav:` to the Confluence trash; see [Pruning](docs/commands.md#pruning) before enabling it.

---

## Quick start

```bash
# Preview a page locally (no Confluence API calls)
mk2conf preview --page index.md --watch

# Dry-run: see what would be published
mk2conf publish --dry-run

# Publish all nav pages (and the changelog page if configured)
mk2conf publish

# Export a section to PDF
mk2conf pdf --section Guide --out guide.pdf

# Install the changelog AI skill into your editor
mk2conf install-skill

# Sync Confluence comments to GitHub PR review threads
mk2conf sync-comments
```

---

## Configuration

Add a `confluence:` block to your `mkdocs.yml`:

```yaml
confluence:
  base_url: https://yourorg.atlassian.net
  space_key: TECH
  email: user@example.com
  token: !ENV CONFLUENCE_API_TOKEN   # never hardcode the token
  parent_page_id: "123456"           # optional root page
  mermaid_render: kroki              # "kroki" (default) | "kroki:https://your-kroki" | "none" — also controls PlantUML rendering
  full_width: true                   # default: true
  attachment_preview: false          # default: false — inline PDF/Office previews
  exclude_attachments: [.yml, .yaml] # default — linked files of these types are never uploaded
  children_macro: true               # default: true — child page list on section index pages
  math: code                         # "code" (default) | "kroki" — how pymdownx.arithmatex formulas render
  title_prefix: "Acme — "            # optional, default "" — prepended to every published page title
  changelog: CHANGELOG.md           # optional: publish as a top-level "What's New" page
  exclude_properties:                # optional: front matter keys to hide from Page Properties
    - source_documents
    - internal_ref
```

`exclude_properties` lists raw front matter keys to omit from the Page Properties table (e.g. internal tooling fields). Matching is exact and case-sensitive; `title`, `tags`, and `status` keep their special behavior even if excluded from the table.

`attachment_preview` (bool, default `false`) renders links to local PDF/Office files (`.pdf`, `.doc(x)`, `.xls(x)`, `.ppt(x)`) as inline `view-file` previews instead of download links. Other file types always remain download links.

`exclude_attachments` (list of file extensions, default `[.yml, .yaml]`) names linked local file types that are never uploaded as attachments, because they are source files (CI pipelines, tool configs) rather than reader-facing content. A link to such a file is published as its plain link text, and a warning names the file. Matching ignores case and the leading dot is optional. Set it to `[]` to upload every linked file type. Attachments already uploaded by earlier runs are not removed.

`children_macro` (bool, default `true`) controls the native Children Display macro appended to section index pages (a nav section with an `index.md`). Set it to `false` to publish those pages without the auto-generated child page list; the change takes effect on the next publish.

`math` (`code` or `kroki`, default `code`) applies when `markdown_extensions` enables `pymdownx.arithmatex`: `code` shows each formula as written, `kroki` renders it to an SVG through the Kroki server set by `mermaid_render` (so not with `mermaid_render: none`). See [Math](docs/features.md#math).
`title_prefix` (string, default `""`) is prepended to every Confluence page and folder title, including the changelog page, so common titles such as `Getting Started` don't collide with other pages in a shared space (Confluence titles must be unique per space). The nav, `preview`, `pdf` and `--section` / `--page` keep using the plain nav titles; `publish --dry-run` shows the final titles, and a publish warns when two pages, the changelog page included, end up with the same final title or a title is over Confluence's 255-character limit. The value is used as written, so include your separator and trailing space. See [Title prefix](docs/commands.md#title-prefix-title_prefix) for how existing pages are renamed when you turn it on, and its limits.

The `confluence:` block is also accepted under `extra:` for MkDocs strict-mode compatibility. The API token is read from `token:` in `mkdocs.yml`, then `CONFLUENCE_API_TOKEN`, then `MK2CONF_TOKEN`.

Nav entries can be titled (`- Home: index.md`) or bare paths (`- index.md`). A bare entry takes its title from the file or directory name, the way `.pages` entries do: `getting-started.md` becomes "Getting Started".

### zensical.toml

In `zensical.toml` the settings mk2conf reads (`site_name`, `docs_dir`, `nav`, `site_url`, `repo_url`, `edit_uri`, `extra_css`) sit under `[project]`, as Zensical expects. Put the `confluence` block under `[project.extra.confluence]`, which Zensical passes through without complaint:

```toml
[project]
site_name = "My Docs"
nav = [
  "index.md",
  { "Guide" = ["guide/install.md", { "Usage" = "guide/usage.md" }] },
]

[project.extra.confluence]
base_url = "https://yourorg.atlassian.net"
space_key = "TECH"
email = "user@example.com"
parent_page_id = 123456      # a number or a string
```

`[project.confluence]` works too, but Zensical warns about the unknown `confluence` setting there and fails the build in strict mode. TOML has no `!ENV` tag, so leave `token` out and set `CONFLUENCE_API_TOKEN` (or `MK2CONF_TOKEN`), and `GITHUB_TOKEN` for `sync-comments`. The `email` value must be written in the file.

### Changelog / What's New page

Set `changelog:` to a Markdown file path (relative to `docs_dir`) to have mk2conf publish it as a permanent top-level page on every full `mk2conf publish` run. The page title comes from YAML front matter `title:`; it defaults to `"What's New"` if absent.

```yaml
confluence:
  changelog: CHANGELOG.md   # relative to docs_dir
```

- The page does **not** need to appear in `nav:` — it is always placed at the top level of the space (or under `parent_page_id` if set).
- If it also appears in `nav:`, it is published once; no duplication.
- `--prune` never deletes it — it is a pinned page, not a nav-derived page.
- Partial runs (`--page` / `--section`) skip the changelog page, consistent with other publish behaviour.
- Omit the key, or set it to an empty string, to disable the feature entirely.

Run `mk2conf install-skill` once after setting `changelog:` to install the changelog AI skill into your AI tool (Claude Code, Copilot, Cursor, Hermes). The skill analyses git changes to your docs since the last `CHANGELOG.md` commit and drafts an entry when the changes qualify as significant.

**Your first publish:**

```bash
export CONFLUENCE_API_TOKEN=your_api_token_here
mk2conf preview --page docs/index.md --watch   # verify output locally
mk2conf publish --dry-run                       # check the plan
mk2conf publish                                 # go live
```

---

## Documentation

| | |
|---|---|
| [docs/commands.md](docs/commands.md) | Full flag reference for all five commands |
| [docs/features.md](docs/features.md) | Supported Markdown / Material features and known limitations |
| [Setup.md](Setup.md) | Development environment setup |

---

## Architecture

![Architecture](https://raw.githubusercontent.com/jeckyl2010/mkdocs2confluence/main/docs/architecture.png)

Pipeline stages: **loader → preprocess → IR → transforms → emitter → publisher**.

The publisher is split into two phases:
- `planner.py` builds a nav-ordered publish plan, compiles pages, and makes the read-side API calls needed to decide create vs update vs skip.
- `executor.py` applies that plan, performs the write-side API calls, uploads attachments, and wires parent/child relationships in nav order so parent pages always exist before their children.

`publisher/pipeline.py` remains a compatibility facade that re-exports the public publish surface used by the CLI and tests.

---

## Development

```bash
uv run pytest -q
uv run ruff check src tests
uv run mypy src
uv run vulture src --min-confidence 80
```

