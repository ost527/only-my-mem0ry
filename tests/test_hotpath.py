"""Per-call cost, cold start and default answer size, without giving up freshness,
durability of usage stats or compatibility (real server, temp store)."""
import json
import os
import re

import pytest

from mem0_recall import LexicalIndex
from mem0_text import analyze_query, doc_tokens


def _id(out):
    m = re.search(r"id: ([0-9a-fA-F-]{36})", out)
    assert m, out
    return m.group(1)


FILLER = [f"filler {i}: the orbit-ui team reviews dashboard colours, fonts and spacing "
          f"every sprint {i}" for i in range(22)]


def _seed(srv, uid):
    for t in FILLER:
        srv.add_memory(t, user_id=uid, tags="filler")


def test_lexical_index_append_equals_rebuild():
    docs = [doc_tokens(t) for t in ("alpha beta beta", "beta gamma", "캐시 설정 배포 beta")]
    asked = analyze_query("beta 배포")["concepts"]
    a = LexicalIndex(docs[:2])
    before = a.score(asked)[0]                           # (keeps the lengths it has seen)
    a.add(docs[2])
    b = LexicalIndex(docs)
    assert a.postings == b.postings and a.dl == b.dl and a.avgdl == b.avgdl and a.N == b.N
    assert a.score(asked)[:2] == b.score(asked)[:2] and a.score(asked)[0][0] != before[0]


# ---- shared read copy of the sidecar ---------------------------------------------

