#!/usr/bin/env python3
"""
profile_cards.py: draw GitHub profile README cards, including lines-of-code
statistics, as SVG files.

It runs in a scheduled GitHub Actions workflow in your profile repository
(<username>/<username>) and needs only Python 3.11+ and git.

How the numbers are worked out
  * Repositories: the ones you own, plus every repository GitHub lists under
    your commit contributions for each year since you joined. Forks and
    excluded repositories are left out.
  * Your commits: GitHub's own author matching on each default branch, the
    same matching that drives your contribution graph. Merge commits are
    skipped.
  * Lines of code: `git log --numstat` over those commits in a temporary bare
    clone. Each file is assigned a language by its extension, after the path
    and language exclusions and a per-file size cap. Clones are deleted
    straight away.

The SVGs contain aggregate numbers only. Private repositories are grouped
or hidden by default and are never named in the logs, which are public on
a public repository.

Usage
  python scripts/profile_cards.py --config cards.toml --out cards
  python scripts/profile_cards.py --demo --out preview   # sample data, no token
"""

from __future__ import annotations

import argparse
import base64
import calendar
import datetime as dt
import hashlib
import html
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_EXCLUDE_LANGUAGES = [
    "JSON", "YAML", "Markdown", "MDX", "XML", "TOML", "Text", "CSV", "SVG",
    "Jupyter Notebook",
]

DEFAULT_EXCLUDE_PATHS = [
    # dependency, build and output folders
    "node_modules/", "bower_components/", "vendor/", "third_party/", "Pods/",
    "dist/", "build/", "out/", "bin/", "obj/", "target/", ".next/", ".nuxt/",
    "coverage/", "__pycache__/", ".venv/", "venv/", "**/wwwroot/lib/",
    # lock files and minified or generated code
    "*.lock", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml",
    "packages.lock.json", "go.sum", "*.min.js", "*.min.css", "*.map",
    "*.Designer.cs", "*ModelSnapshot.cs", "*.g.cs", "*.g.i.cs", "*.generated.*",
    "*.pb.go", "*_pb2.py", "*.snap",
]

DEFAULTS: dict = {
    "general": {
        "time_range": "all",
        "loc_metric": "changed",
        "include_private": True,
        "private_repos": "group",
        "include_forks": False,
        "exclude_repos": [],
        "exclude_languages": DEFAULT_EXCLUDE_LANGUAGES,
        "exclude_paths": DEFAULT_EXCLUDE_PATHS,
        "max_lines_per_file": 5000,
        "max_repo_size_mb": 2000,
        "extra_extensions": {},
        "language_colors": {},
    },
    "theme": {
        "name": "departures",
        "font": "barlow",
        "hide_border": False,
        "border_radius": 10,
        "colors": {},
    },
    "profile": {
        "name": "",      # split-flap name on the banner; defaults to your GitHub name or username
        "role": "",      # shown beside the name
        "board": [],     # departures rows: {flight, destination, remarks}
    },
    "layout": {
        "match_heights": [["overview", "languages"], ["repositories", "activity"]],
    },
    "cards": {
        "banner": {"enabled": True},
        "overview": {"enabled": True, "title": "", "hide": []},
        "languages": {
            "enabled": True, "title": "", "count": 8, "layout": "compact",
            "show_percent": True,
        },
        "repositories": {"enabled": True, "title": "", "count": 6},
        "activity": {"enabled": True, "title": "", "months": 12},
        "skyline": {"enabled": True, "title": ""},
        "flow": {"enabled": True, "title": ""},
        "deploy": {"enabled": True, "title": ""},
    },
}

FREEFORM_TABLES = {"colors", "extra_extensions", "language_colors"}   # tables taken as written
CARD_NAMES = ["banner", "flow", "deploy", "skyline", "overview", "languages", "repositories", "activity"]
OVERVIEW_ITEMS = ["stars", "commits", "prs", "issues", "repos", "contributions", "streak"]
PALETTE_KEYS = ["bg", "border", "title", "text", "muted", "track", "added", "removed", "accent", "accent2"]
HEX_COLOR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")


class ConfigError(ValueError):
    pass


def _merge(base: dict, override: dict, prefix: str = "") -> dict:
    out = dict(base)
    for key, value in override.items():
        if key not in base:
            warn(f"Unknown setting '{prefix}{key}' in the config file was ignored.")
            continue
        if isinstance(base[key], dict) and key not in FREEFORM_TABLES:
            if not isinstance(value, dict):
                raise ConfigError(f"'{prefix}{key}' must be a table.")
            out[key] = _merge(base[key], value, f"{prefix}{key}.")
        else:
            out[key] = value
    return out


def load_config(path: Path | None) -> dict:
    user: dict = {}
    if path and path.exists():
        with path.open("rb") as fh:
            try:
                user = tomllib.load(fh)
            except tomllib.TOMLDecodeError as err:
                raise ConfigError(f"{path} is not valid TOML: {err}") from None
    elif path:
        warn(f"{path} not found; using the default settings.")
    cfg = _merge(DEFAULTS, user)
    _validate(cfg)
    return cfg


def _validate(cfg: dict) -> None:
    g, t, c, lay = cfg["general"], cfg["theme"], cfg["cards"], cfg["layout"]

    def need(ok: bool, message: str) -> None:
        if not ok:
            raise ConfigError(message)

    need(isinstance(g["time_range"], str) and re.fullmatch(r"all|\d+[dmy]", g["time_range"]) is not None,
         'general.time_range must be "all" or a span such as "1y", "6m" or "90d".')
    need(g["loc_metric"] in ("changed", "added"), 'general.loc_metric must be "changed" or "added".')
    need(g["private_repos"] in ("group", "hide", "show"),
         'general.private_repos must be "group", "hide" or "show".')
    for key in ("include_private", "include_forks"):
        need(isinstance(g[key], bool), f"general.{key} must be true or false.")
    for key in ("exclude_repos", "exclude_languages", "exclude_paths"):
        need(isinstance(g[key], list) and all(isinstance(x, str) for x in g[key]),
             f"general.{key} must be a list of strings.")
    for key in ("max_lines_per_file", "max_repo_size_mb"):
        need(isinstance(g[key], int) and g[key] > 0, f"general.{key} must be a positive whole number.")
    for ext, lang in g["extra_extensions"].items():
        need(isinstance(lang, str) and ext.startswith("."),
             'general.extra_extensions entries look like ".ext" = "Language".')
    for lang, color in g["language_colors"].items():
        need(isinstance(color, str) and HEX_COLOR.fullmatch(color) is not None,
             f'general.language_colors."{lang}" must be a hex colour such as "#3178c6".')

    need(t["name"] in THEMES, f"theme.name must be one of: {', '.join(THEMES)}.")
    need(t["font"] in ("barlow", "system"), 'theme.font must be "barlow" or "system".')
    need(isinstance(t["hide_border"], bool), "theme.hide_border must be true or false.")
    need(isinstance(t["border_radius"], (int, float)) and 0 <= t["border_radius"] <= 30,
         "theme.border_radius must be between 0 and 30.")
    for key, color in t["colors"].items():
        need(key in PALETTE_KEYS, f"theme.colors.{key} is not a colour slot ({', '.join(PALETTE_KEYS)}).")
        need(isinstance(color, str) and HEX_COLOR.fullmatch(color) is not None,
             f'theme.colors.{key} must be a hex colour such as "#0969da".')

    for name in ("overview", "languages", "repositories", "activity"):
        need(isinstance(c[name]["enabled"], bool), f"cards.{name}.enabled must be true or false.")
        need(isinstance(c[name]["title"], str), f"cards.{name}.title must be text.")
    need(isinstance(c["banner"]["enabled"], bool), "cards.banner.enabled must be true or false.")
    need(isinstance(c["skyline"]["enabled"], bool), "cards.skyline.enabled must be true or false.")
    need(isinstance(c["skyline"]["title"], str), "cards.skyline.title must be text.")
    for name in ("flow", "deploy"):
        need(isinstance(c[name]["enabled"], bool), f"cards.{name}.enabled must be true or false.")
        need(isinstance(c[name]["title"], str), f"cards.{name}.title must be text.")
    prof = cfg["profile"]
    need(isinstance(prof["name"], str) and len(prof["name"]) <= 16, "profile.name must be text of 16 characters or fewer.")
    need(isinstance(prof["role"], str), "profile.role must be text.")
    need(isinstance(prof["board"], list) and len(prof["board"]) <= 6, "profile.board takes up to 6 rows.")
    for row in prof["board"]:
        need(isinstance(row, dict) and isinstance(row.get("destination"), str)
             and all(isinstance(row.get(k, ""), str) for k in ("flight", "remarks", "color")),
             'Each [[profile.board]] row needs destination = "..." (flight and remarks are optional text).')
    bad = [x for x in c["overview"]["hide"] if x not in OVERVIEW_ITEMS]
    need(not bad, f"cards.overview.hide accepts: {', '.join(OVERVIEW_ITEMS)}.")
    need(isinstance(c["languages"]["count"], int) and 1 <= c["languages"]["count"] <= 20,
         "cards.languages.count must be between 1 and 20.")
    need(c["languages"]["layout"] in ("compact", "bars"), 'cards.languages.layout must be "compact" or "bars".')
    need(isinstance(c["languages"]["show_percent"], bool), "cards.languages.show_percent must be true or false.")
    need(isinstance(c["repositories"]["count"], int) and 1 <= c["repositories"]["count"] <= 15,
         "cards.repositories.count must be between 1 and 15.")
    need(isinstance(c["activity"]["months"], int) and 3 <= c["activity"]["months"] <= 36,
         "cards.activity.months must be between 3 and 36.")
    pairs = lay["match_heights"]
    need(isinstance(pairs, list) and all(isinstance(grp, list) and all(x in CARD_NAMES for x in grp) for grp in pairs),
         f"layout.match_heights must be a list of groups of card names ({', '.join(CARD_NAMES)}).")


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------

def add_months(when: dt.datetime, months: int) -> dt.datetime:
    y, m = divmod(when.month - 1 + months, 12)
    year, month = when.year + y, m + 1
    day = min(when.day, calendar.monthrange(year, month)[1])
    return when.replace(year=year, month=month, day=day)


def parse_since(spec: str, now: dt.datetime) -> dt.datetime | None:
    if spec == "all":
        return None
    n, unit = int(spec[:-1]), spec[-1]
    if unit == "d":
        return now - dt.timedelta(days=n)
    return add_months(now, -(n if unit == "m" else 12 * n))


def range_label(spec: str) -> str:
    if spec == "all":
        return "all time"
    n, unit = int(spec[:-1]), spec[-1]
    if unit == "y" and n == 1:
        return "past year"
    word = {"d": "day", "m": "month", "y": "year"}[unit]
    return f"past {n} {word}{'' if n == 1 else 's'}"


def month_keys(end: dt.datetime, count: int) -> list[str]:
    first = add_months(end.replace(day=1), -(count - 1))
    return [add_months(first, i).strftime("%Y-%m") for i in range(count)]


# ---------------------------------------------------------------------------
# Languages (colours follow GitHub Linguist)
# ---------------------------------------------------------------------------

