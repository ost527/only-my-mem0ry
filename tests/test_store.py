"""Unit tests for the shared store/meta helpers (no embedder / Chroma needed)."""
import os
import plistlib
import socket

import pytest

from mem0_store import (
    expand, atomic_write, load_meta, save_meta,
    render_core_file, core_used, is_backend_up,
    normalize_tags, normalize_type, MEMORY_TYPES,
    normalize_origin, PROVENANCE_ORIGINS, prune_old_backups,
    installed_server_env, apply_installed_server_env,
    normalize_confidence, CONFIDENCE_LEVELS, parse_date, date_of,
    acquire_single_writer_lock, SingleWriterLockError, WRITER_LOCKFILE,
    recreate_collection_cosine,
    normalize_status, MEMORY_STATUSES, DEFAULT_SEARCH_STATUSES,
    status_of, is_visible, record_supersede, forget_supersede,
)

DEFAULTS = {"pinned": [], "access": {}, "tags": {}, "types": {}, "provenance": {},
            "confidence": {}, "history": {}, "status": {}, "supersedes": {},
            "layers": {}, "validity": {}, "inactive_spans": {}, "status_ts": {}}


class TestExpand:
    def test_makes_relative_absolute(self):
        assert os.path.isabs(expand("foo/bar"))

    def test_expands_tilde(self):
        out = expand("~/foo")
        assert "~" not in out and os.path.isabs(out)


class TestInstalledServerEnv:
    def test_explicit_process_values_win_over_the_installed_plist(self, tmp_path, monkeypatch):
        plist = tmp_path / "server.plist"
        plist.write_bytes(plistlib.dumps({"EnvironmentVariables": {
            "MEM0_CHROMA_PATH": "/installed/chroma", "MEM0_MCP_PORT": "9001",
            "PATH": "/not-copied"}}))
        monkeypatch.setenv("MEM0_CHROMA_PATH", "/explicit/chroma")
        monkeypatch.delenv("MEM0_MCP_PORT", raising=False)
        got = installed_server_env(str(plist))
        assert got == {"MEM0_CHROMA_PATH": "/installed/chroma", "MEM0_MCP_PORT": "9001"}
        apply_installed_server_env(str(plist))
        assert os.environ["MEM0_CHROMA_PATH"] == "/explicit/chroma"
        assert os.environ["MEM0_MCP_PORT"] == "9001"

    def test_missing_install_is_empty(self, tmp_path):
        assert installed_server_env(str(tmp_path / "missing.plist")) == {}

    def test_supersede_sidecar_defaults_beside_the_selected_store(self, tmp_path):
        from migrate_supersede import sidecar_path
        chroma = tmp_path / "custom" / "chroma"
        assert sidecar_path(str(chroma)) == str(tmp_path / "custom" / "memory_meta.json")
        assert sidecar_path(str(chroma), str(tmp_path / "given.json")) == str(tmp_path / "given.json")


class TestAtomicWrite:
    def test_creates_and_overwrites(self, tmp_path):
        p = tmp_path / "f.txt"
        atomic_write(str(p), "hello")
        assert p.read_text(encoding="utf-8") == "hello"
        atomic_write(str(p), "world")
        assert p.read_text(encoding="utf-8") == "world"

    def test_leaves_no_temp_file(self, tmp_path):
        p = tmp_path / "f.txt"
        atomic_write(str(p), "data")
        assert not (tmp_path / "f.txt.tmp").exists()

    def test_writes_unicode(self, tmp_path):
        p = tmp_path / "f.txt"
        atomic_write(str(p), "쿠팡 가격 — 화면공유")
        assert p.read_text(encoding="utf-8") == "쿠팡 가격 — 화면공유"


class TestMeta:
    def test_missing_file_returns_defaults(self, tmp_path):
        assert load_meta(str(tmp_path / "nope.json")) == DEFAULTS

    def test_roundtrip_preserves_unicode_and_keys(self, tmp_path):
        p = str(tmp_path / "m.json")
        meta = {
            "pinned": ["id1"],
            "access": {"id1": {"count": 2, "last": "2026-06-14"}},
            "tags": {"id1": ["proj", "infra"]},
            "types": {"id1": "decision"},
            "provenance": {"id1": {"origin": "explicit", "source": "user chat"}},
            "extra": "쿠팡",
        }
        save_meta(p, meta)
        loaded = load_meta(p)
        assert loaded["pinned"] == ["id1"]
        assert loaded["access"]["id1"]["count"] == 2
        assert loaded["tags"]["id1"] == ["proj", "infra"]
        assert loaded["types"]["id1"] == "decision"
        assert loaded["provenance"]["id1"]["origin"] == "explicit"
        assert loaded["extra"] == "쿠팡"

    def test_save_empty_dict_then_load_has_defaults(self, tmp_path):
        p = str(tmp_path / "m.json")
        save_meta(p, {})
        assert load_meta(p) == DEFAULTS


