# Command Reference

## `mk2conf preview`

Compile and inspect output locally — no Confluence API calls. Mermaid diagrams are rendered via Kroki unless `mermaid_render: none` is set.

```
mk2conf preview [--config PATH] --page PATH [--out FILE] [--html] [--watch]
mk2conf preview [--config PATH] --section SECTION [--out FILE] [--watch]
```

| Flag | Default | Description |
|---|---|---|
| `--config PATH` | `./properdocs.yml`, else `./mkdocs.yml`, else `./zensical.toml` | Path to the config file |
| `--page PATH` | *(required unless --section)* | Relative path to the Markdown file |
| `--section SECTION` | *(none)* | Nav section title (slash-separated for nested, e.g. `Guide` or `Guide/Setup`). Renders all pages as a browseable HTML index. |
| `--out FILE` | stdout | Write output to a file or directory |
| `--html` | off | Render macros as styled browser-viewable HTML |
| `--watch` | off | Serve on `http://localhost:8765` and auto-rebuild on file changes. Implies `--html`. `Ctrl+C` to stop. |

`--html` is for local review only — the actual Confluence storage XHTML is the `--html`-free output.

---

## `mk2conf publish`

Compile all pages in `nav:` and publish to Confluence Cloud.

```
mk2conf publish [--config PATH] [--page PATH] [--section SECTION] [--dry-run] [--report FILE] [--prune] [--quiet]
```

