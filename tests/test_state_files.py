"""State files (stdlib only): a file that cannot be read is never taken for an empty one,
a failed save is never reported as done, a change of a text is recorded before it happens,
and new files are private. The server-level counterparts are in test_state_safety.py."""
import json
import os
import re
import stat
import subprocess
import sys

import pytest

import mem0_store as store
from mem0_aux import AuxStore, FEEDBACK_WITHDRAWN
from mem0_projects import Projects
from mem0_store import StateUnreadable, StateWriteError

SERVER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server")
needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


# ---- the sidecar ---------------------------------------------------------------------

BROKEN = {"empty": b"", "cut": b'{"tags": {"a": ["x"]', "list": b"[1]", "null": b"null",
          "bytes": b"\xff\xfe{}", "deep": b"[" * 200_000,
          "wrong-type": b'{"pinned": {"a": 1}}'}


@pytest.mark.parametrize("name", BROKEN)
def test_unreadable_sidecar_is_an_error_not_an_empty_store(tmp_path, name):
    p = tmp_path / "memory_meta.json"
    p.write_bytes(BROKEN[name])
    with pytest.raises(StateUnreadable) as e:
        store.load_meta(str(p))
    assert str(p) in str(e.value) and "nothing was changed" in str(e.value)
    assert p.read_bytes() == BROKEN[name]


def test_a_pin_that_is_no_id_is_left_out(tmp_path):
    p = tmp_path / "memory_meta.json"
    p.write_text('{"pinned": [null, "m", 3], "tags": {"m": ["x"]}}')
    meta = store.load_meta(str(p))
    assert meta["pinned"] == ["m"] and meta["tags"] == {"m": ["x"]}


@needs_permissions
def test_permission_error_directory_and_dangling_link_are_unreadable(tmp_path):
    p = tmp_path / "meta.json"
    store.save_meta(str(p), {"tags": {"a": ["x"]}})
    os.chmod(p, 0)
    with pytest.raises(StateUnreadable, match="Permission denied"):
        store.load_meta(str(p))
    os.chmod(p, 0o600)
    assert store.load_meta(str(p))["tags"] == {"a": ["x"]}
    os.mkdir(tmp_path / "dir.json")
    os.symlink(tmp_path / "gone", tmp_path / "link.json")
    for bad in ("dir.json", "link.json"):
        with pytest.raises(StateUnreadable):
            store.load_meta(str(tmp_path / bad))


@needs_permissions
def test_a_failed_save_raises_and_leaves_the_file_as_it_was(tmp_path):
    p = tmp_path / "meta.json"
    store.save_meta(str(p), {"tags": {"a": ["x"]}})
    before = p.read_bytes()
    os.chmod(tmp_path, 0o500)
    try:
        with pytest.raises(StateWriteError) as e:
            store.save_meta(str(p), {"tags": {}})
    finally:
        os.chmod(tmp_path, 0o700)
    assert str(p) in str(e.value) and p.read_bytes() == before
    assert os.listdir(tmp_path) == ["meta.json"]


# ---- journal -------------------------------------------------------------------------

ENTRY = {"text": "old text", "ts": "2026-01-01T00:00:00", "op": "update", "user_id": "u"}


def _settle(meta, rec, text=None, added=None, depth=5):
    return store.settle_journal(meta, rec, depth, lambda mid: text,
                                lambda user, t, since, taken: next(
                                    (i for i in (added or {}).get(t, []) if i not in taken), None))


@pytest.mark.parametrize("op", ["update", "delete"])
def test_a_change_that_never_happened_leaves_no_history(op):
    meta = store.empty_meta()
    meta["tags"]["m"], meta["pinned"] = ["x"], ["m"]
    before = json.dumps(meta)
    _settle(meta, {"op": op, "id": "m", "entry": {**ENTRY, "op": op}}, text="old text")
    assert json.dumps(meta) == before


def test_a_change_that_did_happen_is_completed_once():
    meta = store.empty_meta()
    rec = {"op": "update", "id": "m", "entry": ENTRY}
    for _ in range(2):                              # settling twice changes nothing more
        _settle(meta, rec, text="new text")
    assert meta["history"] == {"m": [ENTRY]}
    meta["tags"]["m"], meta["pinned"], meta["status"]["m"] = ["x"], ["m", "n"], "retired"
    gone = {**ENTRY, "op": "delete", "text": "new text"}
    _settle(meta, {"op": "delete", "id": "m", "entry": gone}, text=None)
    assert meta["history"]["m"] == [ENTRY, gone]
    assert not meta["tags"] and meta["pinned"] == ["n"] and not meta["status"]