def test_meta_view_is_shared_and_reloads_after_an_outside_write(srv):
    srv.add_memory("hp-meta note so the sidecar exists", user_id="hp_meta", tags="hp-meta")
    with srv._store_lock:
        v1 = srv._meta_view()
        assert srv._meta_view() is v1                     # no re-parse per call
    data = json.load(open(srv.META_PATH, encoding="utf-8"))
    data["tags"]["outside-edit"] = ["from-another-tool"]
    srv.atomic_write(srv.META_PATH, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    with srv._store_lock:
        v2 = srv._meta_view()
    assert v2 is not v1 and v2["tags"]["outside-edit"] == ["from-another-tool"]


def test_usage_stats_are_deferred_but_never_lost(srv, monkeypatch):
    uid = "hp_stats"
    _seed(srv, uid)
    mid = _id(srv.add_memory("hp-svc keeps its job queue in NATS JetStream", user_id=uid,
                             tags="hp-svc"))
    monkeypatch.setattr(srv, "_ACCESS_FLUSH_S", 3600.0)      # no background flush here
    with srv._store_lock:
        srv._flush_access_locked()
    def on_disk():
        with open(srv.META_PATH, encoding="utf-8") as f:
            return json.load(f)["access"].get(mid, {}).get("count", 0)
    before = on_disk()
    for _ in range(3):
        assert mid in srv.search_memories("hp-svc job queue NATS", user_id=uid)
    try:
        assert on_disk() == before                         # not rewritten per search
        assert srv._meta_state["dirty"]
        # a writer in between: its save carries the pending bumps, no double count
        srv.tag_memory(mid, "hp-svc,queue")
        assert on_disk() == before + 3
        srv.search_memories("hp-svc job queue NATS", user_id=uid)
        srv._flush_access_now()                            # shutdown path
        assert on_disk() == before + 4
        assert json.load(open(srv.META_PATH, encoding="utf-8"))["tags"][mid] == ["hp-svc",
                                                                                 "queue"]
    finally:
        if srv._flush_timer is not None:
            srv._flush_timer.cancel()
            srv._flush_timer = None


# ---- incremental corpus updates ---------------------------------------------------

def test_new_memory_is_appended_and_found_at_once_delete_rebuilds(srv):
    uid = "hp_append"
    _seed(srv, uid)
    srv.search_memories("orbit-ui fonts", user_id=uid)
    c1 = srv._corpus_cache[uid]
    mid = _id(srv.add_memory("hp-app exports invoices to /srv/hp-app/out/invoices.csv nightly",
                             user_id=uid, tags="hp-app"))
    assert srv._corpus_cache[uid] is c1 and mid in c1.pos          # appended, not rebuilt
    assert mid in srv.search_memories("hp-app invoices export", user_id=uid)
    appended = srv.search_memories("hp-app invoices export", user_id=uid)
    srv._corpus_cache.pop(uid)                                      # force a full rebuild
    assert srv.search_memories("hp-app invoices export", user_id=uid) == appended
    srv.delete_memory(mid)
    assert mid not in srv.search_memories("hp-app invoices export", user_id=uid)
    assert srv._corpus_cache[uid] is not c1


def test_append_refuses_out_of_order_memories(srv):
    uid = "hp_order"
    _seed(srv, uid)
    srv.search_memories("orbit-ui fonts", user_id=uid)
    out = srv._results(srv.m.add("hp-old note written long ago", user_id=uid, infer=False,
                                 metadata={"created_at": "2020-01-01T00:00:00+00:00"}))
    with srv._store_lock:
        srv._store_added(uid, [out[0]["id"]])
    assert uid not in srv._corpus_cache                 # would break the order -> rebuild
    with srv._store_lock:
        assert out[0]["id"] in srv._corpus(uid).pos


def test_status_and_validity_changes_apply_immediately(srv):
    uid = "hp_vis"
    _seed(srv, uid)
    mid = _id(srv.add_memory("hp-vis gateway runs on port 7777", user_id=uid, tags="hp-vis"))
    q = "hp-vis gateway port"
    assert mid in srv.search_memories(q, user_id=uid)
    srv.set_status(mid, "retired")
    assert mid not in srv.search_memories(q, user_id=uid)
    srv.set_status(mid, "")
    assert mid in srv.search_memories(q, user_id=uid)
    srv.set_validity(mid, "2020-01-01", "2020-06-01")
    assert mid not in srv.search_memories(q, user_id=uid)
    assert mid in srv.search_memories(q, user_id=uid, as_of="2020-03-01")


# ---- default answer size ----------------------------------------------------------

LONG = ("hp-doc runbook. " + " ".join(f"Step {i}: check the hp-doc worker pool and the queue "
                                       f"depth before scaling, then note the result." for i in range(60))
        + " The hp-doc rollback switch is FLAG_HPDOC_ROLLBACK=1 in deploy/hp-doc.env.")


def test_search_answer_is_budgeted_with_markers_and_full_text_restores(srv, monkeypatch):
    from mem0_budget import estimate_tokens
    uid = "hp_budget"
    _seed(srv, uid)
    mid = _id(srv.add_memory(LONG, user_id=uid, tags="hp-doc"))
    monkeypatch.setattr(srv, "_SEARCH_BUDGET", 300)
    out = srv.search_memories("hp-doc rollback switch", user_id=uid)
    assert f"[id: {mid}]" in out and f'get_memories("{mid}")' in out
    assert "FLAG_HPDOC_ROLLBACK" in out                              # key sentence kept
    assert estimate_tokens(out) < estimate_tokens(LONG)
    assert LONG in srv.search_memories("hp-doc rollback switch", user_id=uid, full_text=True)
    monkeypatch.setattr(srv, "_SEARCH_BUDGET", 0)                    # pre-budget behaviour
    assert LONG in srv.search_memories("hp-doc rollback switch", user_id=uid)


def test_text_tools_keep_their_wrapped_schema_by_default(srv):
    """Open sessions cache outputSchema from tools/list: the default must keep the
    wrapped {"result": text} form the previous versions declared."""
    import asyncio
    from fastmcp import Client

    async def go():
        async with Client(srv.mcp) as c:
            tools = {t.name: t for t in await c.list_tools()}
            assert tools["search_memories"].outputSchema.get("x-fastmcp-wrap-result")
            assert tools["recall_context"].outputSchema["required"][0] == "query"
            r = await c.call_tool("search_memories", {"query": "anything", "user_id": "hp_none"})
            assert r.structured_content == {"result": r.content[0].text}
            r2 = await c.call_tool("recall_context", {"query": "anything", "user_id": "hp_none"})
            assert r2.structured_content is not None and "items" in r2.structured_content
    asyncio.run(go())


def test_text_only_answers_are_an_explicit_opt_in(tmp_path):
    """MEM0_WRAP_TEXT_RESULTS=0: text tools declare no outputSchema and answer with
    text only; structured tools are unchanged (fresh process, temp store)."""
    import subprocess
    import sys
    for mod in ("fastmcp", "mem0", "sentence_transformers"):
        pytest.importorskip(mod)
    server_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server")
    code = (
        "import asyncio, json, sys\n"
        f"sys.path.insert(0, {server_dir!r})\n"
        "import mem0_mcp_server as srv\n"
        "from fastmcp import Client\n"
        "async def go():\n"
        "    async with Client(srv.mcp) as c:\n"
        "        t = {x.name: x for x in await c.list_tools()}\n"
        "        r = await c.call_tool('search_memories', {'query': 'x'})\n"
        "        r2 = await c.call_tool('recall_context', {'query': 'x'})\n"
        "        print(json.dumps([t['search_memories'].outputSchema is None, r.structured_content is None,\n"
        "                          t['recall_context'].outputSchema is not None, r2.structured_content is not None]))\n"
        "asyncio.run(go())\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEM0_", "FASTMCP_"))}
    env.update({"MEM0_WRAP_TEXT_RESULTS": "0", "MEM0_CHROMA_PATH": str(tmp_path / "chroma"),
                "MEM0_DIR": str(tmp_path / "m0"), "HF_HUB_OFFLINE": "1", "MEM0_TELEMETRY": "False",
                "MEM0_IDLE_TIMEOUT": "0"})
    os.makedirs(env["MEM0_DIR"])
    p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                       timeout=300)
    assert p.returncode == 0, p.stderr[-1500:]
    assert json.loads(p.stdout.strip().splitlines()[-1]) == [True, True, True, True]


