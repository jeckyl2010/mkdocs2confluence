"""Load and validate mkdocs.yml / properdocs.yml / zensical.toml into a typed MkDocsConfig."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from mkdocs_to_confluence.loader.extra_css import ExtraStyles, load_extra_styles


class ConfigError(ValueError):
    """Raised when mkdocs.yml is missing required fields or is malformed."""


# Linked local files with these extensions are never uploaded as attachments:
# they are source files (CI pipelines, tool configs), not reader-facing content.
DEFAULT_EXCLUDE_ATTACHMENTS: tuple[str, ...] = (".yml", ".yaml")

# How math is rendered on Confluence: "code" shows the TeX source, "kroki"
# renders each formula to an SVG attachment through Kroki's TikZ endpoint.
MATH_MODES: tuple[str, ...] = ("code", "kroki")


@dataclass(frozen=True)
class ArithmatexConfig:
    """``pymdownx.arithmatex`` is enabled in ``markdown_extensions``.

    The parser recognises the extension's default delimiters; only
    ``smart_dollar`` is read from its options.
    """

    smart_dollar: bool = True  # ``$`` must hug its content: "$5 and $10" is not math


@dataclass(frozen=True)
class ConfluenceConfig:
    """Confluence Cloud connection settings, parsed from the ``confluence:`` block."""

    base_url: str           # https://yourorg.atlassian.net or https://yourorg.atlassian.net/wiki
    email: str              # Basic auth user email
    token: str              # API token (may be empty — callers check truthiness)
    space_key: str | None = None          # e.g. "TECH" — optional if parent_page_id given
    parent_page_id: str | None = None  # optional root parent page
    full_width: bool = True  # set full-width layout on every published page
    nav_file: str = ".pages"  # awesome-pages filename (default: .pages, can be .nav etc.)
    mermaid_render: str = "kroki"  # "kroki", "kroki:<url>", or "none"
    github_repo: str | None = None          # "owner/repo" — required for sync-comments
    github_token: str | None = None         # GitHub PAT (falls back to GITHUB_TOKEN env var)
    github_base_branch: str = "main"        # base branch for review PRs
    allow_any_host: bool = False  # set True to allow non-Atlassian Cloud base_url hosts
    changelog_file: str | None = None  # path relative to docs_dir; None means disabled
    exclude_properties: tuple[str, ...] = ()  # front matter keys to omit from Page Properties table
    attachment_preview: bool = False  # render PDF/Office attachment links as view-file macros
    # lowercase extensions (with dot) of linked files never uploaded as attachments
    exclude_attachments: tuple[str, ...] = DEFAULT_EXCLUDE_ATTACHMENTS
    children_macro: bool = True  # append Children Display macro to section index pages
    # Custom admonition kind → built-in kind it should render as, e.g.
    # {"value-driver": "tip"}.  Kinds absent here fall back to the built-in
    # mapping, then to "success".  Emitter owns the target vocabulary.
    admonitions: dict[str, str] = field(default_factory=dict)
    math: str = "code"  # one of MATH_MODES
    # Prepended verbatim to every published page and folder title, e.g. "Acme — ".
    # "" publishes nav titles as they are.
    title_prefix: str = ""


@dataclass(frozen=True)
class MkDocsConfig:
    """Typed representation of the fields we consume from mkdocs.yml."""

    site_name: str
    docs_dir: Path       # absolute path to the docs directory
    repo_url: str | None
    edit_uri: str | None  # e.g. "edit/main/docs/" — None means no edit link
    nav: list[Any] | None     # raw nav structure from YAML; None when using auto-nav plugins
    site_url: str | None = None  # e.g. "https://example.github.io/" — None means no published-page link
    confluence: ConfluenceConfig | None = None
    extra_styles: ExtraStyles | None = None
    # Set when markdown_extensions enables pymdownx.arithmatex; None means no math syntax.
    arithmatex: ArithmatexConfig | None = None

    def page_edit_url(self, docs_path: str) -> str | None:
        """Return the full edit URL for *docs_path*, or ``None`` if not configured."""
        if not self.edit_uri:
            return None
        # Absolute edit_uri (e.g. a GitLab instance with custom domain)
        if self.edit_uri.startswith(("http://", "https://")):
            return self.edit_uri.rstrip("/") + "/" + docs_path
        # Relative edit_uri — prepend repo_url
        if not self.repo_url:
            return None
        return self.repo_url.rstrip("/") + "/" + self.edit_uri.rstrip("/") + "/" + docs_path

    def page_site_url(self, docs_path: str) -> str | None:
        """Return the rendered MkDocs URL for *docs_path*, or ``None`` if not configured.

        Converts e.g. ``guide/installation.md`` →
        ``https://example.github.io/guide/installation/`` following MkDocs'
        default ``use_directory_urls`` behaviour.
        """
        if not self.site_url:
            return None
        # Strip .md, collapse index pages, add trailing slash
        path = docs_path
        if path.endswith(".md"):
            path = path[:-3]
        # index pages collapse to their parent directory
        if path.endswith("/index") or path == "index":
            path = path[: -len("index")].rstrip("/")
        return self.site_url.rstrip("/") + "/" + path.lstrip("/") + ("/" if path else "")


_REPO_URL_RE = re.compile(r"^https?://")


def _make_env_loader() -> type[yaml.SafeLoader]:
    """Return a SafeLoader subclass that handles MkDocs ``!ENV`` tags.

    ``!ENV VAR_NAME`` and ``!ENV [VAR_NAME, default]`` are resolved against
    the process environment.  Unknown variables resolve to ``None`` (or the
    supplied default) so the loader never crashes on missing env vars.
    """
    class _Loader(yaml.SafeLoader):
        pass

    def _env_constructor(loader: yaml.SafeLoader, node: yaml.Node) -> str | None:
        # Scalar form:  !ENV MY_VAR  or  !ENV "MY_VAR default_value"
        if isinstance(node, yaml.ScalarNode):
            parts = loader.construct_scalar(node).split()
            var = parts[0]
            default = parts[1] if len(parts) > 1 else None
            return os.environ.get(var, default)
        # Sequence form:  !ENV [MY_VAR, default]
        if isinstance(node, yaml.SequenceNode):
            items = loader.construct_sequence(node)
            var = str(items[0]) if items else ""
            default = str(items[1]) if len(items) > 1 else None
            return os.environ.get(var, default)
        return None

    _Loader.add_constructor("!ENV", _env_constructor)

    # Catch-all: any other unknown tag (e.g. !!python/name:... used by
    # MkDocs Material) is silently ignored — we only care about nav/site_name.
    def _ignore(loader: yaml.SafeLoader, _tag_suffix: str, node: yaml.Node) -> None:
        return None

    _Loader.add_multi_constructor("", _ignore)
    return _Loader


def _default_edit_uri(repo_url: str | None) -> str | None:
    """Return a sensible default ``edit_uri`` based on the hosting platform."""
    if not repo_url:
        return None
    try:
        hostname = urlparse(repo_url).hostname or ""
    except ValueError:
        return None
    if hostname == "github.com" or hostname.endswith(".github.com"):
        return "edit/main/docs/"
    if hostname == "gitlab.com" or hostname.endswith(".gitlab.com") or "gitlab" in hostname:
        return "-/edit/master/docs/"
    return None


_ARITHMATEX = "pymdownx.arithmatex"


def _arithmatex_config(raw_extensions: object) -> ArithmatexConfig | None:
    """Return the arithmatex settings from a raw ``markdown_extensions`` value.

    MkDocs accepts the value as a list of names or single-key mappings, or as one
    mapping of name to options.  A ``smart_dollar`` that is not a bool falls back
    to the extension's default.
    """
    entries: list[object]
    if isinstance(raw_extensions, dict):
        entries = [{k: v} for k, v in raw_extensions.items()]
        # zensical.toml nests dotted names: [project.markdown_extensions.pymdownx.arithmatex]
        # parses to {"pymdownx": {"arithmatex": {...}}}.
        nested = raw_extensions.get("pymdownx")
        if isinstance(nested, dict) and "arithmatex" in nested:
            entries.append({_ARITHMATEX: nested["arithmatex"]})
    elif isinstance(raw_extensions, list):
        entries = list(raw_extensions)
    else:
        return None

    for entry in entries:
        if entry == _ARITHMATEX:
            return ArithmatexConfig()
        if isinstance(entry, dict) and _ARITHMATEX in entry:
            options = entry[_ARITHMATEX]
            if not isinstance(options, dict):
                return ArithmatexConfig()
            smart_dollar = options.get("smart_dollar", True)
            return ArithmatexConfig(smart_dollar=smart_dollar if isinstance(smart_dollar, bool) else True)
    return None


# Default config files, in lookup order.  ProperDocs (a renamed MkDocs fork)
# reads properdocs.yml first and falls back to mkdocs.yml; we mirror that.
# zensical.toml comes last so projects that already have a YAML config see no
# change when they add one.
CONFIG_FILENAMES: tuple[str, ...] = ("properdocs.yml", "mkdocs.yml", "zensical.toml")


def find_config(directory: Path) -> Path:
    """Return the first of :data:`CONFIG_FILENAMES` that exists in *directory*.

    Raises:
        FileNotFoundError: If none of them exists.
    """
    for name in CONFIG_FILENAMES:
        candidate = directory / name
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        f"no {', '.join(CONFIG_FILENAMES[:-1])} or {CONFIG_FILENAMES[-1]} found in {directory.resolve()} "
        "(use --config to name the file)"
    )


def _read_yaml(path: Path) -> dict[str, Any]:
    """Return the top-level mapping of a mkdocs.yml-style YAML file."""
    with path.open(encoding="utf-8") as fh:
        # B506 is suppressed below because _make_env_loader() returns a
        # yaml.SafeLoader subclass — this is a safe load. Bandit cannot resolve the
        # loader through the function call, so it assumes the worst. Removing the
        # suppression reintroduces a medium-severity finding that fails CI.
        raw: object = yaml.load(fh, Loader=_make_env_loader())  # noqa: S506  # nosec B506
    if not isinstance(raw, dict):
        raise ConfigError(f"{path.name} must be a YAML mapping at the top level.")
    return raw


def _read_toml(path: Path) -> dict[str, Any]:
    """Return the settings of a zensical.toml file.

    Zensical keeps its settings, with the same names as mkdocs.yml, under a
    ``[project]`` table, and reads the top level when there is none; we do
    the same.
    """
    with path.open("rb") as fh:
        try:
            raw = tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path.name}: invalid TOML: {exc}") from None
    project = raw.get("project", raw)
    if not isinstance(project, dict):
        raise ConfigError(f"{path.name}: 'project' must be a table.")
    return project


def load_config(mkdocs_yml: Path) -> MkDocsConfig:
    """Parse *mkdocs_yml* and return a validated :class:`MkDocsConfig`.

    Args:
        mkdocs_yml: Absolute (or CWD-relative) path to ``mkdocs.yml``,
            ``properdocs.yml`` (same format) or ``zensical.toml`` (the same
            keys under a ``[project]`` table); see :func:`find_config`.

    Raises:
        FileNotFoundError: If *mkdocs_yml* does not exist.
        ConfigError: If required fields are absent or have invalid values.
    """
    mkdocs_yml = Path(mkdocs_yml).resolve()
    cfg_name = mkdocs_yml.name  # named in error messages, e.g. mkdocs.yml or zensical.toml

    if not mkdocs_yml.exists():
        raise FileNotFoundError(f"config file not found: {mkdocs_yml}")

    raw = _read_toml(mkdocs_yml) if mkdocs_yml.suffix == ".toml" else _read_yaml(mkdocs_yml)

    # --- site_name ---
    site_name = raw.get("site_name")
    if not isinstance(site_name, str) or not site_name.strip():
        raise ConfigError(f"{cfg_name}: 'site_name' is required and must be a non-empty string.")

    # --- nav (optional — some projects use awesome-pages or literate-nav plugins) ---
    nav = raw.get("nav")
    if nav is not None and (not isinstance(nav, list) or len(nav) == 0):
        raise ConfigError(f"{cfg_name}: 'nav' must be a non-empty list when present.")

    # --- docs_dir (optional; defaults to 'docs' relative to mkdocs.yml) ---
    raw_docs_dir = raw.get("docs_dir", "docs")
    if not isinstance(raw_docs_dir, str):
        raise ConfigError(f"{cfg_name}: 'docs_dir' must be a string.")
    docs_dir = (mkdocs_yml.parent / raw_docs_dir).resolve()

    # --- site_url (optional) ---
    raw_site_url = raw.get("site_url")
    site_url: str | None = (
        str(raw_site_url).rstrip("/") + "/" if isinstance(raw_site_url, str) and raw_site_url.strip() else None
    )

    # --- repo_url (optional) ---
    repo_url: str | None = raw.get("repo_url")
    if repo_url is not None:
        if not isinstance(repo_url, str) or not _REPO_URL_RE.match(repo_url):
            raise ConfigError(
                f"{cfg_name}: 'repo_url' must be an http/https URL when provided."
            )

    # --- edit_uri (optional; sensible defaults for GitHub/GitLab) ---
    _raw_edit_uri = raw.get("edit_uri", _default_edit_uri(repo_url))
    if _raw_edit_uri is not None and not isinstance(_raw_edit_uri, str):
        raise ConfigError(f"{cfg_name}: 'edit_uri' must be a string when provided.")
    edit_uri: str | None = _raw_edit_uri or None

    # --- confluence (optional) ---
    # Supports two locations:
    #   confluence:          (top-level, simpler but rejected by MkDocs --strict)
    #   extra.confluence:    (under extra:, accepted by MkDocs in any mode)
    # Top-level takes precedence when both are present.
    confluence: ConfluenceConfig | None = None
    raw_conf = raw.get("confluence")
    if raw_conf is None:
        extra = raw.get("extra")
        if isinstance(extra, dict):
            raw_conf = extra.get("confluence")
    if raw_conf is not None:
        if not isinstance(raw_conf, dict):
            raise ConfigError(f"{cfg_name}: 'confluence' must be a mapping when present.")

        base_url = raw_conf.get("base_url")
        if not isinstance(base_url, str) or not base_url.strip():
            raise ConfigError(f"{cfg_name}: 'confluence.base_url' is required and must be a non-empty string.")

        # Security: require HTTPS so credentials are never sent in plaintext.
        parsed_url = urlparse(base_url.strip())
        if parsed_url.scheme != "https":
            raise ConfigError(
                f"{cfg_name}: 'confluence.base_url' must use HTTPS (got "
                f"{parsed_url.scheme!r}). Plain HTTP would transmit credentials in "
                "cleartext."
            )

        allow_any_host = bool(raw_conf.get("allow_any_host", False))

        # Security: guard against a repo-controlled base_url redirecting credentials
        # to an attacker host.  Non-Atlassian Cloud hosts require an explicit opt-in.
        host = parsed_url.hostname or ""
        _is_atlassian = host == "atlassian.net" or host.endswith(".atlassian.net")
        if not _is_atlassian and not allow_any_host:
            raise ConfigError(
                f"{cfg_name}: 'confluence.base_url' host {host!r} is not an "
                "Atlassian Cloud domain (*.atlassian.net). If you are using a "
                "self-hosted Confluence instance, add 'allow_any_host: true' under "
                "the 'confluence:' block to acknowledge this."
            )

        space_key: str | None = raw_conf.get("space_key") or None
        if space_key:
            space_key = space_key.strip() or None

        parent_page_id: str | None = None
        raw_parent = raw_conf.get("parent_page_id")
        if raw_parent is not None:
            parent_page_id = str(raw_parent)

        if not space_key and not parent_page_id:
            raise ConfigError(
                f"{cfg_name}: 'confluence.space_key' or 'confluence.parent_page_id' is required. "
                "Provide at least one so the publisher can locate the target space."
            )

        email = raw_conf.get("email")
        if not isinstance(email, str) or not email.strip():
            raise ConfigError(f"{cfg_name}: 'confluence.email' is required and must be a non-empty string.")

        # Token lookup order: YAML value → CONFLUENCE_API_TOKEN env → MK2CONF_TOKEN env
        token: str = raw_conf.get("token") or ""
        if not token:
            token = os.environ.get("CONFLUENCE_API_TOKEN", "")
        if not token:
            token = os.environ.get("MK2CONF_TOKEN", "")

        # changelog (optional) — path relative to docs_dir
        changelog_file: str | None = None
        raw_changelog = raw_conf.get("changelog")
        if raw_changelog is not None:
            cl_str = str(raw_changelog).strip()
            if cl_str:
                candidate = (docs_dir / cl_str).resolve()
                try:
                    candidate.relative_to(docs_dir)
                except ValueError:
                    raise ConfigError(
                        f"{cfg_name}: 'confluence.changelog' path {cl_str!r} "
                        "escapes docs_dir. The path must be relative to the docs directory."
                    ) from None
                changelog_file = cl_str

        # exclude_properties (optional) — raw front matter keys to omit from
        # the Page Properties table. Pure list of literal keys, no wildcards.
        raw_exclude = raw_conf.get("exclude_properties")
        if raw_exclude is None:
            exclude_properties: tuple[str, ...] = ()
        elif isinstance(raw_exclude, list):
            exclude_properties = tuple(str(k) for k in raw_exclude)
        else:
            raise ConfigError(
                f"{cfg_name}: 'confluence.exclude_properties' must be a list of "
                f"front matter keys, got {type(raw_exclude).__name__}."
            )

        # attachment_preview (optional) — render PDF/Office attachment links inline
        raw_preview = raw_conf.get("attachment_preview", False)
        if not isinstance(raw_preview, bool):
            raise ConfigError(
                f"{cfg_name}: 'confluence.attachment_preview' must be a boolean, "
                f"got {type(raw_preview).__name__}."
            )
        attachment_preview = raw_preview

        # exclude_attachments (optional) — extensions of linked local files that
        # are never uploaded. Normalised to lowercase with a leading dot.
        raw_excl_att = raw_conf.get("exclude_attachments", list(DEFAULT_EXCLUDE_ATTACHMENTS))
        if raw_excl_att is None:
            raw_excl_att = []
        if not isinstance(raw_excl_att, list) or not all(
            isinstance(ext, str) and ext.strip().lstrip(".") for ext in raw_excl_att
        ):
            raise ConfigError(
                f"{cfg_name}: 'confluence.exclude_attachments' must be a list of "
                "file extensions (e.g. ['.yml', '.yaml'])."
            )
        exclude_attachments = tuple(
            "." + ext.strip().lstrip(".").lower() for ext in raw_excl_att
        )

        # children_macro (optional) — child page list on section index pages
        raw_children = raw_conf.get("children_macro", True)
        if not isinstance(raw_children, bool):
            raise ConfigError(
                f"{cfg_name}: 'confluence.children_macro' must be a boolean, "
                f"got {type(raw_children).__name__}."
            )
        children_macro = raw_children

        # admonitions (optional) — map custom admonition kinds onto built-in ones.
        # Only the shape is checked here; the emitter owns the target vocabulary
        # and warns about unknown targets, since loader sits below it in the layering.
        raw_admonitions = raw_conf.get("admonitions", {})
        if not isinstance(raw_admonitions, dict):
            raise ConfigError(
                f"{cfg_name}: 'confluence.admonitions' must be a mapping of "
                f"custom kind to built-in kind, got {type(raw_admonitions).__name__}."
            )
        admonitions: dict[str, str] = {}
        for key, value in raw_admonitions.items():
            if not isinstance(key, str) or not key.strip():
                raise ConfigError(
                    f"{cfg_name}: 'confluence.admonitions' keys must be non-empty strings."
                )
            if not isinstance(value, str) or not value.strip():
                raise ConfigError(
                    f"{cfg_name}: 'confluence.admonitions.{key}' must be a non-empty "
                    "string naming a built-in admonition kind (e.g. 'tip', 'warning')."
                )
            # Admonition kinds are case-insensitive in Markdown; normalise both sides.
            admonitions[key.strip().lower()] = value.strip().lower()

        # math (optional) — how pymdownx.arithmatex formulas are rendered
        raw_math = raw_conf.get("math", "code")
        if raw_math not in MATH_MODES:
            raise ConfigError(
                f"{cfg_name}: 'confluence.math' must be one of "
                f"{', '.join(MATH_MODES)}, got {raw_math!r}."
            )
        math = str(raw_math)
        mermaid_render = str(raw_conf.get("mermaid_render", "kroki"))
        # Formulas go to the Kroki server mermaid_render names; "none" names none.
        if math == "kroki" and mermaid_render == "none":
            raise ConfigError(
                f"{cfg_name}: 'confluence.math: kroki' needs a Kroki server, but "
                "'mermaid_render' is 'none'. Set 'mermaid_render: kroki:<url>' for your "
                "own server, or 'mermaid_render: kroki' for the public kroki.io."
            )
        # title_prefix (optional) — kept verbatim so a trailing space or
        # separator survives.
        title_prefix = raw_conf.get("title_prefix")
        if title_prefix is None:
            title_prefix = ""
        elif not isinstance(title_prefix, str):
            raise ConfigError(
                f"{cfg_name}: 'confluence.title_prefix' must be a string, "
                f"got {type(title_prefix).__name__}."
            )

        confluence = ConfluenceConfig(
            base_url=base_url.rstrip("/"),
            space_key=space_key,
            email=email.strip(),
            token=token,
            parent_page_id=parent_page_id,
            full_width=bool(raw_conf.get("full_width", True)),
            nav_file=str(raw_conf.get("nav_file", ".pages")),
            mermaid_render=mermaid_render,
            github_repo=str(raw_conf["github_repo"]) if raw_conf.get("github_repo") else None,
            github_token=(str(raw_conf["github_token"]) if raw_conf.get("github_token")
                          else os.environ.get("GITHUB_TOKEN") or None),
            github_base_branch=str(raw_conf.get("github_base_branch", "main")),
            allow_any_host=allow_any_host,
            changelog_file=changelog_file,
            exclude_properties=exclude_properties,
            attachment_preview=attachment_preview,
            exclude_attachments=exclude_attachments,
            children_macro=children_macro,
            admonitions=admonitions,
            math=math,
            title_prefix=title_prefix,
        )

    # --- extra_css (optional) ---
    raw_extra_css = raw.get("extra_css")
    extra_styles: ExtraStyles | None = None
    if isinstance(raw_extra_css, list) and raw_extra_css:
        css_entries = [str(e) for e in raw_extra_css if isinstance(e, str)]
        if css_entries:
            parsed = load_extra_styles(docs_dir, css_entries)
            extra_styles = None if parsed.is_empty() else parsed

    return MkDocsConfig(
        site_name=site_name.strip(),
        docs_dir=docs_dir,
        repo_url=repo_url,
        edit_uri=edit_uri,
        site_url=site_url,
        nav=nav,
        confluence=confluence,
        extra_styles=extra_styles,
        arithmatex=_arithmatex_config(raw.get("markdown_extensions")),
    )