def test_null_in_a_state_file_reads_as_an_absent_key(tmp_path):
    p = tmp_path / "meta.json"
    p.write_text(json.dumps({**dict.fromkeys(store.empty_meta()), "tags": {"a": ["x"]}}))
    assert store.load_meta(str(p)) == {**store.empty_meta(), "tags": {"a": ["x"]}}
    p = tmp_path / "projects.json"
    p.write_text('{"projects": null, "shared_tags": null, "mine": null}')
    projects = Projects(str(p))
    assert projects.editable() == {"projects": {}, "mine": None}
    assert "infra" in projects.shared_keys()                    # the built-in list, as if absent


def test_a_late_settle_keeps_labels_set_in_the_meantime():
    meta = store.empty_meta()
    meta["tags"]["id1"] = ["newer"]
    rec = {"op": "add", "user": "u", "since": "", "items": [
        {"text": "t", "labels": {"tags": ["old"], "types": "fact"}}]}
    _settle(meta, rec, added={"t": ["id1"]})
    assert meta["tags"] == {"id1": ["newer"]} and meta["types"] == {"id1": "fact"}


def test_a_linked_state_file_stays_a_link(tmp_path):
    (tmp_path / "real").mkdir()
    real, link = tmp_path / "real" / "meta.json", tmp_path / "meta.json"
    store.save_meta(str(real), {"tags": {}})
    link.symlink_to(real)
    store.save_meta(str(link), {"tags": {"a": ["x"]}})
    assert link.is_symlink() and store.load_meta(str(real))["tags"] == {"a": ["x"]}
    assert os.listdir(tmp_path / "real") == ["meta.json"]


def test_saving_works_where_file_modes_do_not(tmp_path, monkeypatch):
    def unsupported(*a):
        raise OSError(45, "Operation not supported")
    monkeypatch.setattr(store.os, "fchmod", unsupported)
    store.save_meta(str(tmp_path / "meta.json"), {"tags": {"a": ["x"]}})
    assert store.load_meta(str(tmp_path / "meta.json"))["tags"] == {"a": ["x"]}


def test_added_memories_get_their_labels_and_supersede():
    meta = store.empty_meta()
    rec = {"op": "add", "user": "u", "since": "", "items": [
        {"text": "same", "labels": {"tags": ["one"]}},
        {"text": "never stored", "labels": {"tags": ["lost"]}},
        {"text": "same", "labels": {"tags": ["two"], "supersedes": {"ids": ["old"],
                                                                     "reason": "r"}}}]}
    _settle(meta, rec, added={"same": ["id1", "id2"]})
    assert meta["tags"] == {"id1": ["one"], "id2": ["two"]}
    assert meta["status"] == {"old": "superseded"}
    assert meta["supersedes"]["id2"]["replaces"] == ["old"]


def test_history_keeps_the_newest_versions_only():
    meta = store.empty_meta()
    for i in range(4):
        store.push_history(meta, "m", {**ENTRY, "text": str(i)}, 2)
    assert [h["text"] for h in meta["history"]["m"]] == ["2", "3"]
    store.push_history(meta, "off", ENTRY, 0)
    assert "off" not in meta["history"]


def test_journal_roundtrip_and_a_damaged_one_blocks_the_next_change(tmp_path):
    meta = str(tmp_path / "meta.json")
    assert store.read_journal(meta) is None
    store.write_journal(meta, {"op": "delete", "id": "m", "entry": ENTRY})
    assert mode(store.journal_path(meta)) == 0o600
    assert store.read_journal(meta)["entry"] == ENTRY
    store.clear_journal(meta)
    store.clear_journal(meta)
    assert store.read_journal(meta) is None
    with open(store.journal_path(meta), "w") as f:
        f.write('{"op": "del')
    with pytest.raises(StateUnreadable):
        store.read_journal(meta)


@pytest.mark.parametrize("rec,named", [
    ({"op": "add"}, "items"), ({"op": "update", "id": "m"}, "entry"),
    ({"op": "delete", "entry": None}, "id"), ({"op": "update", "id": "m", "entry": {}}, None),
    ({"op": "update", "id": "m", "entry": {"ts": "x"}}, "entry"),
    ({"op": "add", "user": "u", "since": "", "items": [{"text": "t"}]}, "items")])
