"""Project identities and aliases (old names / old tags), plus shared tags.

A project gets renamed; its old memories keep the old tag and mention the old
name. Instead of rewriting those memories, a small config maps a project to its
aliases so recall can treat them as one scope:

    <state dir>/projects.json        (MEM0_PROJECTS_FILE)
    {
      "projects": {"only-my-mem0ry": {"aliases": ["mem0-mcp", "local-mem0-mcp"]}},
      "shared_tags": ["infra", "preferences"]
    }

`shared_tags` are domain tags for facts that span projects (the store's own
convention); a project-scoped recall may use those memories, while memories
tagged for a DIFFERENT project stay out. When the key is absent a small built-in
list (DEFAULT_SHARED_TAGS) applies; set it to [] to disable.

Matching is separator/case-insensitive (norm_key): "only_my_mem0ry" ==
"Only-My-Mem0ry". The file is optional; a missing or broken file simply means
"no aliases" (logged, never fatal). Writes are atomic.
"""
import os
import json
import logging

from mem0_store import atomic_write
from mem0_text import norm_key

logger = logging.getLogger("mem0-mcp.projects")

DEFAULT_SHARED_TAGS = (
    "infra", "infrastructure", "shared", "global", "common", "env", "environment",
    "preferences", "preference", "profile", "user", "tools", "tooling", "workflow",
    "ops", "devops", "security", "network", "personal", "general",
)


class Projects:
    """Loaded projects.json with an mtime cache (re-read when the file changes)."""

    def __init__(self, path: str):
        self.path = path
        self._mtime = None
        self._data = {"projects": {}}

    # -- io ---------------------------------------------------------------------------
    def _load(self) -> dict:
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            self._mtime, self._data = None, {"projects": {}}
            return self._data
        if mtime == self._mtime:
            return self._data
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("top level must be an object")
            projects = data.get("projects") or {}
            if not isinstance(projects, dict):
                raise ValueError("'projects' must be an object")
            clean = {}
            for name, spec in projects.items():
                aliases = (spec or {}).get("aliases") if isinstance(spec, dict) else spec
                clean[str(name).strip().lower()] = {
                    "aliases": sorted({str(a).strip().lower() for a in (aliases or [])
                                       if str(a).strip()} - {str(name).strip().lower()})}
            data["projects"] = clean
            if "shared_tags" in data and not isinstance(data["shared_tags"], list):
                raise ValueError("'shared_tags' must be a list")
            self._data = data
        except (OSError, ValueError, TypeError) as e:
            logger.warning("ignoring unreadable projects file %s: %s", self.path, e)
            self._data = {"projects": {}}
        self._mtime = mtime
        return self._data

    def data(self) -> dict:
        return json.loads(json.dumps(self._load()))

    def save(self, data: dict) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
        self._mtime = None

    # -- queries ----------------------------------------------------------------------
    def projects(self) -> dict:
        return self._load().get("projects") or {}

    def shared_keys(self) -> set:
        d = self._load()
        tags = d["shared_tags"] if "shared_tags" in d else DEFAULT_SHARED_TAGS
        return {norm_key(t) for t in tags if norm_key(t)}

    def resolve(self, name: str) -> "tuple[str, list]":
        """(canonical project, aliases) for a project name OR any of its aliases.
        Unknown names resolve to themselves with no aliases."""
        key = norm_key(name)
        for proj, spec in self.projects().items():
            if key == norm_key(proj) or key in {norm_key(a) for a in spec["aliases"]}:
                return proj, list(spec["aliases"])
        return (name or "").strip().lower(), []

    def scope_keys(self, name: str) -> set:
        proj, aliases = self.resolve(name)
        return {k for k in (norm_key(proj), *map(norm_key, aliases)) if k}

    def expand_tags(self, tags: list) -> set:
        """normalized tag keys for a tag filter, each project expanded with its
        aliases (an alias also pulls in the canonical name and sibling aliases)."""
        out = set()
        for t in tags:
            out |= self.scope_keys(t) or {norm_key(t)}
        return {k for k in out if k}

    def all_keys(self) -> dict:
        """norm key -> canonical project, for every configured name and alias."""
        out = {}
        for proj, spec in self.projects().items():
            for n in (proj, *spec["aliases"]):
                if norm_key(n):
                    out[norm_key(n)] = proj
        return out


def scope_class(tags, scope_keys: set, shared_keys: set) -> str:
    """'in' (tagged for the scope), 'shared' (untagged or only shared/domain
    tags), or 'out' (tagged for something else)."""
    keys = {norm_key(t) for t in (tags or []) if norm_key(t)}
    if keys & scope_keys:
        return "in"
    if not keys or keys <= shared_keys:
        return "shared"
    return "out"
