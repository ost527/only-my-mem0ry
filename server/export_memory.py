#!/usr/bin/env python3
"""
export_memory.py — dump ALL of your only-my-mem0ry memories to a single Markdown
(MEMORY.md-style) or JSON file.

Like the HTML viewer, it reads the Chroma store + the sidecar (memory_meta.json)
DIRECTLY: no embedding model, no LLM, and no running MCP server are needed. Every
memory is exported with its id, text, semantic type, tags, provenance, confidence,
and created/updated dates. This is the local counterpart of memanto's
`memory export` / `MEMORY.md` sync.

Usage:
    .venv/bin/python server/export_memory.py                 # -> ~/.only-my-mem0ry/MEMORY.md
    .venv/bin/python server/export_memory.py --format json   # -> ~/.only-my-mem0ry/memory-export.json
    .venv/bin/python server/export_memory.py --out /tmp/dump.md

Options mirror the server env vars (MEM0_CHROMA_PATH, MEM0_COLLECTION,
MEM0_DEFAULT_USER, MEM0_META_FILE).
"""
import os
import sys
import json
import argparse

from mem0_store import (
    expand as _expand, open_private, apply_installed_server_env, StateUnreadable,
)
# Reuse the viewer's Chroma reader + payload builder (single source of truth for
# how a memory + its sidecar metadata become one record). chromadb is imported
# lazily inside load_memories, so importing this module stays cheap (and testable).
from build_memory_viewer import (
    load_memories, build_payload, read_sidecar, note_other_users,
)
from mem0_lifecycle import local_day


def render_markdown(payload: dict) -> str:
    """Render the export payload (from build_payload) as a readable MEMORY.md.
    Pure (no I/O) so it is unit-testable without Chroma."""
    lines = [
        "# Memory export — only-my-mem0ry",
        "",
        (f"<!-- Generated {payload['generated']} · user {payload['user']} · "
         f"{payload['total']} memories ({payload['pinnedCount']} pinned). "
         "Auto-generated snapshot; safe to read or share. -->"),
        "",
    ]
    for r in payload["memories"]:
        bits = []
        if r.get("pinned"):
            bits.append("📌 core")
        if r.get("status"):
            by = ", ".join(r.get("superseded_by") or [])
            bits.append(f"⚠️ {r['status'].upper().replace('_', ' ')}" + (f" by {by}" if by else ""))
        if r.get("valid_from") or r.get("valid_to"):
            bits.append(f"(valid {local_day(r.get('valid_from')) or '…'} → "
                        f"{local_day(r.get('valid_to')) or '…'})")
        if r.get("layer"):
            bits.append(f"(layer: {r['layer']})")
        if r.get("type"):
            bits.append(f"[{r['type']}]")
        origin, src = r.get("origin", ""), r.get("source", "")
        if origin or src:
            bits.append("«" + " · ".join(x for x in (origin, src) if x) + "»")
        if r.get("confidence"):
            bits.append(f"(conf: {r['confidence']})")
        bits += [f"#{t}" for t in (r.get("tags") or [])]
        suffix = ("  " + " ".join(bits)) if bits else ""
        lines.append(f"- **[id: {r['id']}]**{suffix}")
        for ln in (r.get("text", "") or "").splitlines() or [""]:
            lines.append(f"  {ln}")
        dates = []
        if r.get("created"):
            dates.append(f"created {local_day(r['created'])}")
        if r.get("updated") and r.get("updated") != r.get("created"):
            dates.append(f"updated {local_day(r['updated'])}")
        if r.get("count"):
            dates.append(f"used {r['count']}x")
        if dates:
            lines.append(f"  _{' · '.join(dates)}_")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_json(payload: dict) -> str:
    """Render the export payload as pretty JSON (round-trippable). Pure."""
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def main():
    try:
        apply_installed_server_env()
    except StateUnreadable as e:
        sys.exit(f"ERROR: {e}")
    default_chroma = _expand(os.environ.get("MEM0_CHROMA_PATH", "~/.only-my-mem0ry/chroma"))
    ap = argparse.ArgumentParser(description="Export all mem0 memories to Markdown or JSON.")
    ap.add_argument("--format", choices=["md", "json"], default="md", help="output format (default: md)")
    ap.add_argument("--out", default=None,
                    help="output path (default: <store parent>/MEMORY.md or memory-export.json)")
    ap.add_argument("--chroma", default=default_chroma, help="Chroma persist dir")
    ap.add_argument("--collection", default=os.environ.get("MEM0_COLLECTION", "mem0"))
    ap.add_argument("--user", default=os.environ.get("MEM0_DEFAULT_USER", "developer_workspace"))
    ap.add_argument("--meta", default=os.environ.get("MEM0_META_FILE"))
    args = ap.parse_args()

    chroma_path = _expand(args.chroma)
    state_dir = os.path.dirname(chroma_path)
    meta_path = _expand(args.meta or os.path.join(state_dir, "memory_meta.json"))
    out_path = _expand(args.out) if args.out else os.path.join(
        state_dir, "MEMORY.md" if args.format == "md" else "memory-export.json")

    meta, stats = read_sidecar(meta_path), {}
    try:
        memories = load_memories(chroma_path, args.collection, args.user, stats)
    except (FileNotFoundError, RuntimeError) as e:
        sys.exit(f"ERROR: {e}")
    payload = build_payload(
        memories, set(meta.get("pinned") or []), meta.get("access") or {},
        meta.get("tags") or {}, meta.get("types") or {}, meta.get("provenance") or {},
        meta.get("confidence") or {}, args.user, meta)
    text = render_json(payload) if args.format == "json" else render_markdown(payload)
    with open_private(out_path) as f:
        f.write(text)
    print("✅ Exported %d memories (%d pinned) -> %s"
          % (payload["total"], payload["pinnedCount"], out_path))
    note_other_users(stats, args.user)


if __name__ == "__main__":
    main()