_LANGUAGE_TABLE = [
    # name, colour, extensions, special file names
    ("C#", "#178600", ".cs .csx", ""),
    ("HTML+Razor", "#512be4", ".cshtml .razor", ""),
    ("F#", "#b845fc", ".fs .fsi .fsx", ""),
    ("Visual Basic .NET", "#945db7", ".vb", ""),
    ("TypeScript", "#3178c6", ".ts .tsx .mts .cts", ""),
    ("JavaScript", "#f1e05a", ".js .jsx .mjs .cjs", ""),
    ("Python", "#3572A5", ".py .pyi .pyw", ""),
    ("Jupyter Notebook", "#DA5B0B", ".ipynb", ""),
    ("Java", "#b07219", ".java", ""),
    ("Kotlin", "#A97BFF", ".kt .kts", ""),
    ("Scala", "#c22d40", ".scala .sc", ""),
    ("Groovy", "#4298b8", ".groovy .gvy", "Jenkinsfile"),
    ("Gradle", "#02303a", ".gradle", ""),
    ("Go", "#00ADD8", ".go", ""),
    ("Rust", "#dea584", ".rs", ""),
    ("C", "#555555", ".c .h", ""),
    ("C++", "#f34b7d", ".cpp .cc .cxx .c++ .hpp .hh .hxx .ino", ""),
    ("Objective-C", "#438eff", ".m", ""),
    ("Objective-C++", "#6866fb", ".mm", ""),
    ("Swift", "#F05138", ".swift", ""),
    ("Dart", "#00B4AB", ".dart", ""),
    ("PHP", "#4F5D95", ".php .phtml", ""),
    ("Ruby", "#701516", ".rb .rake .gemspec", "Gemfile Rakefile Podfile Vagrantfile Fastfile"),
    ("Shell", "#89e051", ".sh .bash .zsh .ksh", ""),
    ("PowerShell", "#012456", ".ps1 .psm1 .psd1", ""),
    ("Batchfile", "#C1F12E", ".bat .cmd", ""),
    ("SQL", "#e38c00", ".sql", ""),
    ("Bicep", "#519aba", ".bicep .bicepparam", ""),
    ("HCL", "#844FBA", ".tf .tfvars .hcl", ""),
    ("Dockerfile", "#384d54", ".dockerfile", "Dockerfile Containerfile"),
    ("Makefile", "#427819", ".mk .mak", "Makefile GNUmakefile makefile"),
    ("CMake", "#DA3434", ".cmake", "CMakeLists.txt"),
    ("HTML", "#e34c26", ".html .htm .xhtml", ""),
    ("CSS", "#663399", ".css", ""),
    ("SCSS", "#c6538c", ".scss", ""),
    ("Sass", "#a53b70", ".sass", ""),
    ("Less", "#1d365d", ".less", ""),
    ("Stylus", "#ff6347", ".styl", ""),
    ("Vue", "#41b883", ".vue", ""),
    ("Svelte", "#ff3e00", ".svelte", ""),
    ("Astro", "#ff5a03", ".astro", ""),
    ("Handlebars", "#f7931e", ".hbs .handlebars", ""),
    ("Pug", "#a86454", ".pug", ""),
    ("EJS", "#a91e50", ".ejs", ""),
    ("Twig", "#c1d026", ".twig", ""),
    ("Liquid", "#67b8de", ".liquid", ""),
    ("GraphQL", "#e10098", ".graphql .gql", ""),
    ("Protocol Buffer", "#4285f4", ".proto", ""),
    ("Prisma", "#0c344b", ".prisma", ""),
    ("Lua", "#000080", ".lua", ""),
    ("R", "#198CE7", ".r", ""),
    ("Julia", "#a270ba", ".jl", ""),
    ("Elixir", "#6e4a7e", ".ex .exs", ""),
    ("Erlang", "#B83998", ".erl .hrl", ""),
    ("Haskell", "#5e5086", ".hs .lhs", ""),
    ("Clojure", "#db5855", ".clj .cljs .cljc .edn", ""),
    ("OCaml", "#ef7a08", ".ml .mli", ""),
    ("Elm", "#60B5CC", ".elm", ""),
    ("Zig", "#ec915c", ".zig", ""),
    ("Nim", "#ffc200", ".nim", ""),
    ("Crystal", "#000100", ".cr", ""),
    ("Solidity", "#AA6746", ".sol", ""),
    ("Perl", "#0298c3", ".pl .pm", ""),
    ("CoffeeScript", "#244776", ".coffee", ""),
    ("ReScript", "#ed5051", ".res .resi", ""),
    ("PureScript", "#1D222D", ".purs", ""),
    ("Vim Script", "#199f4b", ".vim", ""),
    ("Emacs Lisp", "#c065db", ".el", ""),
    ("Common Lisp", "#3fb68b", ".lisp .cl", ""),
    ("Scheme", "#1e4aec", ".scm .ss", ""),
    ("Racket", "#3c5caa", ".rkt", ""),
    ("Assembly", "#6E4C13", ".asm .s", ""),
    ("Fortran", "#4d41b1", ".f .f90 .f95 .for", ""),
    ("Ada", "#02f88c", ".ada .adb .ads", ""),
    ("Pascal", "#E3F171", ".pas .dpr .lpr", ""),
    ("ABAP", "#E8274B", ".abap", ""),
    ("Apex", "#1797c0", ".apex .trigger", ""),
    ("Cuda", "#3A4E3A", ".cu .cuh", ""),
    ("GLSL", "#5686a5", ".glsl .vert .frag", ""),
    ("HLSL", "#aace60", ".hlsl", ""),
    ("SystemVerilog", "#DAE1C2", ".sv .svh", ""),
    ("VHDL", "#adb2cb", ".vhd .vhdl", ""),
    ("Nix", "#7e7eff", ".nix", ""),
    ("Starlark", "#76d275", ".bzl .star", "BUILD.bazel WORKSPACE"),
    ("TeX", "#3D6117", ".tex", ""),
    ("XSLT", "#EB8CEB", ".xsl .xslt", ""),
    # Data, markup and prose (left out by default via exclude_languages)
    ("Markdown", "#083fa1", ".md .markdown", ""),
    ("MDX", "#fcb32c", ".mdx", ""),
    ("JSON", "#292929", ".json .jsonc .json5", ""),
    ("YAML", "#cb171e", ".yml .yaml", ""),
    ("XML", "#0060ac", ".xml .csproj .vbproj .fsproj .props .targets .xaml .plist", ""),
    ("TOML", "#9c4221", ".toml", ""),
    ("Text", "#8c959f", ".txt", ""),
    ("CSV", "#237346", ".csv .tsv", ""),
    ("SVG", "#ff9900", ".svg", ""),
]


class Languages:
    def __init__(self, extra_extensions: dict, extra_colors: dict) -> None:
        self.colors: dict[str, str] = {}
        self.by_ext: dict[str, str] = {}
        self.by_name: dict[str, str] = {}
        for name, color, exts, names in _LANGUAGE_TABLE:
            self.colors[name] = color
            for ext in exts.split():
                self.by_ext[ext] = name
            for fname in names.split():
                self.by_name[fname] = name
        for ext, name in extra_extensions.items():
            self.by_ext[ext.lower()] = name
        self.colors.update(extra_colors)

    def lookup(self, path: str) -> str | None:
        name = path.rsplit("/", 1)[-1]
        if name in self.by_name:
            return self.by_name[name]
        lower = name.lower()
        if lower.startswith("dockerfile") or lower.startswith("containerfile"):
            return "Dockerfile"
        dot = lower.rfind(".")
        if dot <= 0:
            return None
        return self.by_ext.get(lower[dot:])

    def color(self, language: str) -> str:
        if language in self.colors:
            return self.colors[language]
        hue = int(hashlib.sha1(language.encode()).hexdigest()[:4], 16) % 360
        return _hsl_to_hex(hue, 0.55, 0.55)


# ---------------------------------------------------------------------------
# Path exclusions (gitignore-style patterns)
# ---------------------------------------------------------------------------

class PathFilter:
    """Gitignore-style matching.

    "name"   matches a file or folder with that name at any depth
    "dir/"   matches everything inside folders with that name, at any depth
    "a/b"    a pattern containing "/" is anchored at the repository root
    "**/"    matches any number of folders; "*" and "?" stay within one segment
    Matching ignores case.
    """

    def __init__(self, patterns: list[str]) -> None:
        rules = [self._compile(p).pattern for p in patterns if p.strip()]
        # one combined pattern: a single regex call per file instead of one per rule
        self._combined = re.compile("|".join(f"(?:{r})" for r in rules), re.IGNORECASE) if rules else None

    @staticmethod
    def _compile(pattern: str) -> re.Pattern:
        pat = pattern.strip()
        dir_only = pat.endswith("/")
        pat = pat.rstrip("/")
        anchored = "/" in pat
        pat = pat.lstrip("/")
        rx, i = "", 0
        while i < len(pat):
            if pat.startswith("**/", i):
                rx, i = rx + "(?:.*/)?", i + 3
            elif pat.startswith("/**", i) and i + 3 == len(pat):
                rx, i = rx + "/.*", i + 3
            elif pat.startswith("**", i):
                rx, i = rx + ".*", i + 2
            elif pat[i] == "*":
                rx, i = rx + "[^/]*", i + 1
            elif pat[i] == "?":
                rx, i = rx + "[^/]", i + 1
            else:
                rx, i = rx + re.escape(pat[i]), i + 1
        prefix = "^" if anchored else "^(?:.*/)?"
        suffix = "/.*$" if dir_only else "(?:/.*)?$"
        return re.compile(prefix + rx + suffix, re.IGNORECASE)

    def excluded(self, path: str) -> bool:
        return bool(self._combined and self._combined.match(path))


# ---------------------------------------------------------------------------
# GitHub GraphQL API
# ---------------------------------------------------------------------------

REPO_FIELDS = """
fragment RepoFields on Repository {
  nameWithOwner isPrivate isFork stargazerCount diskUsage
  owner { login }
  defaultBranchRef { name }
}
"""

# ROOT becomes `viewer` (personal token: you, including private work) or
# `user(login: $login)` (the workflow's built-in token: public data only).
PROFILE_BODY = """{
  ROOT {
    id login name createdAt
    followers { totalCount }
    pullRequests { totalCount }
    issues { totalCount }
    contributionsCollection {
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date contributionCount } }
      }
    }
  }
}"""

OWNED_BODY = """{
  ROOT {
    repositories(first: 100, after: $cursor, ownerAffiliations: [OWNER]PRIVACY,
                 orderBy: {field: PUSHED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes { ...RepoFields }
    }
  }
}"""

CONTRIBUTED_BODY = """{
  ROOT {
    contributionsCollection(from: $from, to: $to) {
      commitContributionsByRepository(maxRepositories: 100) {
        repository { ...RepoFields }
      }
    }
  }
}"""

HISTORY_QUERY = """
query($owner: String!, $name: String!, $author: ID!, $since: GitTimestamp, $cursor: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef {
      target {
        ... on Commit {
          history(first: 100, after: $cursor, author: {id: $author}, since: $since) {
            pageInfo { hasNextPage endCursor }
            nodes { oid }
          }
        }
      }
    }
  }
}
"""


def build_query(body: str, variables: list[str], public: bool, fragments: str = "") -> str:
    decls = list(variables) + (["$login: String!"] if public else [])
    head = f"query({', '.join(decls)})" if decls else "query"
    body = body.replace("ROOT", "user(login: $login)" if public else "viewer")
    body = body.replace("PRIVACY", ", privacy: PUBLIC" if public else "")
    return f"{fragments}{head} {body}"


class GitHubError(RuntimeError):
    pass


class GitHub:
    """GraphQL client. With `login` set it reads that user's public data (built-in workflow token)."""

    def __init__(self, token: str, url: str, login: str | None = None) -> None:
        self.token = token
        self.url = url
        self.login = login

    @property
    def public(self) -> bool:
        return self.login is not None

    def root(self, body: str, variables: tuple[str, ...] = (), fragments: str = "", **values) -> dict:
        """Run a query against `viewer` or `user(login:)` and return that object."""
        if self.public:
            values["login"] = self.login
        data = self.query(build_query(body, list(variables), self.public, fragments), **values)
        node = data.get("user" if self.public else "viewer")
        if node is None:
            raise GitHubError(f"GitHub user '{self.login}' was not found.")
        return node

    def query(self, query: str, **variables) -> dict:
        body = json.dumps({"query": query, "variables": variables}).encode()
        delay, attempts = 5, 6
        for attempt in range(1, attempts + 1):
            request = urllib.request.Request(self.url, data=body, method="POST", headers={
                "Authorization": f"bearer {self.token}",
                "Content-Type": "application/json",
                "User-Agent": "profile-cards",
            })
            try:
                with urllib.request.urlopen(request, timeout=90) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                text = err.read().decode("utf-8", "replace")[:300]
                if err.code == 401:
                    raise GitHubError("GitHub rejected the token (HTTP 401). "
                                      "Check that the CARDS_TOKEN secret holds a valid, unexpired token.") from None
                retry_after = err.headers.get("Retry-After", "")
                throttled = err.code == 429 or (err.code == 403 and ("rate limit" in text.lower() or retry_after))
                if (throttled or err.code >= 500) and attempt < attempts:
                    wait = int(retry_after) if retry_after.isdigit() else delay
                    log(f"  GitHub answered HTTP {err.code}; retrying in {wait}s")
                    time.sleep(wait)
                    delay = min(delay * 2, 120)
                    continue
                raise GitHubError(f"GitHub API error (HTTP {err.code}): {text}") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
                if attempt < attempts:
                    time.sleep(delay)
                    delay = min(delay * 2, 120)
                    continue
                raise GitHubError(f"Could not reach the GitHub API: {err}") from None
            errors = payload.get("errors") or []
            if errors:
                if any(e.get("type") == "RATE_LIMITED" for e in errors) and attempt < attempts:
                    log("  GraphQL rate limit reached; waiting 60s")
                    time.sleep(60)
                    continue
                raise GitHubError("; ".join(e.get("message", "unknown error") for e in errors))
            return payload["data"]
        raise GitHubError("GitHub API kept failing after several retries.")


@dataclass
class Repo:
    name_with_owner: str
    owner: str
    private: bool
    fork: bool
    stars: int
    disk_kb: int
    default_branch: str | None
    owned: bool = False

    @staticmethod
    def from_node(node: dict, owned: bool = False) -> "Repo":
        return Repo(
            name_with_owner=node["nameWithOwner"],
            owner=node["owner"]["login"],
            private=bool(node["isPrivate"]),
            fork=bool(node["isFork"]),
            stars=int(node.get("stargazerCount") or 0),
            disk_kb=int(node.get("diskUsage") or 0),
            default_branch=(node.get("defaultBranchRef") or {}).get("name"),
            owned=owned,
        )


def discover_repos(gh: GitHub, created_at: dt.datetime, since: dt.datetime | None,
                   now: dt.datetime) -> tuple[list[Repo], list[Repo]]:
    """Return (owned repositories, all candidate repositories)."""
    found: dict[str, Repo] = {}
    owned: list[Repo] = []
    cursor = None
    while True:
        conn = gh.root(OWNED_BODY, ("$cursor: String",), REPO_FIELDS, cursor=cursor)["repositories"]
        for node in conn["nodes"]:
            repo = Repo.from_node(node, owned=True)
            owned.append(repo)
            found[repo.name_with_owner.lower()] = repo
        if not conn["pageInfo"]["hasNextPage"]:
            break
        cursor = conn["pageInfo"]["endCursor"]

    first_year = max(created_at.year, since.year if since else created_at.year)
    for year in range(first_year, now.year + 1):
        start = dt.datetime(year, 1, 1, tzinfo=dt.timezone.utc)
        end = min(dt.datetime(year, 12, 31, 23, 59, 59, tzinfo=dt.timezone.utc), now)
        data = gh.root(CONTRIBUTED_BODY, ("$from: DateTime!", "$to: DateTime!"), REPO_FIELDS,
                       **{"from": iso(start), "to": iso(end)})
        for item in data["contributionsCollection"]["commitContributionsByRepository"]:
            repo = Repo.from_node(item["repository"])
            found.setdefault(repo.name_with_owner.lower(), repo)
    return owned, list(found.values())