# ---- on-disk index cache ----------------------------------------------------------

def test_index_cache_roundtrip_corruption_and_code_change(srv, tmp_path, monkeypatch):
    uid = srv.DEFAULT_USER
    srv.add_memory("hp-cache note about the nightly export window 02:00", user_id=uid)
    path = tmp_path / "cache" / "recall-index-v1.json"
    monkeypatch.setattr(srv, "_INDEX_CACHE_PATH", str(path))
    monkeypatch.setattr(srv, "_INDEX_CACHE_ON", True)
    with srv._store_lock:
        c = srv._corpus(uid)
    srv._save_index_cache(c)
    assert path.exists() and (os.stat(path).st_mode & 0o777) == 0o600
    want = {h: list(srv._doc_cache[h][0]) for h in c.hashes}
    srv._doc_cache.clear()
    with srv._store_lock:
        assert srv._load_index_cache() >= len(set(c.hashes))
    assert {h: list(srv._doc_cache[h][0]) for h in c.hashes} == want
    srv._doc_cache.clear()
    path.write_text("{not json", encoding="utf-8")
    with srv._store_lock:
        assert srv._load_index_cache() == 0                    # ignored, never raises
    path.write_text(json.dumps({"fp": "other-code", "docs": {}}), encoding="utf-8")
    with srv._store_lock:
        assert srv._load_index_cache() == 0                    # tokenizer changed -> rebuild


# ---- start-up helpers (stdlib) ----------------------------------------------------

def _fake_model(root, repo="org/model", files=("config.json", "model.safetensors",
                                                 "tokenizer.json")):
    base = root / ("models--" + repo.replace("/", "--"))
    snap = base / "snapshots" / "abc123"
    snap.mkdir(parents=True)
    (base / "refs").mkdir()
    (base / "refs" / "main").write_text("abc123")
    for f in files:
        (snap / f).write_text("x")
    return repo


def test_model_cached_requires_ref_config_weights_and_tokenizer(tmp_path):
    from mem0_startup import model_cached
    good = _fake_model(tmp_path / "a")
    assert model_cached(good, str(tmp_path / "a"))
    bad = _fake_model(tmp_path / "b", files=("config.json", "tokenizer.json"))
    assert not model_cached(bad, str(tmp_path / "b"))
    assert not model_cached("org/absent", str(tmp_path / "a"))
    assert model_cached(str(tmp_path), str(tmp_path / "a"))       # a local model directory


@pytest.mark.parametrize("env,expect", [
    ({"HF_HUB_OFFLINE": "0"}, "explicit"),
    ({"MEM0_AUTO_OFFLINE": "0"}, "explicit"),
    ({}, "auto"),
])
def test_offline_default_respects_operator_choice(tmp_path, monkeypatch, env, expect):
    import mem0_startup
    for k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "MEM0_AUTO_OFFLINE"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    repo = _fake_model(tmp_path)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    assert mem0_startup.offline_default(repo) == expect
    if expect == "auto":
        assert os.environ["HF_HUB_OFFLINE"] == os.environ["TRANSFORMERS_OFFLINE"] == "1"
        # models load from local files only at runtime (AGENTS.md): nothing in the
        # process switches back online; a cache that does not load stops the start
        assert not hasattr(mem0_startup, "back_online")