def test_an_incomplete_journal_is_named(tmp_path, rec, named):
    meta = str(tmp_path / "meta.json")
    store.write_journal(meta, rec)
    if named is None:
        assert store.read_journal(meta) == rec
        return
    with pytest.raises(StateUnreadable) as e:
        store.read_journal(meta)
    assert store.journal_path(meta) in str(e.value) and named in str(e.value)


# ---- projects.json -------------------------------------------------------------------

GOOD = '{"projects": {"shop": {"aliases": ["shop-api", "store"], "note": "mine"}}}'


@pytest.mark.parametrize("text", ['{"projects": {"shop": {"aliases": ["shop-api",, "store"]}}}',
                                  "", "[]", '{"projects": []}', '{"shared_tags": "infra"}',
                                  '{"projects": {"shop": {"aliases": "shop-api"}}}'])
def test_unreadable_projects_file_is_never_written(tmp_path, text):
    path = tmp_path / "projects.json"
    path.write_text(text)
    p = Projects(str(path))
    assert p.projects() == {} and str(path) in str(p.error)
    for change in (p.editable, lambda: p.save({"projects": {"new": {"aliases": ["x"]}}})):
        with pytest.raises(StateUnreadable):
            change()
    assert path.read_text() == text
    path.write_text(GOOD)                                  # repaired: works again at once
    assert p.resolve("store")[0] == "shop" and p.error is None
    path.write_text(text)                                  # broken later: last good copy
    assert p.resolve("store")[0] == "shop" and p.error is not None


def test_projects_keep_unknown_keys_and_join_names_that_differ_in_case(tmp_path):
    path = tmp_path / "projects.json"
    path.write_text('{"projects": {"Shop": {"aliases": ["a"], "note": "mine"}, "shop": ["b"]}, '
                    '"other": 1}')
    p = Projects(str(path))
    p.save(p.editable())
    data = json.loads(path.read_text())
    assert data == {"projects": {"shop": {"aliases": ["a", "b"], "note": "mine"}}, "other": 1}


# ---- withdrawing feedback closes what only it had proposed ---------------------------

def _flag(aux, signal, mem="m", h="h"):
    fid = aux.add_feedback("u", mem, signal, "", [], "", "", h)["id"]
    aux.upsert_proposal(f"p-{mem}", "u", "retire_flagged", [mem], h, {"feedback_id": fid},
                        {"op": "set_status"}, "s")
    return fid


def test_withdraw_closes_only_the_proposal_it_caused(tmp_path):
    aux = AuxStore(str(tmp_path / "aux.sqlite3"))
    wrong, outdated, other = _flag(aux, "wrong"), _flag(aux, "outdated"), _flag(aux, "wrong", "n")
    assert aux.withdraw("u", outdated) == ("withdrawn", [])        # "wrong" still stands
    assert aux.get_proposal("p-m")["evidence"]["feedback_id"] == wrong
    assert aux.withdraw("intruder", wrong) == ("not_found", [])
    assert aux.withdraw("u", wrong) == ("withdrawn", ["p-m"])
    p = aux.get_proposal("p-m")
    assert p["status"] == "stale" and p["decision_note"] == FEEDBACK_WITHDRAWN
    assert aux.get_proposal("p-n")["status"] == "pending"
    _flag(aux, "wrong")                                            # said again: asked again
    assert aux.get_proposal("p-m")["status"] == "pending"
    for decided in ("applied", "rejected", "reverted"):
        aux.set_proposal("p-n", status=decided)
        assert aux.withdraw("u", other)[1] == [] and aux.get_proposal("p-n")["status"] == decided


def test_withdraw_finishes_one_withdrawn_by_an_older_version(tmp_path):
    aux = AuxStore(str(tmp_path / "aux.sqlite3"))
    fid = _flag(aux, "wrong")
    aux.db.execute("UPDATE feedback SET withdrawn_at='2026-01-01' WHERE id=?", (fid,))
    assert aux.withdraw("u", fid) == ("already", ["p-m"])


# ---- file modes ----------------------------------------------------------------------

@pytest.fixture
def umask022():
    old = os.umask(0o022)
    yield
    os.umask(old)