def authored_commits(gh: GitHub, repo: Repo, author_id: str, since: dt.datetime | None) -> list[str]:
    owner, name = repo.name_with_owner.split("/", 1)
    shas: list[str] = []
    cursor = None
    while True:
        data = gh.query(HISTORY_QUERY, owner=owner, name=name, author=author_id,
                        since=iso(since) if since else None, cursor=cursor)
        ref = ((data.get("repository") or {}).get("defaultBranchRef") or {})
        history = (ref.get("target") or {}).get("history")
        if not history:
            return shas
        shas.extend(node["oid"] for node in history["nodes"])
        if not history["pageInfo"]["hasNextPage"]:
            return shas
        cursor = history["pageInfo"]["endCursor"]


def iso(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------

PARTIAL_CLONE_MB = 300      # bigger repos where you made few commits are cloned without file contents
PARTIAL_CLONE_MAX_COMMITS = 300


def git_env(token: str | None, server_url: str) -> dict:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = "true"
    if token:
        # Append to any git config already passed through the environment rather than replacing it.
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        n = int(env.get("GIT_CONFIG_COUNT") or 0)
        env[f"GIT_CONFIG_KEY_{n}"] = f"http.{server_url.rstrip('/')}/.extraheader"
        env[f"GIT_CONFIG_VALUE_{n}"] = f"AUTHORIZATION: basic {basic}"
        env["GIT_CONFIG_COUNT"] = str(n + 1)
    return env


def clone(url: str, branch: str, dest: Path, env: dict, partial: bool) -> None:
    cmd = ["git", "clone", "--bare", "--quiet", "--no-tags", "--single-branch", "--branch", branch]
    if partial:
        cmd.append("--filter=blob:none")
    subprocess.run(cmd + [url, str(dest)], env=env, check=True, capture_output=True, timeout=45 * 60)


def numstat(gitdir: Path, shas: list[str], env: dict):
    """Yield (sha, unix_time, [(added, deleted, path), ...]) for non-merge commits."""
    cmd = ["git", "-C", str(gitdir), "log", "--no-walk=unsorted", "--stdin", "--no-merges",
           "-M", "-z", "--numstat", "--format=%x1e%H%x1f%at"]
    proc = subprocess.run(cmd, input="\n".join(shas).encode(), env=env, check=True,
                          capture_output=True, timeout=60 * 60)
    yield from parse_numstat(proc.stdout)


def parse_numstat(raw: bytes):
    for chunk in raw.split(b"\x1e"):
        if not chunk.strip(b"\n\0"):
            continue
        header, _, body = chunk.partition(b"\0")
        sha, _, stamp = header.decode("utf-8", "replace").strip().partition("\x1f")
        tokens = body.split(b"\0")
        files: list[tuple[int, int, str]] = []
        i = 0
        while i < len(tokens):
            token = tokens[i].lstrip(b"\n")
            parts = token.split(b"\t", 2)
            if len(parts) != 3:
                i += 1
                continue
            added, deleted, path = parts
            if path == b"":                     # rename: old and new path follow
                path = tokens[i + 2] if i + 2 < len(tokens) else b""
                i += 3
            else:
                i += 1
            if added == b"-" or deleted == b"-":  # binary file
                continue
            files.append((int(added), int(deleted), path.decode("utf-8", "replace")))
        yield sha, int(stamp or 0), files


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

@dataclass
class Totals:
    added: int = 0
    removed: int = 0

    def add(self, added: int, removed: int) -> None:
        self.added += added
        self.removed += removed

    def value(self, metric: str) -> int:
        return self.added + self.removed if metric == "changed" else self.added


@dataclass
class RepoTotals(Totals):
    name: str = ""
    owner: str = ""
    private: bool = False
    commits: int = 0


@dataclass
class Stats:
    login: str = ""
    name: str = ""
    stars: int = 0
    followers: int = 0
    prs: int = 0
    issues: int = 0
    contributions: int = 0
    current_streak: int = 0
    longest_streak: int = 0
    commits: int = 0
    total: Totals = field(default_factory=Totals)
    languages: dict[str, Totals] = field(default_factory=dict)
    repos: list[RepoTotals] = field(default_factory=list)
    months: dict[str, Totals] = field(default_factory=dict)
    month_order: list[str] = field(default_factory=list)
    calendar: list[tuple[str, int]] = field(default_factory=list)   # (YYYY-MM-DD, contributions), past year

    @property
    def display_name(self) -> str:
        return self.name or self.login

    @property
    def repos_contributed(self) -> int:
        return sum(1 for r in self.repos if r.commits)


def streaks(days: list[tuple[str, int]], today: dt.date) -> tuple[int, int]:
    days = sorted(days)
    longest = run = 0
    for _, count in days:
        run = run + 1 if count > 0 else 0
        longest = max(longest, run)
    current = 0
    for date, count in reversed(days):
        if date > today.isoformat():
            continue
        if count > 0:
            current += 1
        elif date == today.isoformat() and current == 0:
            continue                             # today isn't over yet
        else:
            break
    return current, longest


def collect(cfg: dict, gh: GitHub, token: str, server_url: str) -> Stats:
    g = cfg["general"]
    now = dt.datetime.now(dt.timezone.utc)
    range_since = parse_since(g["time_range"], now)
    activity = cfg["cards"]["activity"]
    month_list = month_keys(now, activity["months"]) if activity["enabled"] else []
    activity_since = (dt.datetime.strptime(month_list[0], "%Y-%m").replace(tzinfo=dt.timezone.utc)
                      if month_list else None)
    fetch_since = None if range_since is None else min(x for x in (range_since, activity_since) if x)

    if gh.public:
        g = {**g, "include_private": False}    # the built-in token only sees public data anyway
    viewer = gh.root(PROFILE_BODY)
    if viewer["login"].endswith("[bot]"):
        raise GitHubError("The token belongs to a bot, not to you. Add a personal access token "
                          "as the CARDS_TOKEN secret (see SETUP.md).")
    calendar_days = [(d["date"], d["contributionCount"])
                     for w in viewer["contributionsCollection"]["contributionCalendar"]["weeks"]
                     for d in w["contributionDays"]]
    current, longest = streaks(calendar_days, now.date())
    stats = Stats(
        login=viewer["login"], name=viewer.get("name") or "",
        followers=viewer["followers"]["totalCount"],
        prs=viewer["pullRequests"]["totalCount"], issues=viewer["issues"]["totalCount"],
        contributions=viewer["contributionsCollection"]["contributionCalendar"]["totalContributions"],
        current_streak=current, longest_streak=longest, month_order=month_list, calendar=sorted(calendar_days),
    )
    stats.months = {key: Totals() for key in month_list}

    created = dt.datetime.fromisoformat(viewer["createdAt"].replace("Z", "+00:00"))
    owned, candidates = discover_repos(gh, created, fetch_since, now)
    stats.stars = sum(r.stars for r in owned if not r.fork and (g["include_private"] or not r.private))

    excluded_repos = PathFilter([p.lower() for p in g["exclude_repos"]])
    repos: list[Repo] = []
    for repo in sorted(candidates, key=lambda r: r.name_with_owner.lower()):
        if repo.fork and not g["include_forks"]:
            continue
        if repo.private and not g["include_private"]:
            continue
        if excluded_repos.excluded(repo.name_with_owner.lower()) or not repo.default_branch:
            continue
        repos.append(repo)
    log(f"Scanning {len(repos)} repositories for commits by @{stats.login} "
        f"({'all time' if fetch_since is None else 'since ' + fetch_since.date().isoformat()}).")

    languages = Languages(g["extra_extensions"], g["language_colors"])
    paths = PathFilter(g["exclude_paths"])
    skip_langs = {x.lower() for x in g["exclude_languages"]}
    max_lines = g["max_lines_per_file"]
    env = git_env(None if gh.public else token, server_url)   # public repos clone without credentials
    oversized_lines = 0
    show_names = g["private_repos"] == "show"
    private_seen = 0

    with tempfile.TemporaryDirectory(prefix="profile-cards-") as tmp:
        for index, repo in enumerate(repos, 1):
            if repo.private:
                private_seen += 1
            label = repo.name_with_owner if (not repo.private or show_names) else f"private repository #{private_seen}"
            prefix = f"[{index}/{len(repos)}] {label}"
            size_mb = repo.disk_kb / 1024
            if size_mb > g["max_repo_size_mb"]:
                log(f"{prefix}: skipped ({size_mb:,.0f} MB is over max_repo_size_mb)")
                continue
            try:
                shas = authored_commits(gh, repo, viewer["id"], fetch_since)
            except GitHubError as err:
                warn(f"{prefix}: skipped, could not read its history ({_redact(str(err), repo, show_names)})")
                continue
            if not shas:
                log(f"{prefix}: no commits by you on its default branch")
                continue
            dest = Path(tmp) / f"repo{index}.git"
            partial = size_mb > PARTIAL_CLONE_MB and len(shas) <= PARTIAL_CLONE_MAX_COMMITS
            url = f"{server_url.rstrip('/')}/{repo.name_with_owner}.git"
            try:
                clone(url, repo.default_branch, dest, env, partial)
                commits = list(numstat(dest, shas, env))
            except subprocess.TimeoutExpired:
                warn(f"{prefix}: skipped, git took too long")
                continue
            except subprocess.CalledProcessError as err:
                detail = (err.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or ["git failed"]
                warn(f"{prefix}: skipped ({_redact(detail[0], repo, show_names)})")
                continue
            finally:
                shutil.rmtree(dest, ignore_errors=True)

            totals = RepoTotals(name=repo.name_with_owner, owner=repo.owner, private=repo.private)
            for _sha, stamp, files in commits:
                when = dt.datetime.fromtimestamp(stamp, dt.timezone.utc)
                in_range = range_since is None or when >= range_since
                month = when.strftime("%Y-%m")
                in_activity = month in stats.months
                if in_range:
                    totals.commits += 1
                for added, deleted, path in files:
                    if paths.excluded(path):
                        continue
                    language = languages.lookup(path)
                    if language is None or language.lower() in skip_langs:
                        continue
                    if added + deleted > max_lines:
                        oversized_lines += added + deleted
                        continue
                    if in_range:
                        totals.add(added, deleted)
                        stats.languages.setdefault(language, Totals()).add(added, deleted)
                    if in_activity:
                        stats.months[month].add(added, deleted)
            stats.commits += totals.commits
            stats.total.add(totals.added, totals.removed)
            stats.repos.append(totals)
            log(f"{prefix}: {totals.commits} commits, +{totals.added:,} / -{totals.removed:,} lines")

    if oversized_lines:
        log(f"Ignored {oversized_lines:,} lines from single-file changes over {max_lines:,} lines "
            "(raise max_lines_per_file to count them).")
    return stats


def _redact(text: str, repo: Repo, show_names: bool) -> str:
    if repo.private and not show_names:
        text = re.sub(re.escape(repo.name_with_owner), "<private>", text, flags=re.IGNORECASE)
    return text


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------

THEMES: dict[str, dict] = {
    # Airport-signage look: navy information panels, signage yellow. Switches with the viewer's light/dark setting.
    "departures": {},
    "departures-light": dict(bg="#ffffff", border="#d5dde8", title="#0b1f3a", text="#1b2a41", muted="#5b6b82",
                             track="#edf1f6", added="#1e9e5a", removed="#d64545", accent="#0b1f3a",
                             accent2="#ffc629"),
    "departures-dark": dict(bg="#0b1f3a", border="#1d3a64", title="#ffffff", text="#e8eef7", muted="#93a6c4",
                            track="#15305a", added="#2bd47e", removed="#ff6b6b", accent="#ffc629",
                            accent2="#ffc629"),
    "light": dict(bg="#ffffff", border="#d1d9e0", title="#1f2328", text="#1f2328", muted="#59636e",
                  track="#eff2f5", added="#1a7f37", removed="#cf222e", accent="#59636e", accent2="#0969da"),
    "dark": dict(bg="#0d1117", border="#3d444d", title="#f0f6fc", text="#e6edf3", muted="#9198a1",
                 track="#212830", added="#3fb950", removed="#f85149", accent="#9198a1", accent2="#4493f8"),
    "dimmed": dict(bg="#22272e", border="#444c56", title="#cdd9e5", text="#adbac7", muted="#768390",
                   track="#2d333b", added="#57ab5a", removed="#e5534b", accent="#768390", accent2="#539bf5"),
    "tokyonight": dict(bg="#1a1b27", border="#2a2e42", title="#70a5fd", text="#c0caf5", muted="#7f88b0",
                       track="#24283b", added="#9ece6a", removed="#f7768e", accent="#bb9af7", accent2="#bb9af7"),
    "dracula": dict(bg="#282a36", border="#3a3c4e", title="#ff79c6", text="#f8f8f2", muted="#9aa5d6",
                    track="#343746", added="#50fa7b", removed="#ff5555", accent="#bd93f9", accent2="#bd93f9"),
    "nord": dict(bg="#2e3440", border="#3b4252", title="#88c0d0", text="#e5e9f0", muted="#a3adbf",
                 track="#3b4252", added="#a3be8c", removed="#bf616a", accent="#81a1c1", accent2="#88c0d0"),
    "auto": {},         # GitHub-style light, switching to dark with the viewer's system setting
    "transparent": {},  # like auto, without a background fill
}
AUTO_PAIRS = {"departures": ("departures-light", "departures-dark"), "auto": ("light", "dark"),
              "transparent": ("light", "dark")}

PAD = 24
WIDTH = 440


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def fmt(n: float) -> str:
    """3962 -> 3,962; 12345 -> 12.3k; 1049100 -> 1.05M; 12345678 -> 12.3M."""
    n = int(round(n))
    sign = "-" if n < 0 else ""
    n = abs(n)
    if n < 10_000:
        return f"{sign}{n:,}"
    for limit, suffix in ((1_000, "k"), (1_000_000, "M"), (1_000_000_000, "B")):
        value = n / limit
        decimals = 2 if (suffix != "k" and value < 10) else (1 if value < 100 else 0)
        text = f"{value:.{decimals}f}"
        if float(text) < 1000 or suffix == "B":
            if "." in text:
                text = text.rstrip("0").rstrip(".")
            return f"{sign}{text}{suffix}"
    return f"{sign}{n}"


def pct(part: float, whole: float) -> str:
    if whole <= 0:
        return "0%"
    p = 100 * part / whole
    if p >= 10:
        return f"{p:.0f}%"
    return f"{p:.1f}%" if p >= 0.1 else "<0.1%"


# Advance widths (per 1000 em) of the embedded Barlow Semi Condensed subset.
_W500_CHARS = ' !"#$%&\'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~\xa0·×—’…−'
_W500_ADV = [200,295,286,634,495,808,619,141,272,272,379,468,227,360,238,395,507,309,480,471,505,471,472,431,478,463,291,260,468,468,468,438,791,533,540,530,544,515,487,535,560,240,507,541,488,623,587,542,522,516,533,507,507,559,529,762,526,514,476,355,395,355,432,445,202,471,492,470,492,478,326,483,487,233,227,467,213,742,487,490,497,497,341,437,322,485,445,659,449,432,408,313,169,313,492,200,213,405,634,155,735,468]
_W600_CHARS = ' !"#$%&\'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~\xa0·×—’…−'
_W600_ADV = [200,302,315,642,501,802,635,153,298,298,380,465,232,364,242,417,509,313,488,478,522,478,479,440,484,480,304,266,465,465,465,456,789,552,542,533,545,513,489,537,557,243,512,549,493,627,588,544,526,521,537,513,516,557,540,771,538,528,480,366,417,366,439,457,213,478,498,477,498,484,333,490,491,235,231,478,219,747,491,490,502,502,342,446,328,489,460,677,466,446,412,334,180,334,501,200,220,413,630,173,755,465]
_ADVANCE = {
    500: dict(zip(_W500_CHARS, _W500_ADV, strict=True)),
    600: dict(zip(_W600_CHARS, _W600_ADV, strict=True)),
}


def text_width(text: str, size: float, weight: int = 500) -> float:
    table = _ADVANCE[600 if weight >= 600 else 500]
    return sum(table.get(ch, 560) for ch in text) * size / 1000


FONT_DIR = Path(__file__).resolve().parent / "fonts"
FONT_FAMILY = "'Barlow Semi Condensed','Roboto Condensed','Arial Narrow','Segoe UI',Helvetica,Arial,sans-serif"
SYSTEM_FAMILY = "-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans',Helvetica,Arial,sans-serif"
_FONT_CSS: str | None = None


def font_face_css() -> str:
    """@font-face rules with the font subsets inlined (an SVG shown as an image can't fetch files)."""
    global _FONT_CSS
    if _FONT_CSS is None:
        rules = []
        for weight in (500, 600):
            path = FONT_DIR / f"barlow-semi-condensed-{weight}.woff2"
            if path.exists():
                data = base64.b64encode(path.read_bytes()).decode()
                rules.append(f"@font-face{{font-family:'Barlow Semi Condensed';font-weight:{weight};"
                             f"src:url(data:font/woff2;base64,{data}) format('woff2')}}")
        note = ("/* Barlow Semi Condensed (c) 2017 The Barlow Project Authors, SIL Open Font License 1.1 */"
                if rules else "")
        _FONT_CSS = note + "".join(rules)
    return _FONT_CSS


def fit(text: str, max_px: float, size: float, weight: int = 500) -> str:
    if text_width(text, size, weight) <= max_px:
        return text
    while text and text_width(text + "…", size, weight) > max_px:
        text = text[:-1]
    return text.rstrip() + "…"


def possessive(name: str) -> str:
    return f"{name}\u2019" if name.endswith(("s", "S")) else f"{name}\u2019s"


def _hex_to_rgb(color: str) -> tuple[float, float, float]:
    c = color.lstrip("#")
    if len(c) in (3, 4):
        c = "".join(ch * 2 for ch in c[:3])
    return tuple(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def _rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{max(0, min(255, round(v * 255))):02x}" for v in rgb)


def _hsl_to_hex(hue: float, sat: float, light: float) -> str:
    import colorsys
    return _rgb_to_hex(colorsys.hls_to_rgb(hue / 360, light, sat))


def luminance(color: str) -> float:
    def channel(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(v) for v in _hex_to_rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def readable_on(color: str, background: str) -> str:
    """Lighten or darken a language colour until it stands out from the background."""
    dark_bg = luminance(background) < 0.2
    rgb = _hex_to_rgb(color)
    target = (1.0, 1.0, 1.0) if dark_bg else (0.0, 0.0, 0.0)
    for _ in range(10):
        lum = luminance(_rgb_to_hex(rgb))
        if (dark_bg and lum >= 0.12) or (not dark_bg and lum <= 0.75):
            break
        rgb = tuple(v + (t - v) * 0.18 for v, t in zip(rgb, target, strict=True))  # type: ignore[assignment]
    return _rgb_to_hex(rgb)


class Painter:
    """Builds the shared <style> block for one card."""

    def __init__(self, theme_cfg: dict) -> None:
        self.cfg = theme_cfg
        name = theme_cfg["name"]
        overrides = theme_cfg["colors"]
        if name in AUTO_PAIRS:
            light, dark = AUTO_PAIRS[name]
            self.base = {**THEMES[light], **overrides}
            self.dark = {**THEMES[dark], **overrides}
        else:
            self.base = {**THEMES[name], **overrides}
            self.dark = None
        self.transparent = name == "transparent"
        self.swatches: dict[str, str] = {}   # css class -> colour
        self._ids = 0

    def new_id(self, prefix: str = "clip") -> str:
        self._ids += 1
        return f"{prefix}{self._ids}"

    def swatch(self, color: str) -> str:
        for cls, existing in self.swatches.items():
            if existing == color:
                return cls
        cls = f"s{len(self.swatches)}"
        self.swatches[cls] = color
        return cls

    def _vars(self, palette: dict) -> str:
        bg = "transparent" if self.transparent else palette["bg"]
        out = [f"--bg:{bg}"] + [f"--{k}:{palette[k]}" for k in PALETTE_KEYS if k != "bg"]
        return ";".join(out)

    def _swatch_css(self, palette: dict) -> str:
        return "".join(f".{cls}{{fill:{readable_on(color, palette['bg'])}}}"
                       for cls, color in self.swatches.items())

    def css(self) -> str:
        border = "none" if self.cfg["hide_border"] else "var(--border)"
        embedded = self.cfg.get("font", "barlow") == "barlow"
        family = FONT_FAMILY if embedded else SYSTEM_FAMILY
        rules = [
            font_face_css() if embedded else "",
            f"svg{{{self._vars(self.base)};font-family:{family};font-weight:500}}",
            f".card{{fill:var(--bg);stroke:{border};stroke-width:1}}",
            ".title{font-size:18px;font-weight:600;fill:var(--title)}",
            ".sub{font-size:13px;fill:var(--muted)}",
            ".label{font-size:14px;fill:var(--text)}",
            ".value{font-size:14px;font-weight:600;fill:var(--text);font-variant-numeric:tabular-nums}",
            ".small{font-size:12px;fill:var(--muted);font-variant-numeric:tabular-nums}",
            ".big{font-size:46px;font-weight:600;fill:var(--title);letter-spacing:-.5px;"
            "font-variant-numeric:tabular-nums}",
            ".muted{fill:var(--muted)}",
            ".track{fill:var(--track)}",
            ".rule{stroke:var(--track);stroke-width:1}",
            ".add{fill:var(--added)}",
            ".del{fill:var(--removed)}",
            ".mark{fill:var(--accent2)}",
            ".icon{fill:none;stroke:var(--accent);stroke-width:1.3;stroke-linecap:round;stroke-linejoin:round}",
            ".icon .dot{fill:var(--accent);stroke:none}",
            self._swatch_css(self.base),
        ]
        if self.dark:
            rules.append(f"@media (prefers-color-scheme:dark){{svg{{{self._vars(self.dark)}}}"
                         f"{self._swatch_css(self.dark)}}}")
        return "".join(rules)


def frame(painter: Painter, height: int, title: str, subtitle: str, body: str, desc: str,
          header_right: str = "") -> str:
    r = painter.cfg["border_radius"]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" '
        f'viewBox="0 0 {WIDTH} {height}" role="img" aria-labelledby="title desc">'
        f'<title id="title">{esc(title)}</title><desc id="desc">{esc(desc)}</desc>'
        f"<style>{painter.css()}</style>"
        f'<rect class="card" x="0.5" y="0.5" width="{WIDTH - 1}" height="{height - 1}" rx="{r}"/>'
        f'<text class="title" x="{PAD}" y="35">{esc(title)}</text>'
        f'<text class="sub" x="{PAD}" y="54">{esc(subtitle)}</text>'
        f"{header_right}{body}</svg>\n"
    )


def _star_points() -> str:
    pts = []
    for k in range(10):
        angle = math.radians(-90 + k * 36)
        radius = 7 if k % 2 == 0 else 3.1
        pts.append(f"{8 + radius * math.cos(angle):.2f},{8.6 + radius * math.sin(angle):.2f}")
    return " ".join(pts)


ICONS = {
    "stars": f'<polygon points="{_star_points()}"/>',
    "commits": '<circle cx="8" cy="8" r="3"/><path d="M1.5 8H5M11 8h3.5"/>',
    "prs": ('<circle cx="4" cy="3.6" r="1.7"/><circle cx="4" cy="12.4" r="1.7"/>'
            '<circle cx="12" cy="12.4" r="1.7"/><path d="M4 5.3v5.4M12 10.7V6.6a2 2 0 0 0-2-2H7.2"/>'
            '<path d="M8.6 3.2 7.2 4.6 8.6 6"/>'),
    "issues": '<circle cx="8" cy="8" r="6.2"/><circle class="dot" cx="8" cy="8" r="1.4"/>',
    "repos": ('<path d="M3.5 12.5V3.5A1.5 1.5 0 0 1 5 2h7.5v9H5a1.5 1.5 0 0 0-1.5 1.5Z"/>'
              '<path d="M3.5 12.5A1.5 1.5 0 0 0 5 14h7.5"/>'),
    "contributions": ('<rect x="2" y="2" width="5" height="5" rx="1"/><rect x="9" y="2" width="5" height="5" rx="1"/>'
                      '<rect x="2" y="9" width="5" height="5" rx="1"/><rect x="9" y="9" width="5" height="5" rx="1"/>'),
    "streak": ('<path d="M8 1.6c.5 2.3 3.7 3.7 3.7 7.3a3.7 3.7 0 0 1-7.4 0c0-1.6.8-2.7 1.7-3.5'
               '.1 1.1.6 1.9 1.3 2.2C7.1 5.9 7.3 3.6 8 1.6Z"/>'),
    "lock": '<rect x="3.5" y="7" width="9" height="7" rx="1.5"/><path d="M5.5 7V5.2a2.5 2.5 0 0 1 5 0V7"/>',
}


def icon(name: str, x: float, y: float) -> str:
    return f'<g class="icon" transform="translate({x:.1f} {y:.1f})">{ICONS[name]}</g>'


def split_bar(painter: Painter, x: float, y: float, width: float, height: float, added: int,
              removed: int, metric: str, scale: float) -> str:
    """Track plus green (added) and red (removed) segments, widths scaled by `scale` (0..1)."""
    rx = height / 2
    out = [f'<rect class="track" x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{height}" rx="{rx}"/>']
    shown = added + (removed if metric == "changed" else 0)
    if shown <= 0 or scale <= 0:
        return "".join(out)
    filled = max(width * scale, height)
    add_w = filled * added / shown
    del_w = filled - add_w
    clip = painter.new_id()
    out.append(f'<clipPath id="{clip}"><rect x="{x:.1f}" y="{y:.1f}" width="{filled:.1f}" '
               f'height="{height}" rx="{rx}"/></clipPath><g clip-path="url(#{clip})">')
    if add_w > 0:
        out.append(f'<rect class="add" x="{x:.1f}" y="{y:.1f}" width="{add_w:.1f}" height="{height}"/>')
    if del_w > 0 and metric == "changed":
        out.append(f'<rect class="del" x="{x + add_w:.1f}" y="{y:.1f}" width="{del_w:.1f}" height="{height}"/>')
    out.append("</g>")
    return "".join(out)


def metric_words(metric: str) -> str:
    return "lines changed" if metric == "changed" else "lines added"


# ---------------------------------------------------------------------------
# Cards
# ---------------------------------------------------------------------------

def render_overview(stats: Stats, cfg: dict, min_height: int = 0) -> str:
    g, card = cfg["general"], cfg["cards"]["overview"]
    painter = Painter(cfg["theme"])
    metric = g["loc_metric"]
    title = card["title"] or f"{possessive(stats.display_name)} GitHub stats"
    subtitle = f"@{stats.login}"
    hide = set(card["hide"])
    days = "day" if stats.current_streak == 1 else "days"
    repos_word = "repo" if stats.repos_contributed == 1 else "repos"
    rows = [
        ("stars", "Stars earned", fmt(stats.stars)),
        ("commits", "Commits", fmt(stats.commits)),
        ("prs", "Pull requests", fmt(stats.prs)),
        ("issues", "Issues", fmt(stats.issues)),
        ("repos", "Contributed to", f"{fmt(stats.repos_contributed)} {repos_word}"),
        ("contributions", "Contributions (1y)", fmt(stats.contributions)),
        ("streak", "Current streak", f"{stats.current_streak} {days}"),
    ]
    rows = [r for r in rows if r[0] not in hide]

    body = []
    # right: counters
    x_icon, x_label, x_value = 216, 238, WIDTH - PAD
    first_row = 86
    right_top, right_bottom = first_row - 12, first_row + 24 * (len(rows) - 1) + 4
    # left: lines of code, centred against the counters (but never higher than the header allows)
    left_top, left_bottom = 76, 196
    dy = max(0, ((right_top + right_bottom) - (left_top + left_bottom)) / 2)
    total = stats.total.value(metric)
    body.append(f'<g transform="translate(0 {dy:.1f})">')
    body.append(f'<text class="big" x="{PAD - 1}" y="106">{esc(fmt(total))}</text>')
    body.append(f'<rect class="mark" x="{PAD}" y="114" width="36" height="4" rx="2"/>')
    body.append(f'<text class="sub" x="{PAD}" y="138">{esc(metric_words(metric).capitalize())}, '
                f'{esc(range_label(g["time_range"]))}</text>')
    body.append(split_bar(painter, PAD, 150, 164, 8, stats.total.added, stats.total.removed, "changed",
                          1.0 if (stats.total.added + stats.total.removed) else 0))
    body.append(f'<text class="small" x="{PAD}" y="178"><tspan class="add">+{esc(fmt(stats.total.added))}</tspan>'
                f' added</text>')
    body.append(f'<text class="small" x="{PAD}" y="195"><tspan class="del">−{esc(fmt(stats.total.removed))}'
                f'</tspan> removed</text>')
    body.append("</g>")

    y = first_row
    for key, label, value in rows:
        body.append(icon(key, x_icon, y - 12))
        body.append(f'<text class="label" x="{x_label}" y="{y}">{esc(label)}</text>')
        body.append(f'<text class="value" x="{x_value}" y="{y}" text-anchor="end">{esc(value)}</text>')
        y += 24
    content_bottom = max(left_bottom + dy, right_bottom)
    height = max(int(content_bottom + 24), min_height)
    body.insert(0, f'<line class="rule" x1="203.5" y1="72" x2="203.5" y2="{content_bottom:.0f}"/>')

    desc = (f"{fmt(total)} {metric_words(metric)} ({range_label(g['time_range'])}): "
            f"+{fmt(stats.total.added)} added, −{fmt(stats.total.removed)} removed. "
            + ", ".join(f"{label}: {value}" for _, label, value in rows))
    return frame(painter, height, title, subtitle, "".join(body), desc)


def render_languages(stats: Stats, cfg: dict, languages: Languages, min_height: int = 0) -> str:
    g, card = cfg["general"], cfg["cards"]["languages"]
    painter = Painter(cfg["theme"])
    metric = g["loc_metric"]
    title = card["title"] or "Most used languages"
    subtitle = f"By {metric_words(metric)}, {range_label(g['time_range'])}"
    ranked = sorted(((lang, t.value(metric)) for lang, t in stats.languages.items()),
                    key=lambda item: (-item[1], item[0]))
    ranked = [item for item in ranked if item[1] > 0]
    grand = sum(v for _, v in ranked)
    top = ranked[: card["count"]]
    other = grand - sum(v for _, v in top)
    body: list[str] = []

    if not top:
        body.append(f'<text class="sub" x="{PAD}" y="92">No code found yet for this time range.</text>')
        return frame(painter, max(118, min_height), title, subtitle, "".join(body), "No language data yet.")

    inner = WIDTH - 2 * PAD
    if card["layout"] == "compact":
        # stacked bar
        x = float(PAD)
        segments = [(lang, v, painter.swatch(languages.color(lang))) for lang, v in top]
        body.append(f'<clipPath id="bar"><rect x="{PAD}" y="70" width="{inner}" height="10" rx="5"/></clipPath>'
                    f'<g clip-path="url(#bar)"><rect class="track" x="{PAD}" y="70" width="{inner}" height="10"/>')
        for _lang, value, cls in segments:
            w = inner * value / grand
            body.append(f'<rect class="{cls}" x="{x:.2f}" y="70" width="{w + 0.6:.2f}" height="10"/>')
            x += w
        body.append("</g>")
        # legend, two columns; rows spread out when the card is stretched to match its neighbour
        col_w = (inner - 20) / 2
        rows = math.ceil(len(segments) / 2)
        natural_h = 108 + (rows - 1) * 25 + 26
        step, first = 25.0, 108.0
        if min_height > natural_h and rows > 1:
            step = min(34.0, 25 + (min_height - natural_h) / (rows - 1))
            first = 108 + (min_height - natural_h - (step - 25) * (rows - 1)) / 2
        elif min_height > natural_h:
            first = 108 + (min_height - natural_h) / 2
        for i, (lang, value, cls) in enumerate(segments):
            col, row = (0, i) if i < rows else (1, i - rows)
            cx = PAD + col * (col_w + 20)
            cy = first + row * step
            right = cx + col_w
            value_text = fmt(value)
            pct_text = pct(value, grand) if card["show_percent"] else ""
            reserve = text_width(value_text, 14, 600) + (text_width(pct_text, 12) + 6 if pct_text else 0) + 10
            body.append(f'<circle class="{cls}" cx="{cx + 5}" cy="{cy - 4.5:.1f}" r="5"/>')
            body.append(f'<text class="label" x="{cx + 16}" y="{cy:.1f}">{esc(fit(lang, col_w - 16 - reserve, 14))}</text>')
            parts = f'<tspan class="value">{esc(value_text)}</tspan>'
            if pct_text:
                parts += f'<tspan class="small" dx="6">{esc(pct_text)}</tspan>'
            body.append(f'<text x="{right:.1f}" y="{cy:.1f}" text-anchor="end">{parts}</text>')
        height = natural_h
    else:
        # one bar per language
        label_w, bar_x = 128, PAD + 136
        bar_w = WIDTH - PAD - 96 - bar_x
        top_value = top[0][1]
        y = 84
        for lang, value in top:
            cls = painter.swatch(languages.color(lang))
            body.append(f'<text class="label" x="{PAD}" y="{y}">{esc(fit(lang, label_w, 14))}</text>')
            body.append(f'<rect class="track" x="{bar_x}" y="{y - 9}" width="{bar_w}" height="8" rx="4"/>')
            body.append(f'<rect class="{cls}" x="{bar_x}" y="{y - 9}" '
                        f'width="{max(8, bar_w * value / top_value):.1f}" height="8" rx="4"/>')
            parts = f'<tspan class="value">{esc(fmt(value))}</tspan>'
            if card["show_percent"]:
                parts += f'<tspan class="small" dx="6">{esc(pct(value, grand))}</tspan>'
            body.append(f'<text x="{WIDTH - PAD}" y="{y}" text-anchor="end">{parts}</text>')
            y += 26
        height = y - 26 + 26

    if other > 0:
        desc_other = f", other languages {fmt(other)} ({pct(other, grand)})"
    else:
        desc_other = ""
    desc = (f"Languages by {metric_words(metric)}, {range_label(g['time_range'])}: "
            + ", ".join(f"{lang} {fmt(v)} ({pct(v, grand)})" for lang, v in top) + desc_other)
    return frame(painter, max(int(height), min_height), title, subtitle, "".join(body), desc)


def render_repositories(stats: Stats, cfg: dict, min_height: int = 0) -> str:
    g, card = cfg["general"], cfg["cards"]["repositories"]
    painter = Painter(cfg["theme"])
    metric = g["loc_metric"]
    title = card["title"] or "Top repositories"
    subtitle = f"By {metric_words(metric)}, {range_label(g['time_range'])}"

    @dataclass
    class Row:
        label: str
        group: bool
        added: int
        removed: int

        @property
        def value(self) -> int:
            return self.added + self.removed if metric == "changed" else self.added

    rows: list[Row] = []
    group = Row("", True, 0, 0)
    group_count = 0
    for repo in stats.repos:
        if repo.value(metric) <= 0:
            continue
        if repo.private and g["private_repos"] != "show":
            if g["private_repos"] == "group":
                group.added += repo.added
                group.removed += repo.removed
                group_count += 1
            continue
        name = repo.name.split("/", 1)[1] if repo.owner.lower() == stats.login.lower() else repo.name
        rows.append(Row(name, False, repo.added, repo.removed))
    if group_count:
        group.label = f"Private repos ({group_count})"
        rows.append(group)

    rows.sort(key=lambda r: (-r.value, r.label.lower()))
    rows = rows[: card["count"]]
    body: list[str] = []
    if not rows:
        body.append(f'<text class="sub" x="{PAD}" y="92">No repositories with your code yet.</text>')
        return frame(painter, max(118, min_height), title, subtitle, "".join(body), "No repository data yet.")

    top_value = rows[0].value
    name_w, bar_x = 158, PAD + 168
    bar_w = WIDTH - PAD - 62 - bar_x
    y = 86
    for row in rows:
        x_text = PAD
        if row.group:
            body.append(icon("lock", PAD - 2, y - 12))
            x_text = PAD + 18
        body.append(f'<text class="label" x="{x_text}" y="{y}">'
                    f'{esc(fit(row.label, name_w - (x_text - PAD), 14))}</text>')
        body.append(split_bar(painter, bar_x, y - 9, bar_w, 8, row.added, row.removed, metric,
                              row.value / top_value))
        body.append(f'<text class="value" x="{WIDTH - PAD}" y="{y}" text-anchor="end">'
                    f'{esc(fmt(row.value))}</text>')
        y += 27
    height = y - 27 + 28

    legend = ""
    if metric == "changed":
        legend = (f'<text class="small" x="{WIDTH - PAD}" y="54" text-anchor="end">'
                  f'<tspan class="add">■</tspan> added<tspan class="del" dx="10">■</tspan> removed</text>')
    desc = (f"Top repositories by {metric_words(metric)}, {range_label(g['time_range'])}: "
            + ", ".join(f"{r.label} {fmt(r.value)}" for r in rows))
    return frame(painter, max(height, min_height), title, subtitle, "".join(body), desc, legend)


def render_activity(stats: Stats, cfg: dict, min_height: int = 0) -> str:
    g, card = cfg["general"], cfg["cards"]["activity"]
    painter = Painter(cfg["theme"])
    metric = g["loc_metric"]
    keys = stats.month_order or sorted(stats.months)
    months = [stats.months.get(k, Totals()) for k in keys]
    n = len(keys)
    title = card["title"] or "Coding activity"
    subtitle = f"Lines of code per month, past {n} months"
    total_added = sum(m.added for m in months)
    total_removed = sum(m.removed for m in months)

    chart_top, chart_h = 80, 104
    inner = WIDTH - 2 * PAD
    slot = inner / max(n, 1)
    bar_w = max(3.0, min(18.0, slot * 0.56))
    body: list[str] = []
    if metric == "changed":
        half = chart_h / 2
        base = chart_top + half
        peak = max([m.added for m in months] + [m.removed for m in months] + [1])
        body.append(f'<line class="rule" x1="{PAD}" y1="{base}" x2="{WIDTH - PAD}" y2="{base}"/>')
        for i, m in enumerate(months):
            cx = PAD + slot * (i + 0.5)
            if m.added:
                h = max(1.5, half * m.added / peak)
                body.append(f'<rect class="add" x="{cx - bar_w / 2:.1f}" y="{base - h - 1:.1f}" '
                            f'width="{bar_w:.1f}" height="{h:.1f}" rx="{min(2, bar_w / 3):.1f}"/>')
            if m.removed:
                h = max(1.5, half * m.removed / peak)
                body.append(f'<rect class="del" x="{cx - bar_w / 2:.1f}" y="{base + 1:.1f}" '
                            f'width="{bar_w:.1f}" height="{h:.1f}" rx="{min(2, bar_w / 3):.1f}"/>')
        body.append(f'<text class="small" x="{PAD}" y="{chart_top - 4}">{esc(fmt(peak))}</text>')
        legend = (f'<text class="small" x="{WIDTH - PAD}" y="54" text-anchor="end">'
                  f'<tspan class="add">+{esc(fmt(total_added))}</tspan>'
                  f'<tspan dx="8" class="del">−{esc(fmt(total_removed))}</tspan></text>')
    else:
        base = chart_top + chart_h
        peak = max([m.added for m in months] + [1])
        body.append(f'<line class="rule" x1="{PAD}" y1="{base}" x2="{WIDTH - PAD}" y2="{base}"/>')
        for i, m in enumerate(months):
            cx = PAD + slot * (i + 0.5)
            if m.added:
                h = max(1.5, chart_h * m.added / peak)
                body.append(f'<rect class="add" x="{cx - bar_w / 2:.1f}" y="{base - h - 1:.1f}" '
                            f'width="{bar_w:.1f}" height="{h:.1f}" rx="{min(2, bar_w / 3):.1f}"/>')
        body.append(f'<text class="small" x="{PAD}" y="{chart_top - 4}">{esc(fmt(peak))}</text>')
        legend = (f'<text class="small" x="{WIDTH - PAD}" y="54" text-anchor="end">'
                  f'<tspan class="add">+{esc(fmt(total_added))}</tspan> added</text>')

    step = 1 if n <= 14 else (2 if n <= 26 else 3)
    label_y = chart_top + chart_h + 20
    for i, key in enumerate(keys):
        month = dt.datetime.strptime(key, "%Y-%m")
        cx = PAD + slot * (i + 0.5)
        if (n - 1 - i) % step == 0:
            body.append(f'<text class="small" x="{cx:.1f}" y="{label_y}" text-anchor="middle">'
                        f'{esc(month.strftime("%b"))}</text>')
        if i == 0 or month.month == 1:      # year marker under the first month and each January
            body.append(f'<text class="small" x="{cx:.1f}" y="{label_y + 14}" text-anchor="middle" '
                        f'opacity=".7">{month.year}</text>')
    height = label_y + 28

    desc = (f"Lines of code per month over the past {n} months: +{fmt(total_added)} added, "
            f"−{fmt(total_removed)} removed. "
            + ", ".join(f"{k}: +{fmt(m.added)}/−{fmt(m.removed)}" for k, m in zip(keys, months, strict=True)))
    return frame(painter, max(int(height), min_height), title, subtitle, "".join(body), desc, legend)


# ---------------------------------------------------------------------------
# Banner: a split-flap departures board
# ---------------------------------------------------------------------------

BOARD = dict(bg="#0b1f3a", edge="#1d3a64", tile="#132a4c", split="#06142b", ink="#f4f6fa",
             muted="#8fa3c2", yellow="#ffc629", green="#2bd47e", red="#ff6b6b")
REMARK_TONES = {"BOARDING": "g", "NOW BOARDING": "g", "GATE OPEN": "g", "ON TIME": "i", "NEW ROUTE": "y",
                "FINAL CALL": "y", "DELAYED": "r", "CANCELLED": "r", "DEPARTED": "m", "LANDED": "m"}
TONE_NAMES = {"green": "g", "yellow": "y", "red": "r", "white": "i", "grey": "m", "gray": "m"}
FLAP_GLYPHS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
PLANE = ("M2.2 6.2H3.6L5.2 9.1H8.2L5.8 2.6H7.6L11.6 9.1H16.2C17.6 9.1 18.6 9.5 18.6 10S17.6 10.9 16.2 10.9"
         "H11.6L7.6 17.4H5.8L8.2 10.9H5.2L3.6 13.8H2.2L3.2 10Z")
BANNER_W = 880


def _wrap(text: str, max_px: float, size: float, lines: int = 2) -> list[str]:
    words, out, line = text.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if text_width(trial, size, 600) <= max_px or not line:
            line = trial
        else:
            out.append(line)
            line = word
    out.append(line)
    if len(out) > lines:
        out = out[: lines - 1] + [fit(" ".join(out[lines - 1:]), max_px, size, 600)]
    return out


def render_banner(stats: Stats, cfg: dict) -> str:
    prof = cfg["profile"]
    name = (prof["name"] or stats.display_name).upper()
    role = prof["role"].strip()
    rows = prof["board"]
    rng = random.Random(f"flaps:{name}")
    W, x0 = BANNER_W, 24
    texts: list[str] = []     # flap characters (drawn after the tiles)
    tiles: list[str] = []

    def flap(ch: str, cx: float, baseline: float, size_cls: str, start_ms: int, cycles: int, tone: str = "") -> None:
        if ch == " ":
            return
        for k in range(cycles):
            glyph = esc(rng.choice(FLAP_GLYPHS))
            texts.append(f'<text class="ch {size_cls} c" x="{cx:.1f}" y="{baseline:.1f}" '
                         f'style="animation-delay:{start_ms + k * 75}ms">{glyph}</text>')
        tone_cls = f" {tone}" if tone else ""
        texts.append(f'<text class="ch {size_cls} f{tone_cls}" x="{cx:.1f}" y="{baseline:.1f}" '
                     f'style="animation-delay:{start_ms + cycles * 75}ms">{esc(ch)}</text>')

    # header band
    handle = f"@{stats.login}" if stats.login else ""
    header = (f'<path fill="{BOARD["yellow"]}" d="M14 0H{W - 14}A14 14 0 0 1 {W} 14V44H0V14A14 14 0 0 1 14 0Z"/>'
              f'<path fill="{BOARD["bg"]}" transform="translate({x0} 12)" d="{PLANE}"/>'
              f'<text class="hd" x="{x0 + 28}" y="29">Departures</text>'
              f'<text class="hh" x="{W - x0}" y="28" text-anchor="end">{esc(handle)}</text>')

    # name row: big tiles, sized to fit
    n = max(len(name), 1)
    pitch = min(58.0, (600 + 6) / n)
    tw, th = pitch - 6, round((pitch - 6) * 1.36, 1)
    big_font = round(th * 0.7, 1)
    name_top = 64
    for i, ch in enumerate(name):
        x = x0 + i * pitch
        tiles.append(f'<use href="#tb" x="{x:.1f}" y="{name_top}" width="{tw:.1f}" height="{th}"/>')
        flap(ch, x + tw / 2, name_top + th * 0.73, "bg", 150 + i * 70, 4)
    names_end = x0 + n * pitch - 6

    # role beside the name
    role_svg = ""
    if role:
        rx = names_end + 26
        avail = W - x0 - rx
        size = 24.0
        lines = _wrap(role, avail, size)
        while size > 16 and any(text_width(line, size, 600) > avail for line in lines):
            size -= 1
            lines = _wrap(role, avail, size)
        mid = name_top + th / 2
        first = mid + size * 0.35 - (len(lines) - 1) * size * 0.62
        role_svg = "".join(f'<text class="role" x="{rx:.1f}" y="{first + j * size * 1.24:.1f}" '
                           f'style="font-size:{size:g}px">{esc(line)}</text>' for j, line in enumerate(lines))

    # departures rows: small tiles in three columns
    cols = [("Flight", "flight", 6), ("Destination", "destination", 26), ("Remarks", "remarks", 9)]
    sw, sh, sp, gap = 16, 24, 19, 18
    col_x, x = [], x0
    for _, _, width in cols:
        col_x.append(x)
        x += width * sp - 3 + gap
    heads = ""
    height = name_top + th + 28
    row_start = 150 + n * 70 + 4 * 75 + 250
    if rows:
        head_y = name_top + th + 32
        heads = "".join(f'<text class="colh" x="{cx}" y="{head_y}">{label}</text>'
                        for (label, _, _), cx in zip(cols, col_x, strict=True))
        top = head_y + 12
        for r, row in enumerate(rows):
            y = top + r * 32
            remarks = row.get("remarks", "").upper()
            tone = TONE_NAMES.get(row.get("color", "").lower()) or REMARK_TONES.get(remarks, "i")
            col_index = 0
            for (_, key, width), cx in zip(cols, col_x, strict=True):
                value = row.get(key, "").upper()[:width].ljust(width)
                for k, ch in enumerate(value):
                    tx = cx + k * sp
                    tiles.append(f'<use href="#ts" x="{tx}" y="{y}" width="{sw}" height="{sh}"/>')
                    flap(ch, tx + sw / 2, y + sh * 0.74, "sm", row_start + r * 110 + col_index * 16, 2,
                         tone if key == "remarks" else "")
                    col_index += 1
        height = top + len(rows) * 32 + 16

    css = (font_face_css()
           + f"svg{{font-family:{FONT_FAMILY};font-weight:600}}"
           + f".hd{{font-size:20px;fill:{BOARD['bg']}}}.hh{{font-size:15px;font-weight:500;fill:{BOARD['bg']}}}"
           + f".colh{{font-size:13px;font-weight:500;fill:{BOARD['muted']}}}"
           + f".role{{fill:{BOARD['yellow']}}}"
           + f".ch{{fill:{BOARD['ink']};text-anchor:middle}}.bg{{font-size:{big_font}px}}.sm{{font-size:17px}}"
           + f".g{{fill:{BOARD['green']}}}.y{{fill:{BOARD['yellow']}}}.r{{fill:{BOARD['red']}}}"
           + f".m{{fill:{BOARD['muted']}}}.i{{fill:{BOARD['ink']}}}"
           + ".f{transform-box:fill-box;transform-origin:center;animation:flip .24s cubic-bezier(.3,1.5,.5,1) both}"
           # Cycling glyphs are hidden except while their own animation runs. No fill-mode on purpose:
           # relying on the final keyframe breaks when the browser ends at progress 0.9999999.
           + ".c{visibility:hidden;animation:cyc 75ms linear}"
           + "@keyframes flip{from{transform:scaleY(.1);opacity:0}to{transform:none;opacity:1}}"
           + "@keyframes cyc{from,to{visibility:visible}}"
           + "@media (prefers-reduced-motion:reduce){.f,.c{animation:none}}")

    def tile_symbol(sid: str, w: float, h: float, r: float) -> str:
        return (f'<symbol id="{sid}" viewBox="0 0 {w:g} {h:g}"><rect width="{w:g}" height="{h:g}" rx="{r}" '
                f'fill="{BOARD["tile"]}"/><rect width="{w:g}" height="{h / 2:g}" rx="{r}" fill="#ffffff" '
                f'fill-opacity=".045"/><rect y="{h / 2 - 1:g}" width="{w:g}" height="2" fill="{BOARD["split"]}"/></symbol>')

    title = f"Departures board: {name.title()}" + (f", {role}" if role else "")
    desc = "; ".join(" ".join(" ".join(row.get(key, "").upper()[:width].split())
                              for _, key, width in cols if row.get(key, "").strip())
                     for row in rows)     # what the board shows, for screen readers
    height = int(math.ceil(height))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{height}" viewBox="0 0 {W} {height}" '
        f'role="img" aria-labelledby="title desc"><title id="title">{esc(title)}</title>'
        f'<desc id="desc">{esc(desc or title)}</desc><style>{css}</style>'
        f'<defs>{tile_symbol("tb", tw, th, 4)}{tile_symbol("ts", sw, sh, 2.5)}</defs>'
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{height - 1}" rx="14" fill="{BOARD["bg"]}" '
        f'stroke="{BOARD["edge"]}"/>{header}{"".join(tiles)}{role_svg}{heads}{"".join(texts)}</svg>\n'
    )


# ---------------------------------------------------------------------------
# Contribution skyline: the past year as a lit 3D city at night
# ---------------------------------------------------------------------------

SKY = dict(bg="#0b1f3a", edge="#1d3a64", ink="#f4f6fa", muted="#8fa3c2", ground="#0f2747",
           tile="#163259", beacon="#ff5a5f")
# Night city: navy buildings get lighter with activity, rooftops glow from dim amber to signage yellow.
SKY_LEVELS = ["#163259", "#7a6424", "#b38b20", "#e3aa1c", "#ffc629"]   # rooftop glow, none -> busiest
SKY_WALLS = ["#163259", "#1d3c68", "#224677", "#285188", "#2e5c99"]    # front walls, none -> busiest


def _mix(color: str, target: str, amount: float) -> str:
    a, b = _hex_to_rgb(color), _hex_to_rgb(target)
    return _rgb_to_hex(tuple(x + (y - x) * amount for x, y in zip(a, b, strict=True)))  # type: ignore[arg-type]


def contribution_levels(counts: list[int]) -> list[int]:
    """GitHub-style levels 0-4 from quartiles of the non-zero days."""
    busy = sorted(c for c in counts if c > 0)
    if not busy:
        return [0] * len(counts)
    q = [busy[min(len(busy) - 1, int(len(busy) * f))] for f in (0.25, 0.5, 0.75)]
    return [0 if c <= 0 else 1 if c <= q[0] else 2 if c <= q[1] else 3 if c <= q[2] else 4 for c in counts]


def render_skyline(stats: Stats, cfg: dict) -> str:
    W, H = BANNER_W, 268
    days = sorted(stats.calendar)[-371:]
    title = cfg["cards"]["skyline"]["title"] or "Contribution skyline"
    counts = [c for _, c in days]
    total = stats.contributions or sum(counts)
    css_rules = [
        font_face_css(),
        f"svg{{font-family:{FONT_FAMILY};font-weight:500}}",
        f".t{{font-size:18px;font-weight:600;fill:{SKY['ink']}}}.s{{font-size:13px;fill:{SKY['muted']}}}",
        f".m{{font-size:11px;fill:{SKY['muted']}}}",
        ".tw{transform-box:fill-box;transform-origin:50% 100%;animation:rise .9s cubic-bezier(.2,.9,.25,1) both}",
        "@keyframes rise{from{transform:scaleY(0)}to{transform:none}}",
        # beacon: switches on once its building has risen, then blinks (blink has no backwards fill)
        ".bc{animation-name:on,blink;animation-duration:.3s,1.6s;animation-timing-function:ease-out,ease-in-out;"
        "animation-iteration-count:1,infinite;animation-fill-mode:both,none}",
        "@keyframes on{from{opacity:0}to{opacity:1}}@keyframes blink{0%,100%{opacity:1}55%{opacity:.15}}",
        ".pl{animation:fly 16s linear 2.4s infinite both}",
        # flight path stays in the clear band between the header text and the tallest possible building
        "@keyframes fly{0%{transform:translate(-70px,84px) rotate(-1.5deg)}"
        "48%,100%{transform:translate(940px,60px) rotate(-1.5deg)}}",
        "@media (prefers-reduced-motion:reduce){.tw,.bc{animation:none}"
        ".pl{animation:none;transform:translate(690px,62px) rotate(-1.5deg)}}",
    ]
    body: list[str] = []

    if days:
        first = dt.date.fromisoformat(days[0][0])
        sunday = first - dt.timedelta(days=(first.weekday() + 1) % 7)
        n_weeks = (dt.date.fromisoformat(days[-1][0]) - sunday).days // 7 + 1
        cw, fw, ddx, ddy = 12.6, 9.6, 6.0, 4.2          # week pitch, tower width, depth step per weekday
        fdx, fdy = ddx * 0.78, ddy * 0.78                 # tower footprint depth
        max_h = 92.0
        grid_w = n_weeks * cw + 7 * ddx
        ox, base = (W - grid_w) / 2, H - 40
        peak = max(counts) or 1
        levels = contribution_levels(counts)
        busiest = counts.index(peak) if peak > 0 else -1

        # ground plane
        g0 = (ox - 8, base + 5)
        body.append(f'<polygon fill="{SKY["ground"]}" points="{g0[0]:.1f},{g0[1]:.1f} '
                    f'{ox + n_weeks * cw + 4:.1f},{g0[1]:.1f} {ox + n_weeks * cw + 4 + 7 * ddx:.1f},'
                    f'{g0[1] - 7 * ddy:.1f} {g0[0] + 7 * ddx:.1f},{g0[1] - 7 * ddy:.1f}"/>')

        cells = []
        for idx, ((date, count), level) in enumerate(zip(days, levels, strict=True)):
            day = dt.date.fromisoformat(date)
            week = (day - sunday).days // 7
            depth = 6 - (day.weekday() + 1) % 7            # Sunday at the back, Saturday at the front
            cells.append((depth, week, idx, count, level))
        cells.sort(key=lambda c: (-c[0], c[1]))           # paint back rows first, left to right

        beacon = ""
        for depth, week, idx, count, level in cells:
            x = ox + week * cw + depth * ddx
            y = base - depth * ddy
            color = SKY_WALLS[level]
            top = SKY_LEVELS[level]
            side = _mix(color, "#000000", 0.42)
            if count <= 0:
                body.append(f'<polygon fill="{SKY["tile"]}" points="{x:.1f},{y:.1f} {x + fw:.1f},{y:.1f} '
                            f'{x + fw + fdx:.1f},{y - fdy:.1f} {x + fdx:.1f},{y - fdy:.1f}"/>')
                continue
            h = 3 + (max_h - 3) * math.sqrt(count / peak)
            yt = y - h
            delay = week * 26 + (6 - depth) * 9
            body.append(
                f'<g class="tw" style="animation-delay:{delay}ms">'
                f'<rect fill="{color}" x="{x:.1f}" y="{yt:.1f}" width="{fw}" height="{h:.1f}"/>'
                f'<polygon fill="{side}" points="{x + fw:.1f},{y:.1f} {x + fw:.1f},{yt:.1f} '
                f'{x + fw + fdx:.1f},{yt - fdy:.1f} {x + fw + fdx:.1f},{y - fdy:.1f}"/>'
                f'<polygon fill="{top}" points="{x:.1f},{yt:.1f} {x + fw:.1f},{yt:.1f} '
                f'{x + fw + fdx:.1f},{yt - fdy:.1f} {x + fdx:.1f},{yt - fdy:.1f}"/></g>')
            if idx == busiest:
                bx, by = x + (fw + fdx) / 2, yt - fdy / 2 - 4
                beacon = (f'<g class="bc" style="animation-delay:{delay + 850}ms,{delay + 1150}ms">'
                          f'<circle cx="{bx:.1f}" cy="{by:.1f}" r="6" fill="{SKY["beacon"]}" fill-opacity=".28"/>'
                          f'<circle cx="{bx:.1f}" cy="{by:.1f}" r="2.4" fill="{SKY["beacon"]}"/></g>')
        body.append(beacon)

        # month labels along the front edge
        last_x, prev_month = -99.0, None
        for week in range(n_weeks):
            month = (sunday + dt.timedelta(days=7 * week)).month
            if month != prev_month:
                x = ox + week * cw
                if x - last_x >= 30 and week > 0:
                    label = calendar.month_abbr[month]
                    body.append(f'<text class="m" x="{x:.1f}" y="{base + 22}">{label}</text>')
                    last_x = x
                prev_month = month

        when = dt.date.fromisoformat(days[busiest][0]) if busiest >= 0 else None
        subtitle = f"{total:,} contributions in the past year"
        if when:
            subtitle += f", busiest on {when.day} {calendar.month_name[when.month]} ({peak})"
    else:
        subtitle = "No contributions in the past year yet."

    # legend: less -> more
    lx = W - 24 - (5 * 13 - 3) - text_width("More", 11) - 6
    legend = [f'<text class="m" x="{lx - 6:.1f}" y="52" text-anchor="end">Less</text>']
    for i, color in enumerate(SKY_LEVELS):
        legend.append(f'<rect x="{lx + i * 13:.1f}" y="43" width="10" height="10" rx="2" fill="{color}"/>')
    legend.append(f'<text class="m" x="{lx + 5 * 13 + 3:.1f}" y="52">More</text>')

    plane = (f'<g class="pl"><path fill="{SKY["ink"]}" transform="scale(1.15)" d="{PLANE}"/>'
             f'<circle cx="2.6" cy="11.5" r="1.3" fill="{SKY["beacon"]}"/></g>')
    desc = subtitle + ". Each day of the past year is a building; taller and brighter means more contributions."
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" '
        f'aria-labelledby="title desc"><title id="title">{esc(title)}</title><desc id="desc">{esc(desc)}</desc>'
        f'<style>{"".join(css_rules)}</style>'
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="14" fill="{SKY["bg"]}" stroke="{SKY["edge"]}"/>'
        f'<text class="t" x="24" y="36">{esc(title)}</text><text class="s" x="24" y="56">{esc(subtitle)}</text>'
        f'{"".join(legend)}{plane}{"".join(body)}</svg>\n'
    )


# ---------------------------------------------------------------------------
# Explainers: how the work fits together, as small animated scenes
# ---------------------------------------------------------------------------

MONO = "ui-monospace,'Cascadia Code','JetBrains Mono',Consolas,Menlo,monospace"


def _pct(t: float, cycle: float) -> str:
    return f"{min(100.0, max(0.0, t / cycle * 100)):.2f}%"


def _window_keyframes(name: str, windows: list[tuple[float, float]], cycle: float, on: str, off: str) -> str:
    """Keyframes that hold `on` during each (start, end) window of a repeating cycle and `off` otherwise,
    easing in over 0.15 s and out over 0.2 s. Windows closer than that are merged, and all are kept
    inside the cycle, so the keyframe offsets always increase."""
    merged: list[list[float]] = []
    for start, end in sorted(windows):
        start, end = max(0.0, start), min(end, cycle - 0.2)
        if end <= start:
            continue
        if merged and start <= merged[-1][1] + 0.35:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    frames, last = [], 0.0
    for start, end in merged:
        lead = max(start - 0.15, last)
        if lead < start:
            frames.append(f"{_pct(lead, cycle)}{{{off}}}")
        frames.append(f"{_pct(start, cycle)},{_pct(end, cycle)}{{{on}}}")
        last = end + 0.2
        frames.append(f"{_pct(last, cycle)}{{{off}}}")
    if not frames or not frames[0].startswith("0.00%"):
        frames.insert(0, f"0%{{{off}}}")
    if last < cycle:
        frames.append(f"100%{{{off}}}")
    return f"@keyframes {name}{{{''.join(frames)}}}"


def _scene(title: str, subtitle: str, height: int, css: str, body: str, desc: str) -> str:
    W = BANNER_W
    base = (font_face_css() + f"svg{{font-family:{FONT_FAMILY};font-weight:500}}"
            f".t{{font-size:18px;font-weight:600;fill:{BOARD['ink']}}}.s{{font-size:13px;fill:{BOARD['muted']}}}")
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{height}" viewBox="0 0 {W} {height}" '
        f'role="img" aria-labelledby="title desc"><title id="title">{esc(title)}</title>'
        f'<desc id="desc">{esc(desc)}</desc><style>{base}{css}</style>'
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{height - 1}" rx="14" fill="{BOARD["bg"]}" '
        f'stroke="{BOARD["edge"]}"/><text class="t" x="24" y="36">{esc(title)}</text>'
        f'<text class="s" x="24" y="56">{esc(subtitle)}</text>{body}</svg>\n'
    )