| Flag | Default | Description |
|---|---|---|
| `--config PATH` | `./properdocs.yml`, else `./mkdocs.yml`, else `./zensical.toml` | Path to the config file |
| `--page PATH` | *(all nav pages)* | Publish a single page only |
| `--section SECTION` | *(whole nav)* | Publish only a nav subtree (slash-separated, e.g. `Guide` or `Guide/Setup`) |
| `--dry-run` | off | Print the publish plan; no Confluence API writes. With `--prune`, also lists the pages prune would move to the trash (read-only API calls) |
| `--report FILE` | *(none)* | Write a JSON publish report |
| `--prune` | off | Move managed pages under `parent_page_id` that are no longer in `nav:` to the Confluence trash. Only pages stamped by mk2conf are eligible — manually-created pages are never touched. Needs `parent_page_id`; ignored on partial runs. See [Pruning](#pruning). |
| `--quiet` | off | Suppress per-item progress output |

### Publish behaviour

- **Only `nav:` pages are published** — pages absent from the nav are never touched (natural draft gate).
- Pages with `ready: false` in front matter are skipped even if listed in `nav:`.
- Section nodes (nav groups without a page) become empty parent pages, mirroring the nav hierarchy.
- Local assets are uploaded as Confluence page attachments automatically.
- **Unchanged pages are skipped** — a `sha256` hash of the compiled output and its attachments is stored as a hidden page property; identical content produces no version bump and no notification. A changed attachment (an image, PDF or diagram) republishes its page even when the page text is unchanged.
- **Unchanged attachments are skipped** — each attachment's `sha256` is stored as a hidden page property, so only files whose content changed are uploaded, including on fresh CI checkouts.
- **Changelog page** — if `changelog:` is set in the `confluence:` block, mk2conf compiles and publishes that file as a top-level page on every run, including partial runs (`--page` / `--section`). It is placed directly under the space root (or `parent_page_id`), regardless of `nav:`. `--prune` never deletes it. Unchanged content is skipped via the same hash check as regular pages.

### Pruning

`--prune` runs after a full publish. It walks every current page under `parent_page_id`, at any depth, and moves to the Confluence trash each page that mk2conf created (stamped `mk2conf-managed`) but that this run neither published nor kept. Trashed pages can be restored from the space trash until it is purged.

- `--dry-run --prune` contacts Confluence read-only: it plans the publish (compiling pages to find their existing IDs) and lists each page prune would trash by title and ID, without changing anything.
- Pages still in `nav:` are kept even when skipped this run (`ready: false` or a load error), including a section's landing page when its `index.md` is skipped.
- Archived pages are never pruned.
- If any part of the page tree cannot be read, prune stops and deletes nothing.
- Give each project its own `parent_page_id`. Prune treats every managed page under that page as belonging to this `nav:`, so two projects sharing one `parent_page_id` would trash each other's pages.
- Top-level sections without an `index.md` are created as folders at the space root (Confluence does not allow a folder under a page), so pages inside them sit outside `parent_page_id` and are not pruned.

### Confluence connection

| Field | Required | Description |
|---|---|---|
| `base_url` | ✅ | Your Atlassian Cloud URL, e.g. `https://yourorg.atlassian.net`. Must use **HTTPS**. |
| `email` | ✅ | The email address tied to your Confluence API token. |
| `token` | ✅ | Confluence API token. Use `!ENV VAR_NAME` to avoid committing secrets. |
| `space_key` | ✅* | Target space key, e.g. `TECH`. Required unless `parent_page_id` is set. |
| `parent_page_id` | ✅* | Root parent page ID. Required unless `space_key` is set. |
| `full_width` | *(true)* | Apply full-width layout to every published page. |
| `title_prefix` | *("")* | Text prepended to every published page and folder title — see [below](#title-prefix-title_prefix). |
| `changelog` | *(none)* | Path to a Markdown file (relative to `docs_dir`) to publish as a top-level "What's New" page on every run (full and partial). |
| `allow_any_host` | *(false)* | Set `true` for self-hosted Confluence — see below. |

#### Title prefix (`title_prefix`)

Confluence page titles must be unique across a whole space, and mk2conf finds its pages by title, so a `Getting Started` page in a shared space can collide with someone else's. `title_prefix` scopes every title mk2conf publishes:

```yaml
confluence:
  title_prefix: "Acme — "   # "Getting Started" publishes as "Acme — Getting Started"
```

- The prefix applies to pages, section index pages, folders and the changelog page, and internal links point at the prefixed titles. It is used verbatim (keep the trailing space).
- The nav, `preview`, `pdf` and `--section` / `--page` matching keep the plain nav titles. `publish --dry-run` lists the final titles.
- A publish and `publish --dry-run` warn, without failing, when two pages, the changelog page included, end up with the same final title (they would overwrite each other) or a title is over Confluence's 255-character limit.

**Turning the prefix on for an existing space.** When the prefixed page does not exist yet, mk2conf looks for the page under its old, unprefixed title and renames it in place, so it keeps its ID, history, comments and inbound links. It does so only when that page was created by mk2conf (it carries the managed stamp) and sits where the page belongs (under the expected parent). Any other page with that title is left alone and a new prefixed page is created; a note says why.

Limits:

- **Only pages are renamed.** Folders cannot be renamed through the Confluence API, and empty stub pages (sections without an `index.md` nested under a section index page) and the changelog page are not stamped as managed. mk2conf creates prefixed copies of them, and the pages inside a folder or stub are recreated in the new one. Delete the old folders and stubs by hand; `--prune` trashes the old managed pages (losing their history).
- Pages published at the space root (no `parent_page_id`) have no parent to check, so they are not renamed.
- Only unprefixed → prefixed is migrated. Changing one prefix to another, or removing it, publishes new pages; the old ones become orphans that `--prune` deletes (losing their history), so rename them by hand first if you need to keep it.
- Run a full publish to migrate; a page is renamed only on the run that publishes it.
- When a page's new title is another page's old title (nav titles `Guide` and `Acme — Guide` with prefix `Acme — `), both would write the same page, so the publish may stop before writing anything and name the page to rename by hand.

#### Self-hosted Confluence (`allow_any_host`)

By default mk2conf only allows `*.atlassian.net` as the `base_url` host. This prevents a compromised or attacker-influenced `mkdocs.yml` from redirecting Confluence credentials to an arbitrary host.

If you are publishing to a **self-hosted Confluence** instance, add `allow_any_host: true` to your `confluence:` block:

```yaml
confluence:
  base_url: https://confluence.internal.example.com
  space_key: TECH
  email: user@example.com
  token: !ENV CONFLUENCE_API_TOKEN
  allow_any_host: true
```

> **Security note:** setting `allow_any_host: true` means mk2conf will send your Confluence credentials to whatever host `base_url` points to. Ensure the value is not influenced by untrusted repository content (e.g. open PRs from forks) when running in CI.

---



| `mermaid_render` | Behaviour |
|---|---|
| `kroki` *(default)* | Render via `https://kroki.io`. PNGs cached in `~/.cache/mk2conf/mermaid/`. |
| `kroki:https://your-kroki` | Render via a self-hosted Kroki instance. |
| `none` | Fall back to a `code` macro labelled `mermaid`. |

If Kroki is unreachable the run continues, falling back to the `code` macro for affected diagrams.

**Automatic mermaid.ink fallback:** when using the public `kroki.io` service and a diagram receives a 504 timeout, mk2conf retries via [mermaid.ink](https://mermaid.ink) transparently. Self-hosted Kroki instances never contact mermaid.ink.

### Styling from extra.css

If `mkdocs.yml` lists `extra_css:` files, mk2conf reads them and applies a whitelisted set of CSS properties as inline `style="..."` attributes on Confluence output.

| Selector | Applied to |
|---|---|
| `th`, `thead th` | Table header cells |
| `td` | Table body cells |
| `h1` – `h6` | Headings |
| `code` (not `pre code`) | Inline code spans |

Supported properties: `background-color`, `color`, `font-weight`, `font-style`, `font-size`, `text-align`, `border`. CSS custom properties (`var(--name)`) are resolved automatically, including chained variables and `var(--name, fallback)` syntax.

Complex Material theme overrides (compound selectors, `color-mix()`, `@media`, `:has()`) are silently skipped. For best results, maintain a small dedicated overrides file:

```css
/* confluence-overrides.css */
:root { --primary: #d20014; }
th  { background-color: var(--primary); color: white; font-weight: 600; }
h1, h2, h3 { color: var(--primary); }
code { background-color: #f5f5f5; }
```

```yaml
extra_css:
  - stylesheets/extra.css                   # full Material theme
  - stylesheets/confluence-overrides.css    # simple Confluence-targeted styles
```

---

## `mk2conf pdf`

Export a nav section or single page to a stand-alone, printer-ready PDF. Requires `pip install "mkdocs2confluence[pdf]"`.

```
mk2conf pdf [--config PATH] (--section SECTION | --page PATH) [--out FILE] [--author TEXT] [--doc-version TEXT] [--quiet]
```

| Flag | Default | Description |
|---|---|---|
| `--config PATH` | `./properdocs.yml`, else `./mkdocs.yml`, else `./zensical.toml` | Path to the config file |
| `--section SECTION` | *(required unless --page)* | Export a nav subtree by section title |
| `--page PATH` | *(required unless --section)* | Export a single page |
| `--out FILE` | `<section-or-page>.pdf` | Output PDF path |
| `--author TEXT` | *(none)* | Author name on the cover page |
| `--doc-version TEXT` | *(none)* | Document version on the cover page |
| `--quiet` | off | Suppress progress output |

The PDF includes a **cover page**, **table of contents** with page numbers, and one chapter per nav page with automatic page breaks. Code blocks avoid mid-block splits; Mermaid diagrams appear as embedded PNGs.

WeasyPrint requires system libraries:

| Platform | Command |
|---|---|
| macOS | `brew install pango` |
| Ubuntu / Debian | `apt install libpango-1.0-0 libpangoft2-1.0-0` |
| Windows 11 | `choco install gtk-runtime` |

---

## `mk2conf sync-comments`

Bridge Confluence page/inline comments to GitHub pull request review threads. Non-technical reviewers comment in Confluence; developers address feedback on a GitHub feature branch; comments are auto-resolved when the PR is merged.

```
mk2conf sync-comments [--config PATH] [--check-merges] [--force] [--dry-run] [--quiet]
```

| Flag | Default | Description |
|---|---|---|
| `--config PATH` | `./properdocs.yml`, else `./mkdocs.yml`, else `./zensical.toml` | Path to the config file |
| `--check-merges` | off | Check tracked PRs for merges and auto-resolve Confluence comments |
| `--force` | off | Re-sync pages that already have an open review PR |
| `--dry-run` | off | Print what would be synced without making any API calls |
| `--quiet` | off | Suppress progress output |

**Required config** (add to the `confluence:` block in `mkdocs.yml`, or `[project.extra.confluence]` in `zensical.toml`):

```yaml
confluence:
  # ... base fields ...
  github_repo: owner/repo            # required for sync-comments
  github_token: !ENV GITHUB_TOKEN    # falls back to GITHUB_TOKEN env var
  github_base_branch: main           # default: main
```

### Workflow

1. Run `mk2conf publish` — writes `.mk2conf-pages.json` mapping source files to Confluence page IDs. Partial `--page` / `--section` runs merge into the same file.
2. Run `mk2conf sync-comments` — for each page with open Confluence comments, creates a `mk2conf/review/{slug}` branch and PR, then posts each comment as a GitHub review thread. Inline comments are anchored to the matching source line; page-level comments fall back to file-level threads. Every thread includes a **View in Confluence** deep-link.
3. Developer addresses feedback on the branch and merges the PR.
4. Run `mk2conf sync-comments --check-merges` — detects merged PRs, adds a resolution reply with commit info, and marks comments as resolved in Confluence.

**State files** (add to `.gitignore`):

| File | Purpose |
|---|---|
| `.mk2conf-pages.json` | Source path → Confluence page ID map |
| `.mk2conf-sync-state.json` | Tracks open/merged review PRs and associated comment IDs |

---

## `mk2conf install-skill`

Install the bundled `mkdocs-changelog` AI skill into every detected AI tool directory in the current project. Supports Hermes, Claude Code, GitHub Copilot, and Cursor out of the box.

```
mk2conf install-skill [--tool NAME]
```

| Flag | Default | Description |
|---|---|---|
| `--tool NAME` | *(auto-detect all)* | Install only to a specific tool: `hermes`, `github-skills`, `claude`, `copilot`, `cursor` |

### Auto-detected targets

| Marker detected | Installs to | Notes |
|---|---|---|
| `~/.hermes/` | `~/.hermes/skills/tooling/mkdocs-changelog/SKILL.md` | User-level; always checked |
| `.github/skills/` | `.github/skills/tooling/mkdocs-changelog/SKILL.md` | Full SKILL.md with frontmatter |
| `.claude/` | `.claude/commands/mk2conf-changelog.md` | YAML frontmatter stripped for Claude Code |
| `.github/copilot-instructions.md` | `.github/instructions/mk2conf-changelog.instructions.md` | Detected by the marker file |
| `.cursor/` | `.cursor/rules/mk2conf-changelog.mdc` | Body only |
| *(none found)* | `.mk2conf/changelog-skill.md` | Fallback with printed guidance |

All detected targets are installed in one run — not just the first match.

### What the skill does

Once installed, invoke it from your AI assistant (e.g. `/mk2conf-changelog` in Claude Code) while working on your docs. The skill:

1. Finds the last commit that touched `CHANGELOG.md` — this is the baseline.
2. Diffs all doc changes since that baseline.
3. Decides whether any change qualifies as **MAJOR** (new top-level area, significant deletion, fundamental definition change — not typos or formatting).
4. If MAJOR: drafts a dated entry and prepends it to `CHANGELOG.md` for you to review and commit.
5. If not MAJOR: explains why and exits without touching any file.

```bash
mk2conf install-skill              # install to all detected tools
mk2conf install-skill --tool claude
mk2conf install-skill --tool hermes
```
