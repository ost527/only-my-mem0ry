"""Remove only our launch agents. Never follow configured paths for a purge."""
import argparse
from contextlib import closing, contextmanager
import json
import shutil
import sqlite3
import tempfile
import os
from pathlib import Path
import re
import subprocess
import sys

import service

from plist_settings import read_installed, Stop

HOME = Path.home()
LA = HOME / "Library/LaunchAgents"
LABEL = "com.only-my-mem0ry.server"
PLIST = LA / (LABEL + ".plist")
SAVED = LA / (LABEL + ".plist.saved")
DATA = HOME / ".only-my-mem0ry"


def check_path(path):
    if path.is_symlink() or (path.exists() and path.stat().st_uid != os.getuid()):
        raise Stop(f"Unsafe path: {path}")


def check_agent(label):
    path = LA / (label + ".plist")
    check_path(path)
    if path.exists() and read_installed(path).get("Label") != label:
        raise Stop(f"Unexpected label in {path}")
    info = service.owned_status(path)
    if info:
        service.pid(info)
    return path, info


def remove(path, info):
    label = path.stem
    service.stop(label, info)
    if path.exists():
        if label == LABEL:
            path.replace(SAVED)
        else:
            path.unlink()


def validate_store(db, dirs, files):
    from mem0_store import _META_KEYS

    def tables(conn):
        return {name for name, in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view','trigger')")}

    @contextmanager
    def read(path):
        # SQLite can create WAL/SHM even in mode=ro. Never do that in the store.
        wal = path.with_name(path.name + "-wal")
        with tempfile.TemporaryDirectory() as tmp:
            if wal in files and wal.stat().st_size:
                copy = Path(tmp) / path.name
                shutil.copyfile(path, copy)
                shutil.copyfile(wal, Path(tmp) / wal.name)
                uri = copy.as_uri() + "?mode=ro"
            else:
                uri = path.as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                yield conn

    with read(db) as conn:
        expected = set("""migrations acquire_write collection_metadata segment_metadata tenants
            databases collections maintenance_log segments embeddings embedding_metadata max_seq_id
            embedding_fulltext_search embedding_fulltext_search_data embedding_fulltext_search_idx
            embedding_fulltext_search_content embedding_fulltext_search_docsize
            embedding_fulltext_search_config embedding_metadata_array embeddings_queue
            embeddings_queue_config""".split())
        if tables(conn) != expected:
            raise Stop("Unknown or mixed Chroma schema")
        collections = conn.execute("SELECT id, name, database_id FROM collections").fetchall()
        if len(collections) != 1 or collections[0][1] != "mem0":
            raise Stop("Expected only the default mem0 collection")
        cid, _, database = collections[0]
        if (conn.execute("SELECT id, name, tenant_id FROM databases").fetchall() !=
                [(database, "default_database", "default_tenant")] or
                conn.execute("SELECT id FROM tenants").fetchall() != [("default_tenant",)]):
            raise Stop("Shared Chroma database")
        segments = conn.execute("SELECT id, scope, collection FROM segments").fetchall()
        if (len(segments) != 2 or {s[1] for s in segments} != {"VECTOR", "METADATA"}
                or any(s[2] != cid for s in segments)
                or conn.execute("SELECT 1 FROM embeddings_queue WHERE topic != ? LIMIT 1",
                                ("persistent://default/default/" + cid,)).fetchone()):
            raise Stop("Unexpected Chroma segments or queue")
        vectors = {s[0] for s in segments if s[1] == "VECTOR"}
        if any(d.parent == db.parent and d.name not in vectors for d in dirs):
            raise Stop("Unowned vector directory")

    with read(DATA / "memory_aux.sqlite3") as conn:
        required = set("feedback proposals oplog entities relations relation_evidence id_remap sqlite_sequence".split())
        if tables(conn) - {"consolidation_schedule"} != required:
            raise Stop("Unknown or mixed memory auxiliary database")
    if DATA / "mem0_history.db" in files:
        with read(DATA / "mem0_history.db") as conn:
            if tables(conn) != {"history", "messages"}:
                raise Stop("Unknown or mixed history database")
    for path in files:
        if path.name.endswith(("-wal", "-shm")) and path.with_name(path.name[:-4]) not in files:
            raise Stop(f"Orphaned SQLite file: {path}")
        if path.name == "CORE_MEMORY.md" and not path.read_text().startswith(
                "# Core memory (always-on) — only-my-mem0ry"):
            raise Stop(f"Unrecognized core file: {path}")
        if path.suffix == ".json":
            keys = {"memory_meta.json": set(_META_KEYS), "projects.json": {"projects", "shared_tags"},
                    "recall-index-v1.json": {"fp", "msig", "docs"}}[path.name]
            data = json.loads(path.read_text())
            if not isinstance(data, dict) or not data or set(data) - keys:
                raise Stop(f"Unrecognized JSON: {path}")


def purge():
    # No recursive removal. Reject unknown entries before deleting even one file.
    check_path(DATA)
    if not DATA.exists():
        return
    chroma = DATA / "chroma"
    check_path(chroma)
    lock = chroma / ".writer.lock"
    check_path(lock)
    db = chroma / "chroma.sqlite3"
    check_path(db)
    if not db.is_file() or db.stat().st_nlink != 1:
        raise Stop(f"Missing default Chroma database: {db}")
    if (not lock.is_file() or lock.stat().st_nlink != 1 or lock.stat().st_size > 24
            or not re.fullmatch(rb"[0-9]*\n?", lock.read_bytes())):
        raise Stop(f"Cannot identify default store: {DATA}")
    with db.open("rb") as f:
        if f.read(16) != b"SQLite format 3\0":
            raise Stop(f"Unrecognized database: {db}")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
    from mem0_store import acquire_single_writer_lock
    with acquire_single_writer_lock(str(chroma), retry_seconds=0):
        files = []
        dirs = []
        for root, subdirs, names in os.walk(DATA, onerror=raise_error):
            for name in subdirs + names:
                path = Path(root) / name
                check_path(path)
                rel = path.relative_to(DATA).as_posix()
                segment = r"chroma/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
                if path.is_dir() and re.fullmatch(r"cache|chroma|" + segment, rel):
                    dirs.append(path)
                elif path.is_file() and path.stat().st_nlink == 1 and re.fullmatch(
                    r"memory_meta\.json|CORE_MEMORY\.md|projects\.json|cache/recall-index-v1\.json|"
                    r"(?:memory_aux\.sqlite3|mem0_history\.db|chroma/chroma\.sqlite3)(?:-wal|-shm)?|"
                    r"chroma/\.writer\.lock|" + segment +
                    r"/(?:header\.bin|data_level0\.bin|length\.bin|link_lists\.bin|index_metadata\.pickle)", rel
                ):
                    files.append(path)
                else:
                    raise Stop(f"Unrecognized entry; no store files deleted: {path}")
        validate_store(db, dirs, files)
        # Commit removal in one rename. A failed unlink leaves the remainder
        # isolated, with its exact path printed for manual cleanup.
        staging = Path(tempfile.mkdtemp(prefix=".only-my-mem0ry-purge-", dir=HOME))
        isolated = staging / "store"
        try:
            DATA.rename(isolated)
            for path in files + list(reversed(dirs)):
                item = isolated / path.relative_to(DATA)
                if path in dirs:
                    item.rmdir()
                else:
                    item.unlink(missing_ok=True)
            isolated.rmdir()
            staging.rmdir()
        except OSError as exc:
            raise Stop(f"Check remaining files in {staging}: {exc}") from exc


def raise_error(error):
    raise error


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--purge", action="store_true")
    args = parser.parse_args()
    if not HOME.is_absolute() or ".." in HOME.parts or HOME == Path("/"):
        raise Stop("Unsafe HOME")
    for path in (HOME, HOME / "Library", LA, PLIST, SAVED):
        check_path(path)
    for path in (PLIST, SAVED):
        if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
            raise Stop(f"Unsafe settings file: {path}")
    if SAVED.exists() and read_installed(SAVED).get("Label") != LABEL:
        raise Stop(f"Unexpected saved settings: {SAVED}")
    if args.purge:
        settings = read_installed(PLIST if PLIST.exists() else SAVED)
        env = settings.get("EnvironmentVariables", {})
        if settings.get("Label") != LABEL or env.get("MEM0_COLLECTION", "mem0") != "mem0" or any(k in env for k in (
            "MEM0_CHROMA_PATH", "MEM0_META_FILE", "MEM0_CORE_FILE", "MEM0_PROJECTS_FILE",
            "MEM0_HISTORY_DB", "MEM0_AUX_DB", "MEM0_INDEX_CACHE"
        )):
            raise Stop("Purge needs a known installation with default data paths.")
        if input(f"Permanently delete memories in {DATA} and saved settings? Type DELETE: ") != "DELETE":
            raise Stop("Cancelled.")
    agents = [check_agent(label) for label in (LABEL, "com.mem0mcp.toggle")]
    for path, info in agents:
        remove(path, info)
    if args.purge:
        purge()
        SAVED.unlink()
        print("Default memory store and saved settings removed.")
    else:
        print(f"Kept memories, metadata and settings ({SAVED} if present).")
    print("Uninstalled agents. Kept venv, logs, plist.bak.*, legacy app and MCP client entries.")


if __name__ == "__main__":
    try:
        main()
    except (Stop, OSError, EOFError, sqlite3.Error, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
        sys.exit(f"Uninstall stopped: {exc}")