# Nodes: key -> (label, detail, x, y); every node is 124 x 54.
FLOW_NODES = {
    "client": ("Client", "browser or app", 24, 86),
    "door": ("Front Door", "WAF and routing", 196, 86),
    "api": (".NET API", "App Service", 368, 86),
    "db": ("PostgreSQL", "flexible server", 732, 86),
    "bus": ("Service Bus", "queue", 368, 192),
    "func": ("Functions", "background worker", 552, 192),
}
FLOW_STEPS = [   # (caption, when it is lit, which services light up with it)
    ("Front Door checks the request at the edge and routes it.", [(0.5, 1.4)], ["door"]),
    ("The API answers straight away, reading and writing PostgreSQL.", [(1.4, 3.6)], ["api", "db"]),
    ("Slow work is handed to Service Bus, so the user never waits for it.", [(3.7, 5.0)], ["bus"]),
    ("A Function picks it up and saves the result in the background.", [(5.1, 7.7)], ["func", "db"]),
]
FLOW_CYCLE = 9.0


def render_flow(stats: Stats, cfg: dict) -> str:
    title = cfg["cards"]["flow"]["title"] or "Following a request through Azure"
    subtitle = "Fast answers stay on the API; slow work goes through a queue."
    W, H, NW, NH = BANNER_W, 330, 124, 54
    css = [
        f".n rect{{fill:#0f2747;stroke:{BOARD['edge']};stroke-width:2}}"
        f".n .l{{font-size:15px;font-weight:600;fill:{BOARD['ink']}}}.n .d{{font-size:12px;fill:{BOARD['muted']}}}",
        ".w{fill:none;stroke:#2a4a7a;stroke-width:2}.ar{fill:#2a4a7a}",
        f".pk{{fill:{BOARD['yellow']}}}.rp{{fill:{BOARD['green']}}}",
        f".cap{{font-size:12.5px;fill:{BOARD['ink']}}}.num{{font-size:12.5px;font-weight:600;fill:{BOARD['yellow']}}}",
    ]
    body = ['<defs><marker id="arr" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" '
            'orient="auto-start-reverse"><path class="ar" d="M0 0L8 4L0 8Z"/></marker></defs>']
    mid = {k: (x + NW / 2, y + NH / 2) for k, (_, _, x, y) in FLOW_NODES.items()}
    wires = {   # path, drawn with an arrowhead at the end
        "in": f"M{24 + NW} 113H196", "edge": f"M{196 + NW} 113H368", "sql": f"M{368 + NW} 113H732",
        "queue": f"M{mid['api'][0]} {86 + NH}V192", "work": f"M{368 + NW} 219H552",
        "save": f"M{552 + NW} 219H{mid['db'][0]}V{86 + NH}",
    }
    body += [f'<path class="w" d="{d}" marker-end="url(#arr)"/>' for d in wires.values()]

    def packet(path: str, start: float, end: float, cls: str = "pk") -> str:
        a, b = start / FLOW_CYCLE, end / FLOW_CYCLE
        times = f"0;{a:.4f};{b:.4f};1"
        return (f'<circle class="{cls} mv" r="5.5" opacity="0"><animateMotion path="{path}" dur="{FLOW_CYCLE}s" '
                f'repeatCount="indefinite" calcMode="linear" keyPoints="0;0;1;1" keyTimes="{times}"/>'
                f'<animate attributeName="opacity" dur="{FLOW_CYCLE}s" repeatCount="indefinite" calcMode="discrete" '
                f'values="0;1;0;0" keyTimes="0;{a:.4f};{b:.4f};1"/></circle>')

    # Packets run from the middle of one service to the middle of the next and are drawn before the
    # services, so they slide out from under one box and disappear under the next.
    (cx, cy), (ax, ay), (dx, dy) = mid["client"], mid["api"], mid["db"]
    (bx, by), (fx, fy) = mid["bus"], mid["func"]
    body += [
        packet(f"M{cx} {cy}H{ax}", 0.3, 1.6),                       # request: client -> Front Door -> API
        packet(f"M{ax} {ay}H{dx}", 1.6, 2.6),                       # query
        packet(f"M{dx} {dy}H{ax}", 2.6, 3.4, "rp"),                 # rows come back
        packet(f"M{ax} {ay}H{cx}", 3.4, 4.4, "rp"),                 # the answer goes back to the client
        packet(f"M{ax} {ay}V{by}", 3.6, 4.4),                       # message onto the queue
        packet(f"M{bx} {by}H{fx}", 5.0, 5.9),                       # a Function takes it
        packet(f"M{fx} {fy}H{dx}V{dy}", 6.1, 7.4),                  # and saves the result
    ]

    active: dict[str, list[tuple[float, float]]] = {k: [] for k in FLOW_NODES}
    active["client"] = [(0.1, 0.5), (4.15, 4.7)]                   # the request leaves, the answer lands
    for _, windows, nodes in FLOW_STEPS:
        for node in nodes:
            active[node] += windows
    for key, (label, detail, x, y) in FLOW_NODES.items():
        windows = sorted(active[key])
        anim = ""
        if windows:
            css.append(_window_keyframes(f"k{key}", windows, FLOW_CYCLE,
                                         f"stroke:{BOARD['yellow']};fill:#16335e", f"stroke:{BOARD['edge']};fill:#0f2747"))
            anim = f' style="animation:k{key} {FLOW_CYCLE}s linear infinite"'
        body.append(f'<g class="n"><rect x="{x}" y="{y}" width="{NW}" height="{NH}" rx="8"{anim}/>'
                    f'<text class="l" x="{x + 14}" y="{y + 24}">{esc(label)}</text>'
                    f'<text class="d" x="{x + 14}" y="{y + 42}">{esc(detail)}</text></g>')


    # Steps along the bottom, lit in turn
    col = (W - 48) / len(FLOW_STEPS)
    for i, (text, windows, _) in enumerate(FLOW_STEPS):
        x = 24 + i * col
        css.append(_window_keyframes(f"c{i}", windows, FLOW_CYCLE, "opacity:1", "opacity:.42"))
        lines = _wrap(text, col - 30, 12.5, lines=3)
        spans = "".join(f'<tspan x="{x + 18:.1f}" dy="{0 if j == 0 else 16}">{esc(line)}</tspan>'
                        for j, line in enumerate(lines))
        body.append(f'<g class="step" style="animation:c{i} {FLOW_CYCLE}s linear infinite">'
                    f'<text class="num" x="{x:.1f}" y="284">{i + 1}</text><text class="cap" y="284">{spans}</text></g>')
    css.append("@media (prefers-reduced-motion:reduce){.mv{display:none}.n rect,.step{animation:none!important}}")
    desc = " ".join(f"{i + 1}. {text}" for i, (text, _, _) in enumerate(FLOW_STEPS))
    return _scene(title, subtitle, H, "".join(css), "".join(body), desc)