class TestRenderCoreFile:
    def test_empty_has_placeholder_and_header(self):
        text = render_core_file([])
        assert text.startswith("# Core memory (always-on)")
        assert "do not edit" in text.lower()
        assert "core memory is empty" in text

    def test_lists_items_with_ids(self):
        items = [{"id": "abc", "memory": "fact one"}, {"id": "def", "memory": "fact two"}]
        text = render_core_file(items)
        assert "- fact one  (id: abc)" in text
        assert "- fact two  (id: def)" in text


class TestCoreUsed:
    def test_sums_lengths(self):
        assert core_used([{"id": "1", "memory": "abc"}, {"id": "2", "memory": "de"}]) == 5

    def test_empty_is_zero(self):
        assert core_used([]) == 0


class TestNormalizeTags:
    def test_string_split_lower_dedup_sorted(self):
        assert normalize_tags("  #32min, Infra infra  proj-x") == ["32min", "infra", "proj-x"]

    def test_list_input_split_and_normalized(self):
        assert normalize_tags(["A", "b,c", "#a"]) == ["a", "b", "c"]

    def test_strips_leading_hash(self):
        assert normalize_tags("#tag") == ["tag"]

    def test_empty_inputs(self):
        assert normalize_tags("") == []
        assert normalize_tags(None) == []
        assert normalize_tags([]) == []

    def test_visually_identical_unicode_has_one_nfc_spelling(self):
        nfd = "회의록".encode().decode("utf-8")
        import unicodedata
        nfd = unicodedata.normalize("NFD", nfd)
        assert nfd != "회의록" and normalize_tags([nfd, "회의록"]) == ["회의록"]


class TestNormalizeType:
    def test_empty_inputs_return_empty_string(self):
        assert normalize_type("") == ""
        assert normalize_type(None) == ""
        assert normalize_type("   ") == ""

    def test_valid_type_is_canonicalized(self):
        assert normalize_type("fact") == "fact"
        assert normalize_type("DECISION") == "decision"
        assert normalize_type("  #Preference  ") == "preference"

    def test_every_vocabulary_member_is_accepted(self):
        for t in MEMORY_TYPES:
            assert normalize_type(t) == t
            assert normalize_type(t.upper()) == t

    def test_unknown_type_returns_none(self):
        assert normalize_type("banana") is None
        assert normalize_type("facts") is None      # no fuzzy/plural matching
        assert normalize_type("pref") is None

    def test_vocabulary_is_the_expected_13(self):
        assert len(MEMORY_TYPES) == 13
        assert len(set(MEMORY_TYPES)) == 13          # no duplicates
        assert MEMORY_TYPES == tuple(t.lower() for t in MEMORY_TYPES)
        for core in ("fact", "preference", "decision", "instruction", "error"):
            assert core in MEMORY_TYPES


class TestNormalizeOrigin:
    def test_empty_inputs_return_empty_string(self):
        assert normalize_origin("") == ""
        assert normalize_origin(None) == ""
        assert normalize_origin("   ") == ""

    def test_valid_origin_is_canonicalized(self):
        assert normalize_origin("explicit") == "explicit"
        assert normalize_origin("INFERRED") == "inferred"
        assert normalize_origin("  #Imported  ") == "imported"

    def test_every_origin_is_accepted(self):
        for o in PROVENANCE_ORIGINS:
            assert normalize_origin(o) == o
            assert normalize_origin(o.upper()) == o

    def test_unknown_origin_returns_none(self):
        assert normalize_origin("guess") is None
        assert normalize_origin("explicitly") is None      # no fuzzy matching

    def test_vocabulary_is_the_expected_three(self):
        assert PROVENANCE_ORIGINS == ("explicit", "inferred", "imported")