def test_cache_repair_hint_is_a_separate_explicit_download(tmp_path, monkeypatch):
    import ast
    import shlex
    import sys
    import mem0_startup
    cache = tmp_path / "hub cache's"        # the command must survive spaces and quotes
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    msg = mem0_startup.cache_repair_hint("org/model", OSError("config.json is not valid JSON"))
    assert "org/model" in msg and str(cache) in msg and "config.json is not valid JSON" in msg
    # one shell command that re-downloads into THIS process's cache (a shell may use another)
    argv = shlex.split(next(ln for ln in msg.splitlines() if "snapshot_download" in ln))
    assert argv[:2] == [sys.executable, "-c"] and len(argv) == 3
    call = ast.parse(argv[2]).body[-1].value
    assert call.func.id == "snapshot_download" and [a.value for a in call.args] == ["org/model"]
    assert {k.arg: k.value.value for k in call.keywords} == {"cache_dir": str(cache),
                                                              "force_download": True}
    local = mem0_startup.cache_repair_hint(str(tmp_path), OSError("bad weights"))
    assert "snapshot_download" not in local and str(tmp_path) in local and "bad weights" in local


def test_offline_default_stays_online_when_not_cached(tmp_path, monkeypatch):
    import mem0_startup
    for k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "MEM0_AUTO_OFFLINE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    assert mem0_startup.offline_default("org/not-downloaded") == "online"
    assert "HF_HUB_OFFLINE" not in os.environ


def test_budget_scope_both_bounds_the_structured_payload(srv):
    uid = "hp_both"
    for i in range(8):
        srv.add_memory(f"hp-both deploy note {i}: " + " ".join(
            f"the hp-both rollout step {j} checks the deploy queue and the cache TTL" for j in range(12)),
            user_id=uid, tags="hp-both")
    for budget in (500, 900):
        d = srv._recall_context_impl("hp-both deploy queue cache TTL", user_id=uid,
                                     token_budget=budget, budget_scope="both", record_access=False)
        assert d["budget"]["structured_estimate"] <= budget, d["budget"]
        assert d["budget"]["used_estimate"] <= budget
        assert d["items"] or d["budget"].get("too_small")
    tiny = srv._recall_context_impl("hp-both deploy queue cache TTL", user_id=uid, token_budget=120,
                                    budget_scope="both", record_access=False)
    assert tiny["budget"].get("too_small") and tiny["omitted"]["count"] >= 1


def test_damaged_cached_model_stops_offline_with_repair_hint(tmp_path):
    """A cache that looks complete but does not load must not be trusted blindly, nor
    repaired at runtime (models load from local files only, AGENTS.md): start-up fails
    loudly with the separate repair command instead of serving without an embedder,
    and nothing is requested from the Hub (here a local endpoint counting connections)."""
    import socket
    import subprocess
    import sys
    import threading
    for mod in ("fastmcp", "mem0", "sentence_transformers"):
        pytest.importorskip(mod)
    repo = _fake_model(tmp_path / "hub", repo="org/damaged-model",
                       files=("config.json", "model.safetensors", "tokenizer.json", "modules.json"))
    server = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server",
                          "mem0_mcp_server.py")
    hub, hits, done = socket.create_server(("127.0.0.1", 0)), [], threading.Event()
    hub.settimeout(0.2)

    def count_connections():
        while not done.is_set():
            try:
                conn, _ = hub.accept()
            except OSError:              # accept timeout: look at `done` again
                continue
            hits.append(1)
            conn.close()
    counter = threading.Thread(target=count_connections, daemon=True)
    counter.start()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MEM0_", "HF_", "TRANSFORMERS_"))}
    env.update({"HF_HUB_CACHE": str(tmp_path / "hub"),
                "HF_ENDPOINT": "http://127.0.0.1:%d" % hub.getsockname()[1],
                "MEM0_EMBEDDER_MODEL": repo, "MEM0_CHROMA_PATH": str(tmp_path / "chroma"),
                "MEM0_DIR": str(tmp_path / "m0"), "MEM0_MCP_TRANSPORT": "http",
                "MEM0_MCP_PORT": "9", "MEM0_IDLE_TIMEOUT": "0"})
    os.makedirs(env["MEM0_DIR"])
    try:
        p = subprocess.run([sys.executable, server], env=env, capture_output=True, text=True,
                           timeout=300)
    finally:
        done.set()
        counter.join(5)
        hub.close()
    out = p.stderr + p.stdout
    assert p.returncode != 0
    assert not hits, f"{len(hits)} connection(s) to the Hub endpoint"
    assert "does not load from local files" in out and "retrying online" not in out, out[-2000:]
    assert (f'snapshot_download("{repo}", cache_dir="{tmp_path / "hub"}", force_download=True)'
            in out)