DEPLOY_CODE = [   # (keyword, rest); bodies are elided
    ("param", " env string = 'prod'"),
    ("resource", " plan 'Microsoft.Web/serverfarms@2022-09-01' = {…}"),
    ("resource", " api 'Microsoft.Web/sites@2022-09-01' = {…}"),
    ("resource", " bus 'Microsoft.ServiceBus/namespaces@2021-11-01' = {…}"),
    ("resource", " jobs 'Microsoft.Web/sites@2022-09-01' = {…} // Function App"),
    ("resource", " db 'Microsoft.DBforPostgreSQL/flexibleServers@2022-12-01' = {…}"),
]
DEPLOY_COMMAND = "az deployment group create -g rg-app-prod -f main.bicep"
DEPLOY_RESOURCES = ["App Service plan", "App Service: .NET API", "Service Bus namespace", "Function App",
                    "PostgreSQL flexible server"]
DEPLOY_CYCLE = 11.0


def render_deploy(stats: Stats, cfg: dict) -> str:
    title = cfg["cards"]["deploy"]["title"] or "From Bicep to running services"
    subtitle = "One template describes the environment; one command builds it, the same way every time."
    W, H = BANNER_W, 314
    code_x, top, code_w, panel_h = 24, 74, 500, 216
    res_x = code_x + code_w + 24
    res_w = W - res_x - 24
    gone = DEPLOY_CYCLE - 0.6           # everything clears just before the loop starts again
    css = [
        f".pn{{fill:#0f2747;stroke:{BOARD['edge']};stroke-width:1.5}}.hd{{font-size:12px;fill:{BOARD['muted']}}}",
        f".cd{{font-family:{MONO};font-size:10.5px;fill:{BOARD['ink']}}}.kw{{fill:{BOARD['yellow']}}}"
        f".cm{{fill:{BOARD['muted']}}}.out{{fill:{BOARD['green']}}}",
        f".rn{{font-size:14px;fill:{BOARD['ink']}}}.cr{{font-size:12px;font-weight:600;fill:{BOARD['yellow']}}}"
        f".ok{{font-size:12px;font-weight:600;fill:{BOARD['green']}}}",
    ]
    motion = []                          # (class, start, end) -> one keyframe rule each

    def shown(cls: str, start: float, end: float = gone) -> str:
        motion.append((cls, start, end))
        return f' style="animation:{cls} {DEPLOY_CYCLE}s linear infinite"'

    body = []
    for x, w, head in ((code_x, code_w, "main.bicep"), (res_x, res_w, "Resource group: rg-app-prod")):
        body.append(f'<rect class="pn" x="{x}" y="{top}" width="{w}" height="{panel_h}" rx="10"/>'
                    f'<text class="hd" x="{x + 14}" y="{top + 20}">{esc(head)}</text>'
                    f'<line x1="{x}" y1="{top + 30}" x2="{x + w}" y2="{top + 30}" stroke="{BOARD["edge"]}"/>')
    for i, (kw, rest) in enumerate(DEPLOY_CODE):
        code, _, comment = rest.partition("//")
        rest_svg = esc(code) + (f'<tspan class="cm">//{esc(comment)}</tspan>' if comment else "")
        body.append(f'<text class="cd ln" x="{code_x + 14}" y="{top + 52 + i * 19}"{shown(f"l{i}", 0.3 + i * 0.3)}>'
                    f'<tspan class="kw">{kw}</tspan>{rest_svg}</text>')

    # The command types out (a clip that widens), then the CLI reports success once every resource is up.
    cmd_x, cmd_y = code_x + 14, top + 52 + len(DEPLOY_CODE) * 19 + 14
    typed_at, typed_for = 2.3, len(DEPLOY_COMMAND) * 0.028
    width = (len(DEPLOY_COMMAND) + 2) * 10.5 * 0.62 + 20
    a, b = typed_at / DEPLOY_CYCLE, (typed_at + typed_for) / DEPLOY_CYCLE
    command = f'<text class="cd" x="{cmd_x}" y="{cmd_y}"><tspan class="kw">$ </tspan>{esc(DEPLOY_COMMAND)}</text>'
    body.append(f'<clipPath id="typing"><rect x="{cmd_x - 2}" y="{cmd_y - 13}" height="18" width="0">'
                f'<animate attributeName="width" dur="{DEPLOY_CYCLE}s" repeatCount="indefinite" '
                f'values="0;0;{width:.0f};{width:.0f}" keyTimes="0;{a:.4f};{b:.4f};1"/></rect></clipPath>'
                f'<g class="typed"{shown("cmd", typed_at)}><g clip-path="url(#typing)">{command}</g></g>'
                f'<g class="static">{command}</g>')

    first_up = typed_at + typed_for + 0.4
    for i, name in enumerate(DEPLOY_RESOURCES):
        y = top + 58 + i * 30
        appear = first_up + i * 0.75
        done = appear + 1.0
        body.append(f'<text class="rn row" x="{res_x + 14}" y="{y}"{shown(f"r{i}", appear)}>{esc(name)}</text>'
                    f'<text class="cr wait" x="{res_x + res_w - 14}" y="{y}" text-anchor="end"'
                    f'{shown(f"w{i}", appear, done)}>Creating…</text>'
                    f'<text class="ok done" x="{res_x + res_w - 14}" y="{y}" text-anchor="end"'
                    f'{shown(f"d{i}", done)}>✓ Succeeded</text>')
    finished = first_up + (len(DEPLOY_RESOURCES) - 1) * 0.75 + 1.25
    body.append(f'<text class="cd out done" x="{cmd_x}" y="{cmd_y + 20}"{shown("fin", finished)}>'
                f'"provisioningState": "Succeeded"</text>')

    css += [_window_keyframes(cls, [(start, end)], DEPLOY_CYCLE, "opacity:1", "opacity:0") for cls, start, end in motion]
    css.append(".static{display:none}")
    css.append("@media (prefers-reduced-motion:reduce){.ln,.row,.done{animation:none!important}"
               ".wait,.typed{display:none}.static{display:inline}}")
    desc = ("A Bicep template declares an App Service plan, the .NET API, a Service Bus namespace, a Function App "
            "and a PostgreSQL flexible server. az deployment group create builds them into the resource group, "
            "each resource reports Succeeded, and the deployment finishes with provisioningState Succeeded.")
    return _scene(title, subtitle, H, "".join(css), "".join(body), desc)

