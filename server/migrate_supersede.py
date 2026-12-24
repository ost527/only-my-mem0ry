#!/usr/bin/env python3
"""Retro-apply supersede relations to a store that predates the status field.

Before the duplicate gate existed, a corrected fact was written as a NEW memory
whose prose said the old one was wrong -- and the old one kept ranking in recall.
This walks those corrections and records the relation properly, so search returns
current truth. Nothing is deleted and no vector is touched: it only writes the
sidecar's `status` / `supersedes` maps, exactly like supersede_memory would.

The pairs are NOT guessed here. Feed it a reviewed JSON list (`--pairs`), so the
judgement stays with a human. Its shape is:

    [{"new": "<current-id>", "old": ["<outdated-id>", ...], "reason": "why"}]

    # 1. review and write /tmp/pairs.json yourself
    # 2. dry run, then apply
    .venv/bin/python server/migrate_supersede.py --pairs /tmp/pairs.json
    .venv/bin/python server/migrate_supersede.py --pairs /tmp/pairs.json --apply

USAGE -- stop the backend first so nothing else writes the sidecar:
    launchctl kill TERM gui/$(id -u)/com.only-my-mem0ry.server
A timestamped copy of the sidecar is written before any change.
"""
import argparse
import json
import os
import shutil
import sys

from mem0_store import (
    expand, is_backend_up, load_meta, save_meta, record_supersede, status_of, journal_path,
    acquire_single_writer_lock, SingleWriterLockError, StateUnreadable, StateWriteError,
    apply_installed_server_env,
)


def load_texts(chroma_path: str, collection: str, user: str) -> dict:
    """{id: text} straight from Chroma metadata, so we can show what changes and
    refuse to touch ids that do not exist."""
    import chromadb
    col = chromadb.PersistentClient(path=chroma_path).get_collection(collection)
    res = col.get(include=["metadatas"])
    out = {}
    for mid, meta in zip(res.get("ids") or [], res.get("metadatas") or []):
        meta = meta or {}
        if user and meta.get("user_id") != user:
            continue
        out[mid] = meta.get("data", "") or ""
    return out


def sidecar_path(chroma: str, given: str = "") -> str:
    return expand(given or os.path.join(os.path.dirname(expand(chroma)), "memory_meta.json"))


def main() -> int:
    try:
        apply_installed_server_env()
    except StateUnreadable as e:
        sys.exit(f"ERROR: {e}")
    default_chroma = expand(os.environ.get("MEM0_CHROMA_PATH", "~/.only-my-mem0ry/chroma"))
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", required=True,
                    help='JSON: [{"new": id, "old": [ids], "reason": str}]')
    ap.add_argument("--meta", default=os.environ.get("MEM0_META_FILE"))
    ap.add_argument("--chroma", default=default_chroma)
    ap.add_argument("--collection", default=os.environ.get("MEM0_COLLECTION", "mem0"))
    ap.add_argument("--user", default=os.environ.get(
        "MEM0_DEFAULT_USER", "developer_workspace"))
    ap.add_argument("--apply", action="store_true",
                    help="write the changes (default is a dry run)")
    a = ap.parse_args()
    a.chroma = expand(a.chroma)
    a.meta = sidecar_path(a.chroma, a.meta or "")
    host = os.environ.get("MEM0_MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("MEM0_MCP_PORT", "8765"))

    if a.apply and is_backend_up(host, port):
        sys.exit(f"Backend is running on {host}:{port}. Stop it first:\n"
                 f"  launchctl kill TERM gui/$(id -u)/com.only-my-mem0ry.server")

    if a.apply:
        # the backend rewrites the sidecar too, so hold its lock from the read to the save
        try:
            lock = acquire_single_writer_lock(a.chroma)  # noqa: F841 (held until exit)
        except SingleWriterLockError:
            sys.exit(f"Another process holds the writer lock on {a.chroma}. Stop the backend / "
                     "other tools first.")
        if os.path.exists(journal_path(a.meta)):
            sys.exit("A change of a memory was cut off. Start the backend once (it finishes "
                     "that change), stop it, then run this again.")

    pairs = json.load(open(a.pairs, encoding="utf-8"))
    try:
        meta = load_meta(a.meta)
    except StateUnreadable as e:
        sys.exit(f"ERROR: {e}")
    texts = load_texts(a.chroma, a.collection, a.user)

    planned, skipped, unknown = [], [], []
    # Work on a copy so a dry run cannot leave a half-applied sidecar behind.
    preview = json.loads(json.dumps(meta))
    for p in pairs:
        new, olds = p.get("new"), list(p.get("old") or [])
        reason = (p.get("reason") or "").strip()
        if new not in texts:
            unknown.append(("new", new))
            continue
        bad = [o for o in olds if o not in texts]
        if bad:
            unknown.extend(("old", o) for o in bad)
            olds = [o for o in olds if o in texts]
        if not olds:
            continue
        already = [o for o in olds if status_of(preview.get("status", {}), o) != "active"]
        changed = record_supersede(preview, new, olds, reason)
        if changed:
            planned.append((new, changed, reason))
        skipped.extend(already)

    print(f"검토 대상 {len(pairs)}쌍 | 적용 예정 {len(planned)}쌍 "
          f"({sum(len(c) for _, c, _ in planned)}건 supersede)")
    if unknown:
        print(f"⚠️ 존재하지 않는 id {len(unknown)}건: "
              f"{', '.join(k + ':' + str(v)[:8] for k, v in unknown[:8])}")
    if skipped:
        print(f"ℹ️ 이미 supersede 상태라 건너뜀: {len(skipped)}건")
    print()
    for new, changed, reason in planned:
        print(f"[신규 {new[:8]}] {texts[new][:100]}")
        if reason:
            print(f"   근거: {reason}")
        for o in changed:
            print(f"   ⚠️→ {o[:8]}  {texts[o][:95]}")
        print()

    if not a.apply:
        print("— dry run. 적용하려면 --apply 를 붙일 것. 아무것도 쓰지 않았다.")
        return 0
    if not planned:
        print("적용할 변경이 없다.")
        return 0

    bak = a.meta + ".bak." + __import__("time").strftime("%Y%m%d-%H%M%S")
    if os.path.exists(a.meta):
        shutil.copy2(a.meta, bak)
    else:
        bak = "(없음: 사이드카가 아직 없었다)"
    try:
        save_meta(a.meta, preview)
    except StateWriteError as e:
        sys.exit(f"ERROR: {e}; 아무것도 바뀌지 않았다.")
    after = load_meta(a.meta)
    print(f"✅ 적용됨. status {len(after['status'])}건, "
          f"supersedes {len(after['supersedes'])}건.")
    print(f"   사이드카 백업: {bak}")
    print("   되돌리려면 이 백업을 되돌려 놓거나 set_status(id, 'active') 를 쓸 것.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