def test_only_a_model_that_does_not_load_gets_the_repair_hint():
    from mem0_startup import embedder_failed

    def failed(module, code):
        with pytest.raises(Exception) as e:
            exec(compile(code, module, "exec"), {"__name__": module})
        return embedder_failed(e.value)
    build = "def create():\n    raise {}('x')\ncreate()"
    assert failed("mem0.embeddings.huggingface", build.format("OSError"))
    # a damaged tokenizer that falls back to a missing package is still the model
    assert failed("mem0.embeddings.huggingface", build.format("ImportError"))
    # the library itself does not import; the vector store or the history DB does not open
    assert not failed("mem0.embeddings.huggingface", "raise ImportError('x')")
    assert not failed("mem0.vector_stores.chroma", build.format("OSError"))
    assert not failed("mem0.memory.storage", build.format("ValueError"))


@pytest.mark.parametrize("broken,error", [
    ("vector_store", "file is not a database"),
    ("history", "file is not a database"),
    ("model_library", "no such backend"),
])
def test_other_startup_failures_keep_their_own_error(tmp_path, broken, error):
    """Memory.from_config opens the vector store and the history DB too. When one of them
    fails the model is fine: the start stops with that error, does not send the user to
    download the model again and asks the Hub (here a local endpoint) for nothing."""
    import socket
    import subprocess
    import sys
    for mod in ("fastmcp", "mem0", "chromadb"):
        pytest.importorskip(mod)
    repo = _fake_model(tmp_path / "hub")
    for d in ("chroma", "m0", "lib"):
        (tmp_path / d).mkdir()
    # stands in for the model library: loads without weights, or does not import
    (tmp_path / "lib" / "sentence_transformers.py").write_text(
        f"raise ImportError({error!r})\n" if broken == "model_library" else
        "class SentenceTransformer:\n    def __init__(self, *a, **kw):\n        pass\n")
    damaged = {"vector_store": tmp_path / "chroma" / "chroma.sqlite3",
               "history": tmp_path / "mem0_history.db"}.get(broken)
    if damaged:
        damaged.write_bytes(b"x" * 4096)
    server = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server",
                          "mem0_mcp_server.py")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MEM0_", "HF_", "TRANSFORMERS_"))}
    with socket.create_server(("127.0.0.1", 0)) as hub:
        env.update({"HF_HUB_CACHE": str(tmp_path / "hub"),
                    "HF_ENDPOINT": "http://127.0.0.1:%d" % hub.getsockname()[1],
                    "PYTHONPATH": os.pathsep.join(filter(None, (str(tmp_path / "lib"),
                                                                env.get("PYTHONPATH")))),
                    "MEM0_EMBEDDER_MODEL": repo, "MEM0_CHROMA_PATH": str(tmp_path / "chroma"),
                    "MEM0_DIR": str(tmp_path / "m0"), "MEM0_MCP_TRANSPORT": "http",
                    "MEM0_MCP_PORT": "9", "MEM0_IDLE_TIMEOUT": "0"})
        p = subprocess.run([sys.executable, server], env=env, capture_output=True, text=True,
                           timeout=300)
        hub.setblocking(False)
        with pytest.raises(BlockingIOError):       # nobody has connected
            hub.accept()
    out = p.stderr + p.stdout
    assert p.returncode != 0 and error in out, out[-2000:]
    assert "snapshot_download" not in out and "retrying online" not in out, out[-2000:]