# ---------------------------------------------------------------------------
# Demo data (for previews)
# ---------------------------------------------------------------------------

def demo_stats(cfg: dict) -> Stats:
    now = dt.datetime.now(dt.timezone.utc)
    months = month_keys(now, cfg["cards"]["activity"]["months"])
    stats = Stats(login="your-username", name="Your Name", stars=286, followers=94, prs=412, issues=87,
                  contributions=1438, current_streak=17, longest_streak=46, commits=3962,
                  month_order=months)
    langs = {
        "TypeScript": (412_800, 158_200), "C#": (301_400, 122_900), "JavaScript": (96_300, 61_000),
        "Java": (88_100, 29_400), "HTML": (54_200, 31_700), "SCSS": (41_900, 22_300),
        "Python": (23_600, 8_100), "Bicep": (17_400, 6_200), "Shell": (6_900, 2_100),
        "SQL": (5_300, 1_900), "Dockerfile": (1_200, 400),
    }
    for lang, (a, d) in langs.items():
        stats.languages[lang] = Totals(a, d)
    repos = [
        ("your-username/booking-platform", False, 248_000, 97_000, 1210),
        ("your-username/booking-api", False, 166_000, 71_000, 842),
        ("acme-labs/design-system", False, 61_000, 24_000, 233),
        ("your-username/infra-bicep", False, 22_000, 8_000, 144),
        ("your-username/mobile-app", False, 74_000, 39_000, 401),
        ("your-username/dotfiles", False, 3_000, 900, 61),
        ("client/a", True, 210_000, 92_000, 640),
        ("client/b", True, 155_000, 59_000, 431),
    ]
    for name, private, a, d, commits in repos:
        stats.repos.append(RepoTotals(a, d, name=name, owner=name.split("/")[0], private=private, commits=commits))
    stats.total = Totals(sum(a for a, _ in langs.values()), sum(d for _, d in langs.values()))
    shape = [0.55, 0.7, 0.45, 0.9, 1.0, 0.62, 0.38, 0.74, 0.86, 0.58, 0.95, 0.68,
             0.5, 0.8, 0.66, 0.4, 0.92, 0.7, 0.6, 0.85, 0.48, 0.77, 0.69, 0.9]
    for i, key in enumerate(months):
        s = shape[i % len(shape)]
        stats.months[key] = Totals(int(24_000 * s), int(10_500 * s * (0.6 + (i % 3) * 0.2)))
    rng = random.Random("demo-calendar")
    today = now.date()
    for back in range(364, -1, -1):
        day = today - dt.timedelta(days=back)
        weekend = day.weekday() >= 5
        busy = rng.random() < (0.35 if weekend else 0.86) or back < 17
        count = 0 if not busy else max(1, int(rng.expovariate(1 / (2.2 if weekend else 4.6))))
        stats.calendar.append((day.isoformat(), count))
    stats.contributions = sum(c for _, c in stats.calendar)
    return stats


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