class TestNormalizeConfidence:
    def test_empty_inputs_return_empty_string(self):
        assert normalize_confidence("") == ""
        assert normalize_confidence(None) == ""
        assert normalize_confidence("   ") == ""

    def test_valid_confidence_is_canonicalized(self):
        assert normalize_confidence("high") == "high"
        assert normalize_confidence("MEDIUM") == "medium"
        assert normalize_confidence("  #Low  ") == "low"

    def test_every_level_is_accepted(self):
        for c in CONFIDENCE_LEVELS:
            assert normalize_confidence(c) == c
            assert normalize_confidence(c.upper()) == c

    def test_unknown_confidence_returns_none(self):
        assert normalize_confidence("certain") is None
        assert normalize_confidence("0.9") is None        # no numeric precision
        assert normalize_confidence("hi") is None

    def test_vocabulary_is_low_medium_high(self):
        assert CONFIDENCE_LEVELS == ("low", "medium", "high")


class TestParseDate:
    def test_empty_inputs_return_empty_string(self):
        assert parse_date("") == ""
        assert parse_date(None) == ""
        assert parse_date("   ") == ""

    def test_plain_date_passthrough(self):
        assert parse_date("2026-06-14") == "2026-06-14"

    def test_iso_timestamp_truncated_to_date(self):
        assert parse_date("2026-06-14T10:30:00") == "2026-06-14"
        assert parse_date("2026-06-14T10:30:00+09:00") == "2026-06-14"

    def test_invalid_returns_none(self):
        assert parse_date("not-a-date") is None
        assert parse_date("2026/06/14") is None          # wrong separator
        assert parse_date("2026-13-01") is None          # impossible month

    def test_date_of_takes_day_prefix(self):
        assert date_of("2026-06-14T10:30:00") == "2026-06-14"
        assert date_of("2026-06-14") == "2026-06-14"
        assert date_of("") == ""
        assert date_of(None) == ""


class TestPruneOldBackups:
    def _mk(self, tmp_path, *suffixes):
        store = tmp_path / "chroma"
        store.mkdir()
        for s in suffixes:
            (tmp_path / f"chroma.bak.{s}").mkdir()
        return str(store)

    def test_keep_zero_is_noop(self, tmp_path):
        store = self._mk(tmp_path, "1", "2", "3")
        assert prune_old_backups(store, 0) == []
        assert len(list(tmp_path.glob("chroma.bak.*"))) == 3

    def test_keeps_newest_n(self, tmp_path):
        store = self._mk(tmp_path, "1000000001", "1000000002", "1000000003", "1000000004")
        removed = prune_old_backups(store, 2)
        assert sorted(os.path.basename(r) for r in removed) == [
            "chroma.bak.1000000001", "chroma.bak.1000000002"]
        assert sorted(p.name for p in tmp_path.glob("chroma.bak.*")) == [
            "chroma.bak.1000000003", "chroma.bak.1000000004"]

    def test_never_removes_hand_named_or_protected_backups(self, tmp_path):
        store = self._mk(tmp_path, "1000000001", "1000000002", "before-upgrade")
        newest = str(tmp_path / "chroma.bak.1000000002")
        removed = prune_old_backups(store, 1, protect=(newest,))
        assert [os.path.basename(r) for r in removed] == ["chroma.bak.1000000001"]
        assert (tmp_path / "chroma.bak.1000000002").is_dir()
        assert (tmp_path / "chroma.bak.before-upgrade").is_dir()

    def test_keep_more_than_exist_removes_nothing(self, tmp_path):
        store = self._mk(tmp_path, "1", "2")
        assert prune_old_backups(store, 5) == []
        assert len(list(tmp_path.glob("chroma.bak.*"))) == 2


