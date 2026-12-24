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
"Only-My-Mem0ry". The file is optional: a missing file means "no aliases". A file
that exists but cannot be read is never fatal either (the last good copy, or no
aliases, is used and `error` says why), but it is not written until it reads
again, so a typo in it cannot cost the aliases it holds. Writes are atomic.
"""
import os
import json
import logging

from mem0_store import (
    atomic_write, make_private_dir, read_json_state, StateUnreadable, StateWriteError,
)
from mem0_text import norm_key, word_pieces

logger = logging.getLogger("mem0-mcp.projects")

DEFAULT_SHARED_TAGS = (
    "infra", "infrastructure", "shared", "global", "common", "env", "environment",
    "preferences", "preference", "profile", "user", "tools", "tooling", "workflow",
    "ops", "devops", "security", "network", "personal", "general",
)


def clean_projects(data) -> dict:
    """Normalized names and aliases; ValueError when the shape is not ours. Two names
    that only differ in case are one project, so their aliases are joined."""
    if not isinstance(data, dict):
        raise ValueError("the top level is not a JSON object")
    data = {k: v for k, v in data.items()            # null reads as an absent key
            if v is not None or k not in ("projects", "shared_tags")}
    projects = data.get("projects", {})
    if not isinstance(projects, dict):
        raise ValueError("'projects' is not a JSON object")
    clean = {}
    for name, spec in projects.items():
        key = str(name).strip().lower()
        spec = spec if isinstance(spec, dict) else {"aliases": spec}
        aliases = spec.get("aliases") or []
        if not isinstance(aliases, list):
            raise ValueError(f"the aliases of '{name}' are not a JSON array")
        known = clean.setdefault(key, {"aliases": []})
        known.update({k: v for k, v in spec.items() if k != "aliases"})
        known["aliases"] = sorted({str(a).strip().lower() for a in aliases if str(a).strip()}
                                  .union(known["aliases"]) - {key})
    if "shared_tags" in data and not isinstance(data["shared_tags"], list):
        raise ValueError("'shared_tags' is not a JSON array")
    return {**data, "projects": clean}


def with_aliases(data: dict, project: str, aliases, absorb=()) -> dict:
    """`data` (projects.json) with `aliases` added to `project`, or to the project that has
    that name as an alias. The projects in `absorb` were renamed to it: their entries move
    into it. ValueError when an alias belongs to yet another project."""
    projects = {p: dict(spec) for p, spec in data.get("projects", {}).items()}
    owner = {norm_key(n): p for p, spec in projects.items() for n in (p, *spec["aliases"])}
    target = owner.get(norm_key(project), project.strip().lower())
    gone = [p for p in projects if p != target and norm_key(p) in set(map(norm_key, absorb))]
    names = set(aliases).union(gone, *(projects[p]["aliases"] for p in gone))
    for name in sorted(names):
        if owner.get(norm_key(name)) not in (None, target, *gone):
            raise ValueError(f"'{name}' belongs to the project '{owner[norm_key(name)]}' now "
                             "(project_aliases)")
    spec = {}
    for p in (*gone, target):                    # keep settings we do not know
        spec.update(projects.pop(p, {}))
    known = {norm_key(target)}
    spec["aliases"] = list((data.get("projects", {}).get(target) or {}).get("aliases") or [])
    known |= set(map(norm_key, spec["aliases"]))
    spec["aliases"] += [n for n in sorted(names) if norm_key(n) not in known]
    return clean_projects({**data, "projects": {**projects, target: spec}})


class Projects:
    """Loaded projects.json, re-read when the file changes."""

    def __init__(self, path: str):
        self.path = path
        self.error = None            # StateUnreadable while the file cannot be read
        self._sig = None
        self._data = {"projects": {}}

    # -- io ---------------------------------------------------------------------------
    def _signature(self):
        try:
            st = os.stat(self.path)
            return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)
        except OSError as e:
            return e.errno

    def _load(self) -> dict:
        sig = self._signature()
        if sig == self._sig and self.error is None:
            return self._data
        try:
            data = read_json_state(self.path)
            if data is None and not os.path.exists(self.path):
                data = {}
            self._data, self.error = clean_projects(data), None
        except StateUnreadable as e:
            self._unreadable(e)
        except ValueError as e:
            self._unreadable(StateUnreadable(self.path, e))
        self._sig = sig
        return self._data

    def _unreadable(self, e) -> None:
        if self.error is None or str(e) != str(self.error):
            logger.warning("%s", e)
        self.error = e

    def data(self) -> dict:
        return json.loads(json.dumps(self._load()))

    def editable(self) -> dict:
        """data() for a caller that will save(): raises StateUnreadable when the file
        cannot be read, because saving would drop what it holds."""
        self._load()
        if self.error:
            raise self.error
        return self.data()

    def save(self, data: dict) -> None:
        self.editable()
        try:
            make_private_dir(os.path.dirname(self.path) or ".")
            atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
        except (OSError, ValueError) as e:
            raise StateWriteError(self.path, getattr(e, "strerror", None) or e) from e
        self._sig = None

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


def names_project(text: str, scope_keys: set, known_keys=()) -> bool:
    """Does the text say one of these project names (norm keys), as whole words? "Nova
    Recall의", nova_recall and nova-recall/server.py name nova-recall; "atlassian" does
    not name atlas. Where a longer configured name (`known_keys`) stands, that one is
    meant: "recall-cloud" does not name recall."""
    keys = {*scope_keys, *known_keys}
    longest = max(map(len, keys), default=0)
    words = word_pieces(text)
    i = 0
    while i < len(words):
        said, j, joined = None, i, ""
        while j < len(words) and len(joined) < longest:
            for form in words[j]:                   # with and without its particle
                if joined + form in keys:
                    said = (joined + form, j)
            joined += words[j][0]
            j += 1
        if said and said[0] in scope_keys:
            return True
        i = said[1] + 1 if said else i + 1
    return False