IN_ACTIONS = os.environ.get("GITHUB_ACTIONS") == "true"


def log(message: str) -> None:
    print(message, flush=True)


def warn(message: str) -> None:
    print(f"::warning::{message}" if IN_ACTIONS else f"warning: {message}", flush=True)


def write_cards(stats: Stats, cfg: dict, out_dir: Path, languages: Languages) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    if cfg["profile"]["name"]:
        stats.name = cfg["profile"]["name"]
    renderers = {
        "banner": lambda h: render_banner(stats, cfg),
        "skyline": lambda h: render_skyline(stats, cfg),
        "flow": lambda h: render_flow(stats, cfg),
        "deploy": lambda h: render_deploy(stats, cfg),
        "overview": lambda h: render_overview(stats, cfg, h),
        "languages": lambda h: render_languages(stats, cfg, languages, h),
        "repositories": lambda h: render_repositories(stats, cfg, h),
        "activity": lambda h: render_activity(stats, cfg, h),
    }
    enabled = [name for name in CARD_NAMES if cfg["cards"][name]["enabled"]]
    natural = {name: _svg_height(renderers[name](0)) for name in enabled}
    target = dict(natural)
    for group in cfg["layout"]["match_heights"]:
        members = [name for name in group if name in natural]
        if len(members) > 1:
            tallest = max(natural[name] for name in members)
            for name in members:
                target[name] = tallest
    written = []
    for name in enabled:
        path = out_dir / f"{name}.svg"
        path.write_text(renderers[name](target[name]), encoding="utf-8")
        written.append(path)
    if "skyline" in enabled:
        # The same daily counts as the skyline, for other sites (e.g. a portfolio) to draw their own view.
        # Only what the public contribution graph already shows: dates and counts, no repository names.
        data = {"login": stats.login, "total": stats.contributions or sum(c for _, c in stats.calendar),
                "days": [[date, count] for date, count in sorted(stats.calendar)]}
        path = out_dir / "contributions.json"
        path.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
        written.append(path)
    return written


