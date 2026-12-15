# Supported Features

## Block elements

| Feature | Confluence output |
|---|---|
| ATX headings `#` – `######` | `<h1>` – `<h6>` |
| Paragraphs | `<p>` |
| Fenced code blocks | `code` macro with language, title, and line numbers |
| Bullet lists | `<ul>/<li>` |
| Ordered lists | `<ol>/<li>` |
| Task lists `- [x]` / `- [ ]` | Native `<ac:task-list>` / `<ac:task>` macros |
| Tables (GFM pipe syntax) | `<table>` with header and column alignment |
| Blockquotes | `<blockquote>` |
| Horizontal rules `---` | `<hr/>` |

## Inline elements

| Feature | Confluence output |
|---|---|
| `**bold**` / `__bold__` | `<strong>` |
| `*italic*` | `<em>` |
| `~~strikethrough~~` | `<s>` |
| `~subscript~` | `<sub>` (pymdownx.tilde) |
| `^superscript^` | `<sup>` (pymdownx.caret) |
| `^^inserted^^` | `<u>` (pymdownx.caret insert) |
| `` `inline code` `` | `<code>` |
| `[text](url)` | `<a href="...">` |
| `[text][label]` / `[text][]` with `[label]: url` | Resolved to inline link before parsing |
| `https://bare-url` | `<a href="...">` (autolink) |
| `[text](file.pdf)` | `<ac:link><ri:attachment .../>` (uploaded as attachment) |
| `![alt](src)` | `<ac:image>` with `<ri:attachment>` (local) or `<ri:url>` (remote) |
| `![alt](src){ width="400" }` | `<ac:image ac:width="400">` — also supports `height` and `align` |
| `<br>` / `<br/>` / trailing `\` | `<br />` — an even run of trailing backslashes is escaped backslashes, not a break |
| Backslash escapes `\*`, `\_`, `\\|` … | The literal character, opening no formatting. Escapable: `\` `` ` `` `*` `_` `{` `}` `[` `]` `(` `)` `>` `#` `+` `-` `.` `!` `\|` `~` `^`, plus `$` with `pymdownx.arithmatex`. Any other backslash is kept. Code spans, code blocks and link targets are left as written |
| Math `$...$` / `\(...\)` (pymdownx.arithmatex) | Inline code showing the formula, or an inline SVG image with `confluence.math: kroki` — see [Math](#math) |
| `<sub>` / `<sup>` / `<u>` / `<small>` | Direct XHTML passthrough |
| `<mark>text</mark>` | `<span style="background-color: yellow;">` |
| `<kbd>text</kbd>` | `<code>` |
| `++ctrl+alt+del++` | `<code>Ctrl</code>+<code>Alt</code>+<code>Del</code>` (pymdownx.keys) |
| `<s>text</s>` / `<del>text</del>` | `<span style="text-decoration: line-through;">` |

## MkDocs / Material extensions

| Feature | Confluence output |
|---|---|
| `--8<--` file includes | Resolved before parsing |
| Admonitions `!!! type "title"` | `info` / `tip` / `warning` / `note` macro |
| Danger admonitions (`danger`, `error`, `bug`) | Red `panel` macro with 🚨 prefix |
| Custom admonitions (`!!! value-driver`) | Mapped via `confluence.admonitions`, else a green `tip` macro |
| Collapsible admonitions `??? type` | `expand` macro |
| Content tabs `=== "Label"` | `expand` macros (one per tab) |
| Details blocks `??? "title"` | `expand` macro |
| Footnotes `[^1]` | Superscript anchor links + *Footnotes* section at page bottom |
| In-page anchors `<a id="...">` / `<a name="...">` / heading `{ #id }` | Confluence `anchor` macro; same-page links `[text](#target)` resolve correctly |
| Mermaid diagrams | PNG via Kroki, uploaded as attachment (`<ac:image ac:align="center">`) |
| PlantUML diagrams | SVG via Kroki, uploaded as attachment (`<ac:image ac:align="center">`) |
| Internal links `[text](page.md)` | Native Confluence page link; `#fragment` anchors preserved |
| `awesome-pages` nav (`.pages` files) | Fully supported |
| Edit link banner | `info` macro linking back to source in GitHub/GitLab |
| Math blocks `$$...$$` / `\[...\]` / `\begin{env}` (pymdownx.arithmatex) | `code` macro showing the formula, or a centred SVG image with `confluence.math: kroki` — see [Math](#math) |
| Grid cards `<div class="grid cards" markdown>` | Native `ac:layout` multi-column sections (auto-detects 1/2/3 columns from card count) |

## Math

When `markdown_extensions` in `mkdocs.yml` enables `pymdownx.arithmatex`, mk2conf
recognises the same math MkDocs does and keeps every formula intact — `$a^2$` no
longer turns into a superscript, `*` and `_` inside a formula are not emphasis, and
`\\` inside a formula is not a line break.

- Inline: `$...$` and `\(...\)`. With arithmatex's default `smart_dollar: true`,
  a `$` must hug its content, so `$5 and $10` stays plain text. `\$` is a literal
  dollar.
- Block: a paragraph that is entirely `$$...$$`, `\[...\]` or
  `\begin{env}...\end{env}`.
- Arithmatex's default delimiters are always recognised; of its options only
  `smart_dollar` is read.
- Math inside code spans and code blocks stays code.

Confluence Cloud cannot render TeX, so `confluence.math` picks the degradation:

```yaml
confluence:
  math: code    # default: show each formula as written
  # math: kroki # render each formula to an SVG attachment
```

| `math` | Inline math | Block math |
|---|---|---|
| `code` (default) | Inline code with the formula as written, e.g. `$a^2$` | `code` macro with the block as written |
| `kroki` | SVG image in the line of text | Centred SVG image |

With `code`, a warning per page counts the formulas shown as source. With
`kroki`, each formula is compiled as a standalone LaTeX document (`amsmath` and
`amssymb` loaded) by Kroki's TikZ endpoint, cached under
`~/.cache/mk2conf/math/`, and uploaded as an SVG attachment with the TeX source as
its alt text. A formula that does not compile falls back to the `code` rendering
with a warning naming it. **Formulas are sent to the Kroki server**, as Mermaid and
PlantUML diagrams are: the URL from `mermaid_render: kroki:<url>`, otherwise
`https://kroki.io`. `math: kroki` with `mermaid_render: none` is a configuration
error, since it names no Kroki server.

## Image captions

Images render with a visible Confluence caption when either is present:

- An image title: `![Alt text](diagram.png "Figure 1: Overview")`.
- A Material `md_in_html` figure:

  ```markdown
  <figure markdown="span">
    ![Alt text](diagram.png)
    <figcaption>Figure 1: Overview</figcaption>
  </figure>
  ```

When both are present on the same image, the `<figcaption>` wins. Captions work
for both local (attached) and external (URL) images.

## Inline attachment previews

Links to local PDF or Office files (`.pdf`, `.doc(x)`, `.xls(x)`, `.ppt(x)`) can
render as inline Confluence previews instead of download links. Enable it in
`mkdocs.yml`:

```yaml
confluence:
  attachment_preview: true   # default: false
```

Other file types (`.zip`, `.csv`, …) always remain download links.

## YAML front matter → Page Properties

A YAML front matter block is converted to a Confluence **Page Properties** macro, making it queryable via the Page Properties Report macro.

```yaml
---
title: "Architecture Proposal – IAM"
subtitle: "Hybrid Identity Hub"
documentId: AP-IAM-2026
version: "0.1"
lastUpdated: 2026-01-12
author: "Anders Hybertz"
tags: [architecture, iam]
ready: true
status: in-progress
---
```

| Field | Notes |
|---|---|
| `title` | Used as the Confluence page title on publish |
| `subtitle` | Rendered as italic lead paragraph above the properties table |
| `tags` | Also applied as Confluence page labels |
| `ready` | `true` → ✅ Ready · `false` → 📝 Draft (skips publish) |
| `status` | Sets the Confluence page status badge — common values: `rough-draft`, `in-progress`, `ready-for-review`. Space-specific values are also supported. Not shown in the properties table. |
| *other fields* | Title-cased key, value stringified |

Set `confluence.exclude_properties` in `mkdocs.yml` to a list of raw front matter keys to omit from the Page Properties table — e.g. internal tooling fields like `source_documents`. Matching is exact and case-sensitive. Special behaviors are unaffected: `title` still sets the page title, `tags` still become Confluence labels, and `status` still sets the page status.

If `site_url` is set in `mkdocs.yml`, a **Published Page** row links to the rendered MkDocs site.

## Changelog / What's New page

Set `changelog: CHANGELOG.md` (path relative to `docs_dir`) in the `confluence:` block to designate a Markdown file as a **pinned top-level page** in your Confluence space:

```yaml
confluence:
  base_url: https://yourorg.atlassian.net
  space_key: TECH
  email: user@example.com
  token: !ENV CONFLUENCE_API_TOKEN
  changelog: CHANGELOG.md
```

On every full `mk2conf publish` run the changelog file is compiled and published at the top level of the space (or as a sibling of the root nav pages when `parent_page_id` is set). The page title comes from YAML front matter `title:`; it defaults to `"What's New"` if absent.

**Behaviour at a glance:**

| Aspect | Detail |
|---|---|
| Placement | Top-level page, not nested within the nav hierarchy |
| Skip-unchanged | SHA-256 hash of page content and attachments checked — unchanged content produces no API call and no Confluence notification; only attachments whose content changed are uploaded |
| `--prune` | Never deleted — the page is pinned, not nav-derived |
| Partial runs | Skipped with `--page` / `--section` (consistent with existing partial-run behaviour) |
| `--dry-run` | Listed alongside other pages in the plan output |
| Disabled | Omit `changelog:` or set it to an empty string |

The changelog file is a plain Markdown file committed alongside your docs. Content is entirely up to you — mk2conf publishes whatever is there, the same way it publishes any other page.

### AI skill — drafting changelog entries

Run `mk2conf install-skill` once to install the bundled `mkdocs-changelog` skill into every detected AI tool (Claude Code, Copilot, Cursor, Hermes). Once installed, invoke it from your AI assistant while working on your docs.

The skill ships with a self-contained Python script (`changelog_data.py`) installed to `.mk2conf/scripts/`. The script extracts structured data from git — no deps beyond the standard library — so the AI receives clean, deterministic input rather than raw commit noise.

**Normal update** — run from the project root after making doc changes:

```bash
python .mk2conf/scripts/changelog_data.py --docs-dir docs
```

The skill then:

1. Finds the last commit that touched `CHANGELOG.md` as the baseline.
2. Diffs all doc changes in `docs/` since that baseline, including page titles resolved from H1 headings.
3. Decides whether any change is **MAJOR** — a new top-level area, a significant deletion, or a fundamental definition change. Typos, formatting, and small additions do not qualify.
4. If MAJOR: drafts a dated entry and prepends it to `CHANGELOG.md`. Entry text is prose, not a commit list. Where relevant, one or two key pages are linked naturally in the description — not appended as a list.
5. If not MAJOR: explains why and exits without touching any file.

**Initial changelog** — bootstrap from a date when `CHANGELOG.md` does not exist yet:

```bash
python .mk2conf/scripts/changelog_data.py --docs-dir docs --since 2026-05-01
```

The skill recognises `--since` mode and groups changes by theme across the date range instead of treating them as a single release.

You always review, edit, and commit manually — the skill never commits or calls the Confluence API.

```bash
mk2conf install-skill              # auto-detect and install to all found tools
mk2conf install-skill --tool claude
```

## Source footer

When `repo_url` + `edit_uri` are set in `mkdocs.yml`, a **Page source** footer panel is appended containing:

- **Edit this page** — links to the source file in your VCS
- **View history** — links to the file's commit history (auto-derived for GitHub and GitLab)
- **Last commit** — short SHA (linked), message, author, and relative date from `git log` at publish time

The commit SHA and message are also written to the **Confluence version history** on every publish.

## Section index child pages

When a MkDocs nav section has an `index.md`, the published Confluence page automatically includes the native **Children Display macro** below the page content — a live, auto-maintained list of all direct child pages.

Disable it in `mkdocs.yml` if you maintain your own links to sub-pages:

```yaml
confluence:
  children_macro: false   # default: true
```

The change applies on the next publish.

## Abbreviation expansion

MkDocs abbreviation definitions (`*[ABBR]: Full term`) are rendered as inline superscript anchor links. The **first occurrence** of each abbreviation in body text gets a superscript number (`API¹`) that links to a numbered glossary appended at the bottom of the page. Uses only native Confluence storage format — no plugins required.

---

## Known limitations

| Feature | Behaviour |
|---|---|
| **Admonition styling** | `tip`, `info`, `warning`, `note` use Confluence's fixed native macro colours. `danger`, `error`, `bug` use a custom red `panel` macro with 🚨 prefix. All other types are mapped to the nearest native macro. |
| **Custom admonition kinds** | A kind Material does not define (e.g. `value-driver`) renders as a green `tip` macro unless mapped. Map them explicitly under `confluence.admonitions`: `value-driver: tip`, `risk: danger`. Targets must name a built-in kind; an unknown target warns and falls back to the default. Titles always keep the author's own kind. |
| **Abbreviation tooltips** | No native tooltip support. First occurrence gets a superscript anchor link (`API¹`); definitions collected in a numbered glossary at page bottom. |
| **Page ordering** | Confluence sorts child pages alphabetically; the v2 REST API has no write endpoint for ordering. |
| **Code language aliases** | Short aliases (`py`, `js`, `yml`, `ts`, `sh`) are passed through as-is; Confluence requires full language names for syntax highlighting. |
| **Unrecognised blocks** | Preserved as a visible `warning` macro — no content is silently lost. |
| **Inline math images** (`math: kroki`) | An inline formula is an image sitting on the text baseline, so formulas with descenders or fractions sit slightly high. Numbered environments (`align`, `equation`) show LaTeX's equation numbers. |
| **Pipes in table-cell math** | As in MkDocs, a `\|` splits a table cell even inside `$...$`; write `\vert` (or `\mid`) instead. A `|` inside a code span does not split, as in Python-Markdown. |
| **Links in admonition titles** | Confluence macro titles are plain text and cannot hold links. A Markdown link in an admonition title is reduced to its link text and a transpiler warning is emitted — move the link into the admonition body to keep it clickable. |