def test_new_state_is_private_and_existing_modes_are_kept(tmp_path, umask022):
    chroma = tmp_path / "state" / "chroma"
    store.acquire_single_writer_lock(str(chroma)).close()
    aux = AuxStore(str(tmp_path / "state" / "aux.sqlite3"))
    aux.add_feedback("u", "m", "wrong", "", [], "", "", "h")
    store.save_meta(str(tmp_path / "state" / "meta.json"), {})
    Projects(str(tmp_path / "state" / "projects.json")).save({"projects": {}})
    with store.open_private(str(tmp_path / "state" / "MEMORY.md")) as f:
        f.write("x")
    seen = {os.path.relpath(os.path.join(d, n), tmp_path): mode(os.path.join(d, n))
            for d, dirs, files in os.walk(tmp_path) for n in dirs + files}
    assert "state/aux.sqlite3-wal" in seen and "state/chroma/.writer.lock" in seen
    assert {k: oct(v) for k, v in seen.items() if v != (0o700 if k in (
        "state", "state/chroma") else 0o600)} == {}
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    store.make_private_dir(str(shared))
    (shared / "core.md").write_text("x")
    os.chmod(shared / "core.md", 0o640)
    store.atomic_write(str(shared / "core.md"), "y")
    assert mode(shared) == 0o755 and mode(shared / "core.md") == 0o640


# ---- offline tools -------------------------------------------------------------------

def _tool(name, *args, **env):
    e = {**os.environ, **{k: str(v) for k, v in env.items()}}
    return subprocess.run([sys.executable, os.path.join(SERVER, name), *map(str, args)],
                          env=e, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("tool,out", [("export_memory.py", "MEMORY.md"),
                                      ("build_memory_viewer.py", "memory-viewer.html")])
def test_export_with_an_unreadable_sidecar_keeps_the_previous_export(tmp_path, tool, out):
    (tmp_path / "memory_meta.json").write_text('{"tags": ')
    (tmp_path / out).write_text("the last good export")
    r = _tool(tool, MEM0_CHROMA_PATH=tmp_path / "chroma", MEM0_META_FILE=tmp_path / "memory_meta.json")
    assert r.returncode == 1 and "memory_meta.json" in r.stderr and "Traceback" not in r.stderr
    assert (tmp_path / out).read_text() == "the last good export"


def test_migrate_supersede_refuses_a_broken_sidecar_and_a_held_lock(tmp_path):
    meta, chroma = tmp_path / "meta.json", tmp_path / "chroma"
    meta.write_text('{"tags": ')
    (tmp_path / "pairs.json").write_text("[]")
    args = ("--pairs", tmp_path / "pairs.json", "--meta", meta, "--chroma", chroma, "--apply")
    r = _tool("migrate_supersede.py", *args, MEM0_MCP_PORT=1)
    assert r.returncode == 1 and str(meta) in r.stderr and "Traceback" not in r.stderr
    assert meta.read_text() == '{"tags": ' and len(list(tmp_path.glob("meta.json*"))) == 1
    held = store.acquire_single_writer_lock(str(chroma))
    r = _tool("migrate_supersede.py", *args, MEM0_MCP_PORT=1)
    held.close()
    assert r.returncode == 1 and "writer lock" in r.stderr


def test_an_interrupted_migration_is_not_taken_for_the_whole_store(tmp_path):
    chroma, backup = str(tmp_path / "chroma"), str(tmp_path / "chroma.bak.1")
    assert store.interrupted_migration(chroma) == ""
    store.begin_migration(chroma, backup)
    msg = store.interrupted_migration(chroma)
    assert backup in msg and "incomplete" in msg
    os.mkdir(backup)
    os.mkdir(chroma)
    r = subprocess.run(["bash", "-c", msg.splitlines()[-1]], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr                 # the printed command really repairs it
    assert store.interrupted_migration(chroma) == "" and os.path.isdir(chroma + ".partial")
    store.begin_migration(chroma, backup)
    store.end_migration(chroma)
    assert store.interrupted_migration(chroma) == ""


def test_export_shows_what_is_no_longer_current():
    from build_memory_viewer import build_payload
    from export_memory import render_markdown
    meta = store.empty_meta()
    store.record_supersede(meta, "new", ["old"])
    meta["validity"]["new"], meta["layers"]["new"] = {"from": "2026-01-01"}, "procedural"
    mems = [{"id": i, "text": i, "created": None, "updated": None} for i in ("new", "old")]
    payload = build_payload(mems, set(), {}, {}, {}, {}, {}, "u", meta)
    md = render_markdown(payload)
    assert re.search(r"id: old\]\*\*\s+⚠️ SUPERSEDED by new", md)
    assert "(valid 2026-01-01 → …)" in md and "(layer: procedural)" in md
    assert "status" not in payload["memories"][0]