def _svg_height(svg: str) -> int:
    match = re.search(r'<svg[^>]*\sheight="(\d+)"', svg)
    return int(match.group(1)) if match else 0


def write_summary(stats: Stats, cfg: dict) -> None:
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if not target:
        return
    metric = cfg["general"]["loc_metric"]
    top = sorted(stats.languages.items(), key=lambda kv: -kv[1].value(metric))[:5]
    lines = [
        "### Profile cards updated", "",
        "| | |", "|---|---|",
        f"| Repositories with your commits | {stats.repos_contributed} |",
        f"| Commits | {stats.commits:,} |",
        f"| Lines added / removed | +{stats.total.added:,} / -{stats.total.removed:,} |",
        f"| Top languages | {', '.join(lang for lang, _ in top) or '-'} |", "",
    ]
    with open(target, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate GitHub profile cards with lines-of-code stats.")
    parser.add_argument("--config", default="cards.toml", help="TOML settings file (default: cards.toml)")
    parser.add_argument("--out", default="cards", help="folder for the SVG files (default: cards)")
    parser.add_argument("--demo", action="store_true", help="render sample data without calling GitHub")
    parser.add_argument("--theme", help="override theme.name (handy with --demo)")
    parser.add_argument("--dump-stats", metavar="FILE",
                        help="also write the computed numbers as JSON (may name private repos; don't commit it)")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(Path(args.config) if args.config else None)
        if args.theme:
            cfg["theme"]["name"] = args.theme
            _validate(cfg)
    except ConfigError as err:
        print(f"Config error: {err}", file=sys.stderr)
        return 2

    languages = Languages(cfg["general"]["extra_extensions"], cfg["general"]["language_colors"])
    if args.demo:
        stats = demo_stats(cfg)
    else:
        token = os.environ.get("CARDS_TOKEN") or os.environ.get("GH_TOKEN")
        login = None
        if not token:
            # No personal token: use the workflow's built-in token and the repository owner's public data.
            token = os.environ.get("GITHUB_TOKEN")
            login = os.environ.get("CARDS_USER") or os.environ.get("GITHUB_REPOSITORY_OWNER")
            if not token or not login:
                print("No token found. In GitHub Actions the workflow passes its built-in token automatically; "
                      "when running locally, set CARDS_TOKEN (see SETUP.md).", file=sys.stderr)
                return 1
            log(f"No CARDS_TOKEN secret, so the cards use @{login}'s public repositories only. "
                "Add CARDS_TOKEN (see SETUP.md) to include private ones.")
        server_url = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        graphql_url = os.environ.get("GITHUB_GRAPHQL_URL", "https://api.github.com/graphql")
        try:
            stats = collect(cfg, GitHub(token, graphql_url, login), token, server_url)
        except GitHubError as err:
            print(f"GitHub error: {err}", file=sys.stderr)
            return 1
        write_summary(stats, cfg)

    written = write_cards(stats, cfg, Path(args.out), languages)
    if args.dump_stats:
        data = {k: v for k, v in stats.__dict__.items() if not k.startswith("_")}
        Path(args.dump_stats).write_text(json.dumps(data, default=lambda o: o.__dict__, indent=2), encoding="utf-8")
    log(f"Wrote {', '.join(str(p) for p in written)}")
    log(f"Totals: {stats.commits:,} commits, +{stats.total.added:,} / -{stats.total.removed:,} lines "
        f"in {stats.repos_contributed} repositories.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