class TestIsBackendUp:
    def test_false_on_closed_port(self):
        assert is_backend_up("127.0.0.1", 1) is False

    def test_true_on_open_socket(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            assert is_backend_up("127.0.0.1", port) is True
        finally:
            srv.close()


class TestAtomicWriteDurability:
    def test_content_still_correct_after_fsync(self, tmp_path):
        # fsync is internal; just assert the durable write still produces the file
        # (and that a follow-up overwrite works) so the added flush/fsync can't
        # silently break the happy path.
        p = tmp_path / "d.txt"
        atomic_write(str(p), "first")
        atomic_write(str(p), "second")
        assert p.read_text(encoding="utf-8") == "second"
        assert not (tmp_path / "d.txt.tmp").exists()


class TestSingleWriterLock:
    def test_acquire_writes_pid_and_blocks_second(self, tmp_path):
        store = str(tmp_path / "chroma")
        fh = acquire_single_writer_lock(store, retry_seconds=0)
        try:
            lock = tmp_path / "chroma" / WRITER_LOCKFILE
            assert lock.read_text(encoding="utf-8") == str(os.getpid())
            # a second acquire is refused while the first handle holds the lock
            with pytest.raises(SingleWriterLockError):
                acquire_single_writer_lock(store, retry_seconds=0)
            # the loser must NOT have truncated the winner's pid out of the file
            assert lock.read_text(encoding="utf-8") == str(os.getpid())
        finally:
            fh.close()

    def test_releases_on_close_so_it_is_reacquirable(self, tmp_path):
        store = str(tmp_path / "chroma")
        fh = acquire_single_writer_lock(store, retry_seconds=0)
        fh.close()                       # closing the handle frees the OS lock
        fh2 = acquire_single_writer_lock(store, retry_seconds=0)
        fh2.close()

    def test_creates_missing_store_dir(self, tmp_path):
        store = str(tmp_path / "deeper" / "chroma")
        fh = acquire_single_writer_lock(store, retry_seconds=0)
        try:
            assert os.path.isdir(store)
        finally:
            fh.close()


class _FakeCollection:
    def __init__(self, metadata):
        self.metadata = metadata
        self.added = []          # one dict of kwargs per add() call

    def add(self, **kw):
        self.added.append(kw)


class _FakeClient:
    """Minimal stand-in for a chromadb client (no chromadb dependency in tests)."""

    def __init__(self, max_bs=2):
        self._max_bs = max_bs
        self.deleted = []
        self.created = None

    def delete_collection(self, name):
        self.deleted.append(name)

    def create_collection(self, name, metadata=None):
        self.created = _FakeCollection(metadata)
        return self.created

    def get_max_batch_size(self):
        return self._max_bs


class TestRecreateCollectionCosine:
    def test_batches_when_over_max_and_preserves_order(self):
        client = _FakeClient(max_bs=2)
        ids = ["a", "b", "c", "d", "e"]
        embs = [[0.1], [0.2], [0.3], [0.4], [0.5]]
        metas = [{"i": i} for i in range(5)]
        col = recreate_collection_cosine(client, "mem0", ids, embs, metas)
        assert client.deleted == ["mem0"]
        assert col.metadata == {"hnsw:space": "cosine"}
        assert len(col.added) == 3                       # ceil(5 / 2)
        assert [i for kw in col.added for i in kw["ids"]] == ids
        assert [e for kw in col.added for e in kw["embeddings"]] == embs
        assert [m for kw in col.added for m in kw["metadatas"]] == metas
        assert all("documents" not in kw for kw in col.added)

    def test_single_batch_when_under_max(self):
        client = _FakeClient(max_bs=100)
        col = recreate_collection_cosine(
            client, "c", ["a", "b"], [[1.0], [2.0]], [{}, {}], documents=["d1", "d2"])
        assert len(col.added) == 1
        assert col.added[0]["documents"] == ["d1", "d2"]

    def test_falls_back_when_max_batch_unavailable(self):
        class _NoMaxClient:                      # older client w/o get_max_batch_size
            def __init__(self):
                self.created = None

            def delete_collection(self, name):
                pass

            def create_collection(self, name, metadata=None):
                self.created = _FakeCollection(metadata)
                return self.created

        client = _NoMaxClient()
        col = recreate_collection_cosine(client, "c", ["a"], [[1.0]], [{}])
        assert len(col.added) == 1
        assert col.added[0]["ids"] == ["a"]


class TestStatus:
    """Lifecycle status: the sidecar layer that lets recall answer with current
    truth while the superseded trail stays stored."""

    @pytest.mark.parametrize("raw,want", [
        ("", ""), (None, ""), ("  ", ""),
        ("active", "active"), ("SUPERSEDED", "superseded"),
        (" #Retired ", "retired"),
    ])
    def test_normalize_accepts(self, raw, want):
        assert normalize_status(raw) == want

    @pytest.mark.parametrize("raw", ["stale", "deleted", "archived", "1"])
    def test_normalize_rejects_unknown(self, raw):
        assert normalize_status(raw) is None

    def test_vocabulary_and_default_scope(self):
        assert MEMORY_STATUSES == ("active", "superseded", "retired")
        assert DEFAULT_SEARCH_STATUSES == ("active",)

    def test_absent_entry_reads_as_active(self):
        # the whole pre-existing store must read as current with no migration
        assert status_of({}, "any-id") == "active"
        assert status_of({"other": "retired"}, "any-id") == "active"
        assert is_visible({}, "any-id") is True

    def test_non_active_is_hidden_by_default(self):
        smap = {"a": "superseded", "b": "retired"}
        assert is_visible(smap, "a") is False
        assert is_visible(smap, "b") is False
        assert is_visible(smap, "a", MEMORY_STATUSES) is True


class TestSupersede:
    def test_marks_old_and_records_relation(self):
        meta = load_meta("/nonexistent-on-purpose.json")
        changed = record_supersede(meta, "new1", ["old1", "old2"], "shipped")
        assert sorted(changed) == ["old1", "old2"]
        assert meta["status"] == {"old1": "superseded", "old2": "superseded"}
        assert meta["supersedes"]["new1"]["replaces"] == ["old1", "old2"]
        assert meta["supersedes"]["new1"]["reason"] == "shipped"
        # the replacement itself stays visible
        assert status_of(meta["status"], "new1") == "active"

    def test_is_idempotent_and_merges(self):
        meta = load_meta("/nonexistent-on-purpose.json")
        record_supersede(meta, "new1", ["old1"])
        again = record_supersede(meta, "new1", ["old1", "old2"])
        assert again == ["old2"]                      # old1 skipped, honestly reported
        assert meta["supersedes"]["new1"]["replaces"] == ["old1", "old2"]

    def test_ignores_self_and_empties(self):
        meta = load_meta("/nonexistent-on-purpose.json")
        assert record_supersede(meta, "new1", ["new1", "", None]) == []
        assert meta["status"] == {}
        assert "new1" not in meta["supersedes"]

    def test_tolerates_hand_edited_list_shape(self):
        meta = load_meta("/nonexistent-on-purpose.json")
        meta["supersedes"]["new1"] = ["old0"]          # older/hand-written shape
        record_supersede(meta, "new1", ["old1"])
        assert meta["supersedes"]["new1"]["replaces"] == ["old0", "old1"]

    def test_reason_is_not_clobbered_by_a_later_blank(self):
        meta = load_meta("/nonexistent-on-purpose.json")
        record_supersede(meta, "new1", ["old1"], "first reason")
        record_supersede(meta, "new1", ["old2"], "")
        assert meta["supersedes"]["new1"]["reason"] == "first reason"


class TestForgetSupersede:
    """Deleting a memory must leave no trace in status/supersedes, or the sidecar
    grows stale entries and pages render 'SUPERSEDED by <dead id>'."""

    def _meta(self):
        return load_meta("/nonexistent-on-purpose.json")

    def test_clears_own_status(self):
        meta = self._meta()
        record_supersede(meta, "new1", ["old1"])
        forget_supersede(meta, "old1")
        assert meta["status"] == {}
        assert "new1" not in meta["supersedes"]     # relation had only that target

    def test_keeps_relation_when_other_targets_remain(self):
        meta = self._meta()
        record_supersede(meta, "new1", ["old1", "old2"])
        forget_supersede(meta, "old1")
        assert meta["supersedes"]["new1"]["replaces"] == ["old2"]
        assert meta["status"] == {"old2": "superseded"}

    def test_deleting_the_replacement_drops_the_relation(self):
        meta = self._meta()
        record_supersede(meta, "new1", ["old1"])
        forget_supersede(meta, "new1")
        assert "new1" not in meta["supersedes"]
        # the old one keeps its status: it is still genuinely outdated
        assert meta["status"]["old1"] == "superseded"

    def test_is_safe_on_unknown_id(self):
        meta = self._meta()
        record_supersede(meta, "new1", ["old1"])
        forget_supersede(meta, "never-seen")
        assert meta["status"] == {"old1": "superseded"}
        assert meta["supersedes"]["new1"]["replaces"] == ["old1"]

    def test_tolerates_hand_edited_list_shape(self):
        meta = self._meta()
        meta["supersedes"]["new1"] = ["old1", "old2"]
        forget_supersede(meta, "old1")
        assert meta["supersedes"]["new1"] == ["old2"]
