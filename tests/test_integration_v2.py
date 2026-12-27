"""Integration tests for recall v2 on the real server and a throwaway store
(see conftest.py). Each test owns its user_id; project names are unique per
test because projects.json is shared by the session."""
import re
import json
import datetime

import pytest

FILLERS = [
    "orbit-ui dashboard uses a dark color theme with Inter font",
    "atlas-api rate limits clients to 600 requests per minute",
    "quill-docs builds the static site with mkdocs on every merge",
    "sonar-alerts pages the on-call through the paging app",
    "mesa-etl loads parquet files into duckdb every night",
    "kite-mobile ships the iOS build through TestFlight",
    "delta-sync mirrors the shared drive to the NAS hourly",
    "ember-chat stores messages in SQLite with WAL enabled",
    "fjord-search indexes product pages with a trigram analyzer",
    "glint-analytics keeps raw events for 90 days",
    "orbit-ui 화면은 다크 테마와 Inter 폰트를 쓴다",
    "atlas-api 배포는 매주 화요일 오전에 한다",
    "quill-docs 문서 사이트는 merge마다 새로 빌드한다",
    "sonar-alerts 알림은 당번에게 전화로 간다",
    "mesa-etl 야간 작업은 duckdb로 데이터를 적재한다",
    "kite-mobile 앱은 TestFlight로 배포한다",
    "delta-sync 는 공유 드라이브를 한 시간마다 미러링한다",
    "ember-chat 메시지는 SQLite에 저장한다",
    "fjord-search 검색 인덱스는 trigram 분석기를 쓴다",
    "glint-analytics 원본 이벤트는 90일 보관한다",
    "harbor-metrics exports Prometheus metrics on /metrics",
    "pixel-cast encodes video with ffmpeg presets",
    "the office plant gets watered on Mondays",
    "team lunch is usually on Friday",
]


def _id(out):
    m = re.search(r"id: ([0-9a-fA-F-]{36})", out)
    assert m, out
    return m.group(1)


def _seed(srv, uid, n=len(FILLERS)):
    for t in FILLERS[:n]:
        srv.add_memory(t, user_id=uid, tags="filler-proj")


def _ids(res):
    return [it["id"] for it in res.structured_content["items"]]


# ---- 2. scoped bilingual search --------------------------------------------------

def test_alias_scope_finds_old_tag_across_languages(srv, monkeypatch):
    uid = "v2_alias"
    _seed(srv, uid)
    old = _id(srv.add_memory("zeta-mcp embedder benchmark: multilingual-e5-small beat MiniLM "
                             "on the bilingual recall set", user_id=uid, tags="zeta-mcp",
                             mem_type="event"))
    other = _id(srv.add_memory("omega-cloud embedder comparison: bge-m3 beat "
                               "text-embedding-3-small", user_id=uid, tags="omega-cloud"))
    q = "zeta-recall에서 임베딩 모델은 어떤 걸 비교했지?"
    # before the alias exists the current name alone cannot reach the old tag
    assert old not in srv.search_memories(q, user_id=uid, tags="zeta-recall")
    srv.project_aliases("zeta-recall", "zeta-mcp")
    r = srv.recall_context(q, project="zeta-recall", user_id=uid)
    assert _ids(r)[:1] == [old] and other not in _ids(r)
    assert old in srv.search_memories(q, user_id=uid, tags="zeta-recall")
    # instant rollback switch: the legacy pipeline keeps the old semantics
    monkeypatch.setattr(srv, "_PIPELINE", "legacy")
    assert old not in srv.search_memories(q, user_id=uid, tags="zeta-recall")


def test_unscoped_query_naming_a_configured_project_is_scoped(srv):
    uid = "v2_implicit"
    _seed(srv, uid)
    mine = _id(srv.add_memory("kappa-old backend listens on 127.0.0.1:8899", user_id=uid,
                              tags="kappa-old"))
    theirs = _id(srv.add_memory("lambda-cloud backend listens on port 9443", user_id=uid,
                                tags="lambda-cloud"))
    srv.project_aliases("kappa-new", "kappa-old")
    r = srv.recall_context("kappa-new 백엔드 포트", user_id=uid)
    assert _ids(r)[:1] == [mine] and theirs not in _ids(r)
    assert r.structured_content["scope"].get("implicit") is True


def test_without_an_answer_only_the_closest_are_shown_as_weak(srv):
    uid = "v2_noans"
    _seed(srv, uid)
    srv.add_memory("mu-shop checkout uses PostgreSQL 15", user_id=uid, tags="mu-shop")
    r = srv.recall_context("mu-shop CDN은 어디 걸 쓰지?", project="mu-shop", user_id=uid)
    data, text = r.structured_content, r.content[0].text
    assert data["no_answer"] is True and 1 <= len(data["items"]) <= 3
    assert {it["match"] for it in data["items"]} == {"weak"}
    assert text.startswith("🧠 No strong match") and text.count("(weak match") == len(data["items"])
    # legacy search pads to SEARCH_TOPK; v2 search shows at most three, all marked
    out = srv.search_memories("what is the office wifi password", user_id=uid)
    assert out.startswith("🔍 No strong match")
    assert 1 <= out.count("[id: ") == out.count("(weak match)") <= 3


@pytest.mark.parametrize("query", ["우리 VPN 만료일은?", "deployment decisions"])
def test_an_empty_store_still_says_not_stored(srv, query):
    r = srv.recall_context(query, user_id="v2_empty_store")
    assert r.structured_content["no_answer"] is True and _ids(r) == []
    assert r.content[0].text == (
        f"🧠 No relevant memory for '{query}' (0 checked, none cleared the relevance bar). "
        "Say it is not stored rather than guessing.")
    assert srv.search_memories(query, user_id="v2_empty_store") == "🔍 No results."


def test_weak_matches_are_labelled_and_never_claim_an_answer(srv, monkeypatch):
    uid = "v2_weak"
    _seed(srv, uid)
    mid = _id(srv.add_memory("chi-svc nightly export goes to the reporting bucket",
                             user_id=uid, tags="chi-svc"))
    q = "chi-svc nightly export"
    strong = srv.recall_context(q, project="chi-svc", user_id=uid).structured_content
    assert strong["no_answer"] is False and strong["items"][0]["match"] == "strong"
    # make the strict bar unreachable: the same memory may only come back as a WEAK match
    monkeypatch.setattr(srv.recall, "COV_GATE", 9.0)
    monkeypatch.setattr(srv.recall, "F_GATE", 9.0)
    monkeypatch.setattr(srv.recall, "Z_GATE", 99.0)
    monkeypatch.setattr(srv.recall, "Z_DENSE_ONLY", 99.0)
    r = srv.recall_context(q, project="chi-svc", user_id=uid)
    data = r.structured_content
    assert data["no_answer"] is True
    assert [it["id"] for it in data["items"]] == [mid] and data["items"][0]["match"] == "weak"
    assert r.content[0].text.startswith("🧠 No strong match") and "(weak match)" in r.content[0].text


def test_search_memories_v2_keeps_text_format(srv):
    uid = "v2_format"
    _seed(srv, uid)
    mid = _id(srv.add_memory("nu-app crashes when CACHE_TTL is 0", user_id=uid, tags="nu-app",
                             mem_type="error"))
    out = srv.search_memories("CACHE_TTL", user_id=uid)
    assert out.startswith("🔍 Results for 'CACHE_TTL'")
    assert f"1. [id: {mid}] [error] nu-app crashes" in out and "#nu-app" in out


def test_recall_keeps_conflicting_expirations(srv):
    uid = "v2_conflicting_expirations"
    text = ("The gateway login session for enterprise accounts expires after {} minutes of "
            "inactivity and requires fresh authentication before accessing protected resources.")
    ids = {_id(srv.add_memory(text.format(n), user_id=uid, valid_from="2020-01-01"))
           for n in (30, 60)}
    query = "gateway login session inactivity"
    assert len(ids) == 2
    for view in ({}, {"as_of": "2021-01-01"}):
        found = srv.search_memories(query, user_id=uid, **view)
        recalled = srv.recall_context(query, user_id=uid, **view)
        assert all(f"[id: {mid}]" in found for mid in ids)
        assert set(_ids(recalled)) == ids
    active = srv.search_memories(query, user_id=uid, status="active")
    assert all(f"[id: {mid}]" in active for mid in ids)


def test_reranker_off_by_default_and_safe_fallback(srv, monkeypatch):
    from mem0_rerank import Reranker
    uid = "v2_rerank"
    _seed(srv, uid)
    srv.add_memory("xi-tool backup runs at 02:00", user_id=uid, tags="xi-tool")
    srv.add_memory("xi-tool backup copies go to the NAS and are kept 30 days", user_id=uid,
                   tags="xi-tool")
    r = srv.recall_context("xi-tool 백업 시간", project="xi-tool", user_id=uid)
    assert "reranker" not in r.structured_content            # off unless configured
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    broken = Reranker(model="no-such-org/no-such-reranker")
    monkeypatch.setattr(srv, "_reranker", broken)
    r2 = srv.recall_context("xi-tool 백업 시간", project="xi-tool", user_id=uid, rerank="on")
    info = r2.structured_content["reranker"]
    assert len(_ids(r)) >= 2
    assert info["applied"] is False and info["state"] == "failed"
    assert info["reason"].startswith("fallback")
    assert _ids(r2) == _ids(r)                                # light ranking kept


# ---- 3. budget, structured output, get_memories ---------------------------------

LONG = (" ".join(f"Sentence {i} talks about the omicron-svc build cache layout and nothing "
                 f"else of interest." for i in range(30))
        + " The omicron-svc deploy key lives at ~/.ssh/omicron_deploy and rotates yearly.")


def test_budget_truncates_and_reports(srv):
    from mem0_budget import estimate_tokens
    from jsonschema import validate
    import mem0_schemas as schemas
    uid = "v2_budget"
    _seed(srv, uid)
    mid = _id(srv.add_memory(LONG, user_id=uid, tags="omicron-svc"))
    r = srv.recall_context("omicron-svc deploy key 위치", project="omicron-svc", user_id=uid,
                           token_budget=300)
    data = r.structured_content
    validate(data, schemas.RECALL_SCHEMA)
    assert estimate_tokens(r.content[0].text) <= 300
    it = data["items"][0]
    assert it["id"] == mid and it["truncated"] is True and it["chars"] == len(LONG)
    assert "omicron_deploy" in it["text"]                     # key evidence kept
    assert "get_memories" in data.get("next", "")
    full = srv.get_memories(mid, user_id=uid)
    validate(full.structured_content, schemas.GET_MEMORIES_SCHEMA)
    assert full.structured_content["items"][0]["text"] == LONG
    tiny = srv.recall_context("omicron-svc deploy key 위치", project="omicron-svc", user_id=uid,
                              token_budget=60)
    assert tiny.structured_content["budget"].get("too_small") is True
    assert tiny.structured_content["items"] == []
    assert tiny.structured_content["omitted"]["ids"] == [mid]


def test_budget_holds_when_many_relevant_items_are_omitted(srv):
    """Seen on a real 2k-memory store: 17 omitted ids listed in the text pushed it
    ~3-10% past the budget. The text estimate must stay within the budget."""
    from mem0_budget import estimate_tokens
    uid = "v2_budget_many"
    _seed(srv, uid)
    tools = ["helm", "argo", "terraform", "ansible", "packer", "kustomize", "flux", "spinnaker"]
    phases = ["canary", "smoke test", "migration", "rollback drill", "blue-green switch",
              "artifact signing"]
    for i in range(24):
        t, ph = tools[i % len(tools)], phases[i % len(phases)]
        srv.add_memory(f"kappa-svc deploy pipeline stage {i} runs {t} for the {ph}; it starts "
                       f"at {6 + i % 12}:{15 * (i % 4):02d}, keeps logs under /var/log/kappa/{t}-{i}"
                       f".log and pages team-{chr(97 + i % 5)} when the {ph} fails. "
                       f"Owner note {i}: {t} config lives in deploy/{t}/{ph.replace(' ', '-')}.yaml.",
                       user_id=uid, tags="kappa-svc")
    for budget in (300, 600, 1200):
        r = srv.recall_context("kappa-svc deploy pipeline", project="kappa-svc", user_id=uid,
                               token_budget=budget)
        data = r.structured_content
        assert data["omitted"]["count"] > 0
        assert estimate_tokens(r.content[0].text) <= budget, budget
        assert data["budget"]["used_estimate"] <= budget


def test_get_memories_is_user_scoped(srv):
    mid = _id(srv.add_memory("pi-proj secret-free fact", user_id="v2_owner"))
    r = srv.get_memories(f"{mid},does-not-exist", user_id="v2_intruder")
    assert r.structured_content["items"] == []
    assert r.structured_content["missing"] == [mid, "does-not-exist"]


# ---- 4. layers and valid time ----------------------------------------------------

def test_as_of_answers_with_then_valid_fact(srv):
    uid = "v2_asof"
    _seed(srv, uid)
    old = _id(srv.add_memory("rho-bot order limit is 500,000 won", user_id=uid, tags="rho-bot",
                             valid_from="2026-01-01"))
    new = _id(srv.add_memory("rho-bot order limit raised to 1,000,000 won", user_id=uid,
                             tags="rho-bot", valid_from="2026-06-01", supersedes=old))
    q = "rho-bot order limit"

    def top(**kw):
        return _ids(srv.recall_context(q, project="rho-bot", user_id=uid, **kw))
    assert top()[:1] == [new] and old not in top()
    assert top(as_of="2026-03-01")[:1] == [old] and new not in top(as_of="2026-03-01")
    assert new in top(as_of="2026-06-01") and old not in top(as_of="2026-06-01")   # boundary
    assert old in top(as_of="2026-05-31")
    assert top(as_of="2025-12-31") == []                      # nothing valid yet
    assert old in srv.search_memories(q, user_id=uid, as_of="2026-03-01")
    assert "Invalid" in srv.set_validity(new, "2026-07-01", "2026-06-01") or \
        "must be after" in srv.set_validity(new, "2026-07-01", "2026-06-01")


def test_as_of_skips_retirement_after_reactivation(srv, monkeypatch):
    import mem0_store

    uid = "v2_retirement_gap"
    text = "zeta-bot order limit is 500,000 won"
    mid = _id(srv.add_memory(text, user_id=uid, valid_from="2024-01-01"))
    with monkeypatch.context() as clock:
        clock.setattr(mem0_store, "_now_iso", lambda: "2024-02-01T00:00:00+00:00")
        srv.set_status(mid, "retired")
    srv.set_status(mid, "active")
    assert mid in _ids(srv.recall_context(text, user_id=uid, as_of="2024-01-15"))
    assert mid not in _ids(srv.recall_context(text, user_id=uid, as_of="2024-03-01"))
    assert mid in _ids(srv.recall_context(text, user_id=uid))


def test_expired_working_memory_leaves_current_recall(srv):
    uid = "v2_working"
    _seed(srv, uid)
    mid = _id(srv.add_memory("sigma-app temporary note: fixing the login bug right now",
                             user_id=uid, tags="sigma-app", layer="working",
                             valid_to="2026-01-02"))
    srv.set_validity(mid, "2026-01-01", "2026-01-02")
    q = "sigma-app login bug note"
    assert mid not in _ids(srv.recall_context(q, project="sigma-app", user_id=uid))
    assert mid in _ids(srv.recall_context(q, project="sigma-app", user_id=uid,
                                          as_of="2026-01-01"))
    assert mid in srv.search_memories(q, user_id=uid, include_superseded=True)


def test_old_data_without_validity_is_current(srv):
    uid = "v2_olddata"
    _seed(srv, uid)
    mid = _id(srv.add_memory("tau-svc uses Redis for sessions", user_id=uid, tags="tau-svc"))
    meta = srv._load_meta()
    assert mid not in meta["validity"] and mid not in meta["layers"]
    assert mid in _ids(srv.recall_context("tau-svc session store", project="tau-svc",
                                          user_id=uid))


def test_run_log_stays_out_of_the_way_unless_asked(srv):
    uid = "v2_layers"
    _seed(srv, uid)
    dec = _id(srv.add_memory("upsilon-db default embedder decision: use multilingual-e5-small",
                             user_id=uid, tags="upsilon-db", mem_type="decision"))
    log = _id(srv.add_memory("2026-11-20 upsilon-db embedder benchmark run: multilingual-e5-small "
                             "hit@1 0.86, MiniLM hit@1 0.73", user_id=uid, tags="upsilon-db",
                             mem_type="event"))
    assert _ids(srv.recall_context("upsilon-db 기본 임베더 결정", project="upsilon-db",
                                   user_id=uid))[:1] == [dec]
    assert _ids(srv.recall_context("upsilon-db 임베더 벤치마크 언제 돌렸지?",
                                   project="upsilon-db", user_id=uid))[:1] == [log]
    assert log in _ids(srv.recall_context("upsilon-db embedder", project="upsilon-db",
                                          user_id=uid, layer="episodic"))


# ---- 5. consolidation proposals ----------------------------------------------------

def test_duplicate_proposal_approve_idempotent_revert(srv):
    uid = "v2_consol"
    _seed(srv, uid)
    a = _id(srv.add_memory("phi-web serves static assets from the cdn bucket phi-assets",
                           user_id=uid, tags="phi-web"))
    b = _id(srv.add_memory("phi-web serves static assets from the cdn bucket phi-assets.",
                           user_id=uid, tags="phi-web"))
    before = json.loads(json.dumps(srv._load_meta()["status"]))
    props = srv.propose_consolidation(user_id=uid, kinds="merge_duplicates").structured_content
    mine = [p for p in props["proposals"] if set(p["member_ids"]) == {a, b}]
    assert mine, props
    pid = mine[0]["id"]
    assert srv._load_meta()["status"] == before                  # proposing changed nothing
    ok = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
    assert ok["ok"] and ok["status"] == "applied"
    st = srv._load_meta()["status"]
    assert (st.get(a), st.get(b)).count("superseded") == 1
    again = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
    assert again["status"] == "applied" and "already" in again["message"]
    rv = srv.review_consolidation(pid, "revert", user_id=uid).structured_content
    assert rv["ok"] and rv["status"] == "reverted"
    st = srv._load_meta()["status"]
    assert st.get(a) is None and st.get(b) is None


def test_rejected_proposal_is_not_reproposed_and_stale_is_refused(srv):
    uid = "v2_consol2"
    _seed(srv, uid)
    a = _id(srv.add_memory("chi-app logs to /var/log/chi/app.log rotated daily", user_id=uid))
    b = _id(srv.add_memory("chi-app logs to /var/log/chi/app.log, rotated daily", user_id=uid))
    p = [x for x in srv.propose_consolidation(user_id=uid, kinds="merge_duplicates")
         .structured_content["proposals"] if set(x["member_ids"]) == {a, b}][0]
    assert srv.review_consolidation(p["id"], "reject", user_id=uid).structured_content["ok"]
    again = srv.propose_consolidation(user_id=uid, kinds="merge_duplicates").structured_content
    assert p["id"] not in [x["id"] for x in again["proposals"]]
    c = _id(srv.add_memory("chi-app error log is /var/log/chi/err.log rotated daily",
                           user_id=uid))
    d = _id(srv.add_memory("chi-app error log is /var/log/chi/err.log, rotated daily",
                           user_id=uid))
    q = [x for x in srv.propose_consolidation(user_id=uid, kinds="merge_duplicates")
         .structured_content["proposals"] if set(x["member_ids"]) == {c, d}][0]
    srv.update_memory(c, "chi-app error log moved to /var/log/chi/error.log")
    res = srv.review_consolidation(q["id"], "approve", user_id=uid).structured_content
    assert res["ok"] is False and res["status"] == "stale"


def test_pinned_memory_is_never_superseded_by_consolidation(srv):
    uid = "v2_consol3"
    _seed(srv, uid)
    a = _id(srv.add_memory("psi-cli config lives in ~/.config/psi/config.toml", user_id=uid))
    b = _id(srv.add_memory("psi-cli config lives in ~/.config/psi/config.toml.", user_id=uid))
    srv.pin_memory(a)
    try:
        p = [x for x in srv.propose_consolidation(user_id=uid, kinds="merge_duplicates")
             .structured_content["proposals"] if set(x["member_ids"]) == {a, b}][0]
        assert p["action"]["keep"] == a                          # the pinned one is kept
        srv.review_consolidation(p["id"], "approve", user_id=uid)
        assert srv._load_meta()["status"].get(a) is None
        assert a in srv._load_meta()["pinned"]
    finally:
        srv.unpin_memory(a)


@pytest.mark.parametrize("case,tags_a,tags_b,merged", [
    ("other_project", "dupscope-alpha", "dupscope-beta", False),
    ("extra_shared_tag", "dupscope-gamma", "dupscope-gamma,infra", False),
    ("same_project", "dupscope-delta", "dupscope-delta", True),
    ("alias_of_same_project", "dupscope-old", "dupscope-new", True),
])
def test_duplicates_merge_only_within_one_scope(srv, tmp_path, monkeypatch, case, tags_a,
                                                tags_b, merged):
    # the survivor keeps only its own tags, so copies in different scopes are never merged
    monkeypatch.setattr(srv, "_projects", srv.Projects(str(tmp_path / "projects.json")))
    srv.project_aliases("dupscope-new", "dupscope-old")
    uid = "v2_dupscope_" + case
    text = "Deployments to the edge cluster run on Friday afternoons"
    a = _id(srv.add_memory(text, user_id=uid, tags=tags_a))
    b = _id(srv.add_memory(text + ".", user_id=uid, tags=tags_b))
    props = srv.propose_consolidation(user_id=uid).structured_content["proposals"]
    together = [p for p in props if {a, b} <= set(p["member_ids"])]
    assert bool(together) == merged, props
    if merged:
        res = srv.review_consolidation(together[0]["id"], "approve", user_id=uid).structured_content
        assert res["ok"] and res["status"] == "applied"


@pytest.mark.parametrize("case,left,right,merge", [
    ("future", {}, {"valid_from": "2099-01-01"}, False),
    ("end_only", {}, {"valid_to": "2099-01-01"}, False),
    ("working", {}, {"layer": "working"}, False),
    ("boundary", {"valid_to": "2099-01-01"}, {"valid_from": "2099-01-01"}, False),
    ("gap", {"valid_from": "2000-01-01", "valid_to": "2001-01-01"},
     {"valid_from": "2099-01-01"}, False),
    ("same_end", {"valid_to": "2099-01-01"}, {"valid_to": "2099-01-01"}, True),
    ("same_instant", {"valid_from": "2000-01-01T00:00:00Z"},
     {"valid_from": "2000-01-01T09:00:00+09:00"}, True),
])
def test_duplicate_validity_at_proposal(srv, case, left, right, merge):
    uid = "v2_dup_time_" + case
    text = "Lumen gateway sends metrics through the central collector"
    ids = {_id(srv.add_memory(text, user_id=uid, tags="lumen", **fields))
           for fields in (left, right)}
    assert len(ids) == 2
    props = srv.propose_consolidation(user_id=uid, kinds="merge_duplicates").structured_content
    assert bool(props["proposals"]) == merge
    if merge:
        p, = props["proposals"]
        assert set(p["member_ids"]) == ids
        assert srv.review_consolidation(p["id"], "approve", user_id=uid).structured_content["ok"]


@pytest.mark.parametrize("change", ["future_keep", "last_member", "working_keep"])
def test_duplicate_approval_rechecks_entire_group(srv, change):
    uid = "v2_dup_drift_" + change
    text = "Lumen gateway sends metrics through the central collector"
    ids = [_id(srv.add_memory(text, user_id=uid, tags="lumen")) for _ in range(3)]
    p, = srv.propose_consolidation(user_id=uid, kinds="merge_duplicates").structured_content[
        "proposals"]
    assert set(p["member_ids"]) == set(ids)
    keep = p["action"]["keep"]
    if change == "working_keep":
        srv.set_memory_layer(keep, "working")
    else:
        mid = keep if change == "future_keep" else p["action"]["supersede"][-1]
        srv.set_validity(mid, valid_from="2099-01-01")
    before = srv._snapshot(srv._load_meta(), ids)
    res = srv.review_consolidation(p["id"], "approve", user_id=uid,
                                   merged_text="Must not be written").structured_content
    assert not res["ok"] and res["status"] == "stale" and not res["changes"]
    assert not srv._get_aux().oplog(p["id"])
    assert srv._snapshot(srv._load_meta(), ids) == before
    assert _ids(srv.recall_context(text, user_id=uid, project="lumen"))
    assert any(mid in srv.search_memories(text, user_id=uid, project="lumen") for mid in ids)


_EXPIRY = ("The gateway login session for enterprise accounts expires after {} minutes of "
           "inactivity and requires fresh authentication before accessing protected resources.")
_PREVIEW = ("Preview deployments for pull requests are deleted automatically after {} days "
            "without new commits.")


@pytest.mark.parametrize("case,texts,merged,conflicts", [
    # near-identical wording, different value: a contradiction to confirm, never a merge
    ("pair", [_EXPIRY.format(30), _EXPIRY.format(60)], [], [{0, 1}]),
    # two true copies and a differing value: only the copies merge
    ("three", [_EXPIRY.format(30), _EXPIRY.format(30)[:-1], _EXPIRY.format(60)], [{0, 1}],
     [{0, 2}, {1, 2}]),
    # 30 and 60 linked through a copy that names no number: nothing is merged
    ("chain", [_PREVIEW.format(n) for n in (30, "several", 60)], [], [{0, 2}]),
    ("copies", [_EXPIRY.format(30), _EXPIRY.format(30)[:-1]], [{0, 1}], []),
])
def test_duplicates_never_merge_differing_values(srv, case, texts, merged, conflicts):
    uid = "v2_dup_values_" + case
    ids = [_id(srv.add_memory(t, user_id=uid, tags="lumen-exp")) for t in texts]
    props = srv.propose_consolidation(user_id=uid).structured_content["proposals"]

    def groups(kind):
        return sorted(({ids.index(m) for m in p["member_ids"]} for p in props
                       if p["kind"] == kind), key=sorted)
    assert groups("merge_duplicates") == merged
    assert groups("resolve_conflict") == conflicts
    for p in props:
        if p["kind"] == "merge_duplicates":
            assert srv.review_consolidation(p["id"], "approve", user_id=uid).structured_content["ok"]
    st = srv._load_meta().get("status") or {}
    values = {re.search(r"after (\S+)", t).group(1) for t in texts}
    assert {re.search(r"after (\S+)", t).group(1) for t, mid in zip(texts, ids)
            if st.get(mid, "active") == "active"} == values       # every value still stands
    if case != "chain":       # (see test_a_changed_fact_is_shown_next_to_the_old_one)
        q = "gateway login session inactivity"
        found = srv.search_memories(q, user_id=uid, project="lumen-exp")
        recalled = set(_ids(srv.recall_context(q, user_id=uid, project="lumen-exp")))
        for v in values:
            same = {mid for t, mid in zip(texts, ids) if f"after {v} " in t}
            assert any(mid in found for mid in same) and same & recalled, v


@pytest.mark.parametrize("case", ["pair", "chain"])
def test_pending_merge_of_differing_values_is_refused(srv, case):
    # a merge_duplicates proposal made before differing values were kept apart (an
    # earlier build) is refused on approval and changes nothing
    uid = "v2_dup_values_pending_" + case
    texts = ([_EXPIRY.format(30), _EXPIRY.format(60)] if case == "pair"
             else [_PREVIEW.format(n) for n in (30, "several", 60)])
    ids = [_id(srv.add_memory(t, user_id=uid, tags="lumen-exp")) for t in texts]
    aux = srv._get_aux()
    members = [(mid, srv._thash(srv._memory_text(mid))) for mid in ids]
    pid = srv._proposal_id("merge_duplicates", members)
    aux.upsert_proposal(pid, uid, "merge_duplicates", ids, ",".join(h for _, h in members),
                        {"pairs": [], "reason": "near-identical text (cosine >= threshold)"},
                        {"op": "supersede", "keep": ids[-1], "supersede": ids[:-1]},
                        f"{len(ids)} near-duplicates")
    before = srv._snapshot(srv._load_meta(), ids)
    res = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
    assert not res["ok"] and res["status"] == "stale" and not res["changes"], res
    assert "disagree on a value" in res["message"]
    assert not aux.oplog(pid) and aux.get_proposal(pid)["status"] == "stale"
    assert srv._snapshot(srv._load_meta(), ids) == before
    kinds = {p["kind"] for p in srv.propose_consolidation(user_id=uid)
             .structured_content["proposals"]}
    assert kinds == {"resolve_conflict"}


# The second one leaves out a number or weekday that the first one names. It may have been
# forgotten or no longer hold: a merge must not decide that, whichever one is newer.
_LEFT_OUT = {
    "number": ("게이트웨이 로그인 세션은 60분 동안 활동이 없으면 만료된다",
               "게이트웨이 로그인 세션은 한동안 활동이 없으면 만료된다"),
    "weekday": ("백업 작업은 매주 월요일 밤에 게이트웨이 서버에서 실행된다",
                "백업 작업은 매주 밤에 게이트웨이 서버에서 실행된다"),
    "english_weekday": ("The gateway backup job runs every Monday night on the main server",
                        "The gateway backup job runs every night on the main server"),
    "another_fact": ("The billing API server listens on port 8080 behind the internal proxy",
                     "The billing API server listens on a unix socket behind the internal proxy"),
    "preference": ("사용자는 코드 리뷰 의견을 3줄 안으로 짧게 받는 것을 선호한다",
                   "사용자는 코드 리뷰 의견을 짧게 받는 것을 선호한다"),
    "reworded_preference": ("사용자는 답변을 3줄 이내로 짧게 받는 것을 선호한다",
                            "사용자는 짧고 간결한 답변을 선호한다"),
}


@pytest.mark.parametrize("case", _LEFT_OUT)
def test_a_value_only_one_memory_names_is_not_merged(srv, case):
    for order in (1, -1):
        uid = f"v2_left_out_{case}_{order}"
        ids = [_id(srv.add_memory(t, user_id=uid, tags="lumen-now"))
               for t in _LEFT_OUT[case][::order]]
        assert _proposed(srv, uid) == []
        # nor under another name: a preference merge would keep the newest
        assert srv.propose_consolidation(user_id=uid, kinds="merge_preferences").structured_content[
            "proposals"] == []
        srv.pin_memory(ids[0])
        try:
            assert _proposed(srv, uid) == []
        finally:
            srv.unpin_memory(ids[0])


def test_only_the_copies_in_a_group_merge(srv):
    # 30, its copy, 60 and no number: the copies merge, 30 or 60 is asked, the last one stays
    uid = "v2_left_out_group"
    texts = [_EXPIRY.format(30), _EXPIRY.format(30)[:-1], _EXPIRY.format(60),
             _EXPIRY.replace("{} minutes", "some time")]
    ids = [_id(srv.add_memory(t, user_id=uid, tags="lumen-now")) for t in texts]
    props = _proposed(srv, uid)
    assert sorted((p["kind"], sorted(ids.index(m) for m in p["member_ids"])) for p in props) == [
        ("merge_duplicates", [0, 1]), ("resolve_conflict", [0, 2]), ("resolve_conflict", [1, 2])]
    for p in props:
        srv.review_consolidation(p["id"], "approve", user_id=uid)
    assert _proposed(srv, uid) == []
    st = srv._load_meta()["status"]
    assert [mid for mid in ids if st.get(mid, "active") == "active"] == ids[2:]


def test_a_third_preference_does_not_cost_the_value(srv):
    # the newest one is like both of the others, but only the first one names a value
    uid = "v2_left_out_third"
    ids = [_id(srv.add_memory(t, user_id=uid, tags="lumen-now")) for t in (
        _LEFT_OUT["reworded_preference"][0], "사용자는 간결한 답변을 원한다",
        _LEFT_OUT["reworded_preference"][1])]
    p, = _proposed(srv, uid)
    assert p["kind"] == "merge_preferences" and set(p["member_ids"]) == set(ids[1:])
    # nor when they are less alike than duplicates (cosine 0.88): both stay
    uid += "_less_alike"
    ids = [_id(srv.add_memory(t, user_id=uid, tags="lumen-now")) for t in (
        _LEFT_OUT["reworded_preference"][0], "사용자는 장황한 설명을 싫어한다")]
    assert _proposed(srv, uid) == []


# Another word that begins like the first one, or has to do with it (both are close for the model).
_NEIGHBOURS = """
    The employer pays for the health insurance | The employee pays for the health insurance
    The office uses wire headsets | The office uses wireless headsets
    The ticket costs seven dollars | The ticket costs seventy dollars
    고객은 이메일로 받는다 | 고객사는 이메일로 받는다
    주간 회의록 작성은 민지가 맡는다 | 주간 회의록 작성은 민서가 맡는다
    배포 승인은 개발팀이 한다 | 배포 승인은 개발팀장이 한다
    The user prefers fast animations | The user prefers slow animations
    사용자는 빠른 애니메이션을 선호한다 | 사용자는 느린 애니메이션을 선호한다""".strip().split("\n    ")


@pytest.mark.parametrize("pair", _NEIGHBOURS)
def test_a_similar_word_is_asked_with_both_words(srv, pair):
    one, other = pair.split(" | ")
    for n, texts in enumerate(((one, other), (other, one))):
        uid = f"v2_neighbour_{_NEIGHBOURS.index(pair)}_{n}"
        ids = [_id(srv.add_memory(t, user_id=uid)) for t in texts]
        p, = _proposed(srv, uid)
        assert p["kind"] == "resolve_conflict" and p["action"]["keep"] == ids[1]
        old, new = (next(w for w in t.split() if w not in other_text.split())
                    for t, other_text in (texts, texts[::-1]))
        assert f"{old} → {new}" in p["summary"], p


@pytest.mark.parametrize("kind", ["merge_duplicates", "merge_preferences"])
@pytest.mark.parametrize("case", _LEFT_OUT)
def test_pending_merge_that_would_lose_a_value_is_refused(srv, case, kind):
    # left by an earlier build; the id names the members only, not the one that is kept
    aux = srv._get_aux()

    def left(uid, keep):
        ids = [_id(srv.add_memory(t, user_id=uid, tags="lumen-now")) for t in _LEFT_OUT[case]]
        members = [(mid, srv._thash(srv._memory_text(mid))) for mid in ids]
        pid = srv._proposal_id(kind, members)
        aux.upsert_proposal(pid, uid, kind, ids, ",".join(h for _, h in members), {},
                            {"op": "supersede", "keep": ids[keep], "supersede": [ids[1 - keep]]},
                            "2 near-duplicates")
        return pid, ids

    def review(uid, pid, decision, **kw):
        return srv.review_consolidation(pid, decision, user_id=uid, **kw).structured_content
    uid = f"v2_left_out_pending_{case}_{kind}"
    for keep in (1, 0):                      # also when the one that names the value would stay
        pid, ids = left(f"{uid}_{keep}", keep)
        before = srv._snapshot(srv._load_meta(), ids)
        res = review(f"{uid}_{keep}", pid, "approve", merged_text="Must not be written")
        assert not res["ok"] and res["status"] == "stale" and not res["changes"], res
        assert " → " in res["message"], res                      # the words that differ
        assert not aux.oplog(pid) and srv._snapshot(srv._load_meta(), ids) == before
        assert _proposed(srv, f"{uid}_{keep}") == []
        assert aux.get_proposal(pid)["status"] == "stale"
    # an answered question is not asked again
    pid, ids = left(uid + "_rejected", keep=1)
    assert review(uid + "_rejected", pid, "reject")["ok"]
    assert _proposed(srv, uid + "_rejected") == []
    assert aux.get_proposal(pid)["status"] == "rejected"


_CHANGED = {                       # two facts, one of them outdated, and a question about them
    "weekday": ("백업 작업은 매주 월요일 밤에 게이트웨이 서버에서 실행된다",
                "백업 작업은 매주 화요일 밤에 게이트웨이 서버에서 실행된다",
                "백업 작업은 무슨 요일에 실행돼?"),
    "on_off": ("게이트웨이 서버의 원격 로그 수집은 켜져 있다",
               "게이트웨이 서버의 원격 로그 수집은 꺼져 있다", "원격 로그 수집은 켜져 있어?"),
    "no_number": (*_LEFT_OUT["number"], "로그인 세션은 몇 분 뒤에 만료돼?"),
    "not_used": ("테스트 서버의 결제 모듈은 실제 결제 API 키 사용",
                 "테스트 서버의 결제 모듈은 실제 결제 API 키 사용 안 함",
                 "테스트 서버에서 실제 결제 API 키를 써?"),
    "part": ("장애 알림은 당번 엔지니어에게 메일과 문자로 함께 보낸다",
             "장애 알림은 당번 엔지니어에게 메일로 보낸다", "장애 알림은 뭘로 보내?"),
    "place": ("The production database for the billing service runs on servers in the Seoul region",
              "The production database for the billing service runs on servers in the Tokyo region",
              "which region does the billing production database run in"),
    "word_order": ("Redis replaced Memcached as the session store of the gateway",
                   "Memcached replaced Redis as the session store of the gateway",
                   "what is the session store of the gateway"),
    # letter case and spacing can belong to a name
    "path": ("업로드 파일은 /srv/App/Uploads 폴더에 둔다",
             "업로드 파일은 /srv/app/uploads 폴더에 둔다", "업로드 파일은 어디에 둬?"),
    "variable": ("The cache switch is read from the variable enableCache",
                 "The cache switch is read from the variable ENABLECACHE",
                 "which variable is the cache switch read from"),
    "table": ("주문 내역은 Orders 테이블에 저장한다", "주문 내역은 orders 테이블에 저장한다",
              "주문 내역은 어느 테이블에 저장해?"),
    "spacing": ("모임 장소는 서울대 공원 입구이다", "모임 장소는 서울 대공원 입구이다",
                "모임 장소가 어디야?"),
}


@pytest.mark.parametrize("case", _CHANGED)
def test_a_changed_fact_is_shown_next_to_the_old_one(srv, case):
    first, second, question = _CHANGED[case]
    for n, (old, new) in enumerate(((first, second), (second, first))):
        uid = f"v2_changed_{case}_{n}"
        a, copy, b = (_id(srv.add_memory(t, user_id=uid, tags="lumen-now"))
                      for t in (old, old + ".", new))
        for as_of in ("", "2099-01-01"):
            view = {"user_id": uid, "project": "lumen-now", "as_of": as_of}
            found = srv.search_memories(question, **view)
            for shown in ([mid for mid in (a, copy, b) if mid in found],
                          _ids(srv.recall_context(question, **view))):
                # the change and what it changed; of the two copies only one
                assert b in shown and len(shown) == 2, (as_of, shown)


def _stored_on(srv, mid, day):
    col = srv.m.vector_store.collection
    data = col.get(ids=[mid], include=["metadatas"])["metadatas"][0]
    col.update(ids=[mid], metadatas=[{**data, "created_at": f"{day}T12:00:00+00:00"}])
    srv._store_changed()


@pytest.mark.parametrize("case,one,other,copies", [
    ("copies", {}, {}, True),
    ("other_project", {"tags": "fold-alpha"}, {"tags": "fold-beta"}, False),
    ("no_project", {}, {"tags": "fold-beta"}, False),
    ("alias_of_same_project", {"tags": "fold-old"}, {"tags": "fold-new"}, True),
    ("one_ends", {"valid_to": "2099-01-01"}, {}, False),
    ("same_end", {"valid_to": "2099-01-01"}, {"valid_to": "2099-01-01"}, True),
    ("events_of_two_days", {"mem_type": "event"}, {"mem_type": "event"}, False),
])
def test_the_same_words_are_folded_only_when_they_mean_the_same(srv, tmp_path, monkeypatch, case,
                                                                one, other, copies):
    monkeypatch.setattr(srv, "_projects", srv.Projects(str(tmp_path / "projects.json")))
    srv.project_aliases("fold-new", "fold-old")
    text, question = "게이트웨이 배포가 실패해서 되돌렸다", "게이트웨이 배포가 실패한 날은 언제야?"
    for n, pair in enumerate(((one, other), (other, one))):
        uid = f"v2_same_words_{case}_{n}"
        ids = [_id(srv.add_memory(text, user_id=uid, **kw)) for kw in pair]
        for mid, day in zip(ids, ("2026-04-01", "2026-06-01")):
            _stored_on(srv, mid, day)
        found = srv.search_memories(question, user_id=uid)
        items = srv.recall_context(question, user_id=uid).structured_content["items"]
        # the newest of several copies stands for all of them
        expected = {ids[1]: "2026-06-01"} if copies else dict(zip(ids, ("2026-04-01", "2026-06-01")))
        assert {it["id"]: it["created"] for it in items} == expected
        assert {mid for mid in ids if f"[id: {mid}]" in found} == set(expected)


def test_a_value_that_came_back_does_not_look_outdated(srv):
    # Seoul, then Tokyo, then Seoul again: with the date of the first one, Tokyo would look newer
    uid, question = "v2_came_back", "운영 데이터베이스는 어느 리전이야?"
    ids = []
    for day, region in (("2026-04-01", "서울"), ("2026-06-01", "도쿄"), ("2026-11-01", "서울")):
        ids.append(_id(srv.add_memory(f"운영 데이터베이스는 {region} 리전에서 돈다", user_id=uid)))
        _stored_on(srv, ids[-1], day)
    items = srv.recall_context(question, user_id=uid).structured_content["items"]
    assert {it["id"]: (it["created"], it.get("duplicates")) for it in items} == {
        ids[1]: ("2026-06-01", None), ids[2]: ("2026-11-01", ids[:1])}
    # nor does its first, replaced copy hide the current one when both are asked for
    srv.supersede_memory(ids[1], ids[0])
    srv.supersede_memory(ids[2], ids[1])
    found = srv.search_memories(question, user_id=uid, include_superseded=True)
    assert all(f"[id: {mid}]" in found for mid in ids), found


@pytest.mark.parametrize("kind,texts", [
    ("merge_duplicates", ["Deployments run on Friday" + suffix for suffix in ("", ".", "!")]),
    ("resolve_conflict", ["Cache TTL 30", "Cache TTL 60"]),
    ("merge_preferences", ["I prefer concise replies", "I prefer short answers"]),
])
def test_supersede_approval_rechecks_all_scopes(srv, kind, texts):
    uid = "v2_scope_change_" + kind
    ids = [_id(srv.add_memory(text, user_id=uid, tags="scope-alpha")) for text in texts]
    props = srv.propose_consolidation(user_id=uid, kinds=kind).structured_content["proposals"]
    p = next(p for p in props if p["kind"] == kind and set(p["member_ids"]) == set(ids))
    # Even if only the last member moved, do not rewrite the survivor or replace anyone.
    moved = p["action"]["supersede"][-1]
    srv.tag_memory(moved, "scope-beta")
    before = srv._snapshot(srv._load_meta(), ids)
    res = srv.review_consolidation(p["id"], "approve", user_id=uid,
                                   merged_text="Merged text").structured_content
    assert not res["ok"] and res["status"] == "stale", res
    assert srv._get_aux().get_proposal(p["id"])["status"] == "stale"
    assert not srv._get_aux().oplog(p["id"])
    assert srv._snapshot(srv._load_meta(), ids) == before


# Two statements that a supersede folds into one: near-identical wording, the same
# subject in other words (cosine below the duplicate threshold), a preference that
# changed, one preference twice.
_STANDING = {
    "same_wording": ("resolve_conflict", _EXPIRY.format(30), _EXPIRY.format(60)),
    "same_subject": ("resolve_conflict", "Login session timeout 30 minutes on the gateway",
                     "Night shift nurses keep the login session on the gateway 60 minutes"),
    "preference": ("resolve_conflict", "For the code editor the user prefers a light color theme",
                   "User now wants a dark color scheme in the editor"),
    "one_preference": ("merge_preferences",
                       "For the code editor the user prefers a dark color theme",
                       "User now wants the dark color theme in the code editor"),
}
_ONCE_MORE = "The user likes the dark color theme in the code editor"     # one_preference again


def _standing(srv, uid, pair, older=(), newer=()):
    return [_id(srv.add_memory(text, user_id=uid, tags="lumen-now", **dict(window)))
            for text, window in zip(_STANDING[pair][1:], (older, newer))]


def _proposed(srv, uid):
    return srv.propose_consolidation(user_id=uid).structured_content["proposals"]


@pytest.mark.parametrize("pair", _STANDING)
def test_supersede_is_proposed_only_while_both_hold(srv, pair):
    past = {"valid_from": "2000-01-01", "valid_to": "2001-01-01"}
    cases = {                      # window of the older memory, of the newer one, asked?
        "no_window": ({}, {}, True),
        "newer_since_2000": ({}, {"valid_from": "2000-01-01"}, True),
        "both_from_2099": ({"valid_from": "2099-01-01"}, {"valid_from": "2099-01-01"}, True),
        "newer_planned": ({}, {"valid_from": "2099-01-01"}, False),
        "newer_expired": ({}, past, False),
        "older_until_newer": (past, {"valid_from": "2001-01-01"}, False),
        "older_planned": ({"valid_from": "2099-01-01"}, {}, False),
        "planned_in_turn": ({"valid_from": "2098-01-01"}, {"valid_from": "2099-01-01"}, False),
    }
    found = {}
    for name, (older, newer, _) in cases.items():
        uid = f"v2_hold_{pair}_{name}"
        _standing(srv, uid, pair, older, newer)
        found[name] = [p["kind"] for p in _proposed(srv, uid)]
    assert found == {name: [_STANDING[pair][0]] * asked for name, (_, _, asked) in cases.items()}


@pytest.mark.parametrize("change", ["planned", "expired", "retired"])
@pytest.mark.parametrize("pair", _STANDING)
def test_supersede_approval_refuses_a_survivor_that_does_not_hold(srv, pair, change):
    # proposed while both held; applied now it would hide the older fact behind nothing
    uid = f"v2_hold_{pair}_{change}"
    older, newer = ids = _standing(srv, uid, pair)
    p, = _proposed(srv, uid)
    assert p["kind"] == _STANDING[pair][0] and p["action"]["keep"] == newer
    if change == "planned":
        srv.set_validity(newer, valid_from="2099-01-01")
    elif change == "expired":
        srv.set_validity(newer, valid_from="2000-01-01", valid_to="2001-01-01")
    else:
        srv.set_status(newer, "retired")
    before = srv._snapshot(srv._load_meta(), ids)
    res = srv.review_consolidation(p["id"], "approve", user_id=uid,
                                   merged_text="Must not be written").structured_content
    assert not res["ok"] and res["status"] == "stale" and not res["changes"], res
    assert not srv._get_aux().oplog(p["id"])
    assert srv._snapshot(srv._load_meta(), ids) == before
    q = _STANDING[pair][1]
    assert _ids(srv.recall_context(q, user_id=uid, project="lumen-now")) == [older]
    assert older in srv.search_memories(q, user_id=uid, project="lumen-now")


@pytest.mark.parametrize("pair", _STANDING)
def test_supersede_is_proposed_again_once_both_hold(srv, pair):
    uid = "v2_hold_again_" + pair
    older, newer = _standing(srv, uid, pair)
    first, = [p["id"] for p in _proposed(srv, uid)]
    for refuse in (False, True):           # withdrawn by the analysis, or by a refused approval
        srv.set_validity(newer, valid_from="2099-01-01")
        if refuse:
            assert not srv.review_consolidation(first, "approve",
                                                user_id=uid).structured_content["ok"]
        assert _proposed(srv, uid) == []
        srv.set_validity(newer)
        assert [p["id"] for p in _proposed(srv, uid)] == [first]
    assert srv.review_consolidation(first, "approve", user_id=uid).structured_content["ok"]
    assert _ids(srv.recall_context(_STANDING[pair][1], user_id=uid, project="lumen-now")) == [newer]


def test_a_member_that_does_not_hold_does_not_block_the_others(srv):
    uid = "v2_hold_three"
    held = _standing(srv, uid, "one_preference")
    third = _id(srv.add_memory(_ONCE_MORE, user_id=uid, tags="lumen-now",
                               valid_from="2099-01-01"))
    p, = _proposed(srv, uid)                         # planned: the two that hold are offered
    assert p["kind"] == "merge_preferences" and set(p["member_ids"]) == set(held)
    srv.set_validity(third)
    p, = [p for p in _proposed(srv, uid) if p["kind"] == "merge_preferences"]
    assert set(p["member_ids"]) == {*held, third} and p["action"]["keep"] == third
    srv.set_status(held[0], "retired")               # gone meanwhile: nothing left to hide
    assert srv.review_consolidation(p["id"], "approve", user_id=uid).structured_content["ok"]
    q = _STANDING["one_preference"][1]
    assert _ids(srv.recall_context(q, user_id=uid, project="lumen-now")) == [third]


@pytest.mark.parametrize("pair", _STANDING)
def test_supersede_leaves_no_later_gap(srv, pair):
    # both hold today; the older one must not be gone once the memory that stays has ended
    end, later = {"valid_to": "2099-01-01"}, {"valid_to": "2099-06-01"}
    working = {"layer": "working"}
    cases = {                      # the older memory, the newer one, asked?
        "newer_ends": ({}, end, False),
        "newer_ends_first": (later, end, False),
        "newer_working": ({}, working, False),
        "newer_working_ends_first": (end, working, False),
        "same_end": (end, end, True),
        "newer_ends_last": (end, later, True),
        "older_ends": (end, {}, True),
        "older_working": (working, {}, True),
        "both_working": (working, working, True),
    }
    in_30_days = str(datetime.date.today() + datetime.timedelta(days=30))
    found, gaps = {}, {}
    for name, (older, newer, _) in cases.items():
        uid = f"v2_later_{pair}_{name}"
        _standing(srv, uid, pair, older, newer)

        def shown():
            return {day: bool(_ids(srv.recall_context(_STANDING[pair][1], user_id=uid,
                                                      project="lumen-now", as_of=day)))
                    for day in ("", in_30_days, "2099-03-01", "2100-01-01")}      # "": now
        before, props = shown(), _proposed(srv, uid)
        found[name] = [p["kind"] for p in props]
        for p in props:
            res = srv.review_consolidation(p["id"], "approve", user_id=uid).structured_content
            assert res["ok"], res
        gaps[name] = [day for day, had in shown().items() if before[day] and not had]
    assert gaps == {name: [] for name in cases}
    assert found == {name: [_STANDING[pair][0]] * asked for name, (_, _, asked) in cases.items()}


@pytest.mark.parametrize("change", ["ends", "ends_first", "working"])
@pytest.mark.parametrize("pair", _STANDING)
def test_supersede_approval_refuses_a_survivor_that_ends_first(srv, pair, change):
    uid = f"v2_ends_{pair}_{change}"
    last = "2099-12-01" if change == "ends_first" else ""
    older, newer = ids = _standing(srv, uid, pair,
                                   {"valid_to": "2099-06-01"} if last else {}, {"valid_to": last})
    first, = [p["id"] for p in _proposed(srv, uid)]

    def ends_first(yes):
        if change == "working":
            srv.set_memory_layer(newer, "working" if yes else "")
        else:
            srv.set_validity(newer, valid_to="2099-01-01" if yes else last)

    def review(decision, **kw):
        return srv.review_consolidation(first, decision, user_id=uid, **kw).structured_content
    for refuse in (True, False):           # by a refused approval, or withdrawn by the analysis
        ends_first(True)
        if refuse:
            before = srv._snapshot(srv._load_meta(), ids)
            res = review("approve", merged_text="Must not be written")
            assert not res["ok"] and res["status"] == "stale" and not res["changes"], res
            assert not srv._get_aux().oplog(first)
            assert srv._snapshot(srv._load_meta(), ids) == before
        assert _proposed(srv, uid) == []
        ends_first(False)
        assert [p["id"] for p in _proposed(srv, uid)] == [first]         # the same question
    assert review("reject")["ok"]                                        # answered for good
    ends_first(True)
    assert _proposed(srv, uid) == []
    ends_first(False)
    assert _proposed(srv, uid) == []


def test_a_pinned_preference_that_ends_first_is_not_kept(srv):
    uid = "v2_ends_pinned"
    older, pinned = _standing(srv, uid, "one_preference")
    srv.pin_memory(pinned)
    try:
        p, = _proposed(srv, uid)
        assert p["action"]["keep"] == pinned
        srv.set_validity(pinned, valid_to="2099-01-01")
        res = srv.review_consolidation(p["id"], "approve", user_id=uid).structured_content
        assert not res["ok"] and res["status"] == "stale", res
        assert _proposed(srv, uid) == []
        srv.set_validity(older, valid_to="2098-01-01")
        assert [q["id"] for q in _proposed(srv, uid)] == [p["id"]]
        assert srv.review_consolidation(p["id"], "approve", user_id=uid).structured_content["ok"]
        assert _ids(srv.recall_context(_STANDING["one_preference"][1], user_id=uid,
                                       project="lumen-now", as_of="2098-06-01")) == [pinned]
    finally:
        srv.unpin_memory(pinned)


def test_a_preference_that_ends_first_does_not_block_the_others(srv):
    uid = "v2_ends_three"
    two = _standing(srv, uid, "one_preference")
    third = _id(srv.add_memory(_ONCE_MORE, user_id=uid, tags="lumen-now"))

    def asked():
        return [set(p["member_ids"]) for p in _proposed(srv, uid)
                if p["kind"] == "merge_preferences"]
    assert asked() == [{*two, third}]
    for _ in range(2):                     # and again when the end comes back
        srv.set_validity(third, valid_to="2099-01-01")
        assert asked() == [set(two)]
        srv.set_validity(third)
        assert asked() == [{*two, third}]


@pytest.mark.parametrize("change", ["extend", "semantic", "pinned", "unchanged"])
def test_retire_expired_rechecks_working_memory(srv, change):
    # approval re-checks what made the proposal (expired, active, unpinned working memory)
    uid = "v2_expiry_" + change
    text = "coral-job retries batch uploads every five minutes"
    mid = _id(srv.add_memory(text, user_id=uid, layer="working",
                             valid_from="2000-01-01", valid_to="2000-01-02"))
    props = srv.propose_consolidation(user_id=uid, kinds="retire_expired").structured_content
    pid = next(p["id"] for p in props["proposals"] if p["member_ids"] == [mid])
    if change == "extend":
        srv.set_validity(mid, "2000-01-01", "2999-01-01")
        assert mid in _ids(srv.recall_context(text, user_id=uid))
    elif change == "semantic":
        srv.set_memory_layer(mid, "semantic")
        assert srv._load_meta()["layers"][mid] == "semantic"
    elif change == "pinned":
        srv.pin_memory(mid)
        assert mid in srv._load_meta()["pinned"]

    try:
        res = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
    finally:
        if change == "pinned":
            srv.unpin_memory(mid)
    assert srv._memory_text(mid) == text
    if change == "unchanged":
        assert res["ok"] and res["status"] == "applied"
        assert srv._load_meta()["status"][mid] == "retired"
    else:
        assert not res["ok"] and res["status"] == "stale", res
        assert srv._get_aux().get_proposal(pid)["status"] == "stale"
        assert mid not in srv._load_meta()["status"]
        assert not srv._get_aux().oplog(pid)
        if change == "extend":
            assert mid in _ids(srv.recall_context(text, user_id=uid))


def test_rename_statement_becomes_alias_proposal(srv):
    uid = "v2_alias_prop"
    _seed(srv, uid)
    srv.add_memory("chore: rebrand omicron-old -> omicron-prime", user_id=uid)
    props = srv.propose_consolidation(user_id=uid, kinds="project_alias").structured_content
    p = [x for x in props["proposals"] if x["action"].get("project") == "omicron-prime"][0]
    assert p["action"]["aliases"] == ["omicron-old"]
    assert srv._projects.resolve("omicron-old")[0] == "omicron-old"     # not applied yet
    srv.review_consolidation(p["id"], "approve", user_id=uid)
    assert srv._projects.resolve("omicron-old")[0] == "omicron-prime"
    rv = srv.review_consolidation(p["id"], "revert", user_id=uid).structured_content
    assert rv["ok"] and rv["status"] == "reverted"
    assert srv._projects.resolve("omicron-old")[0] == "omicron-old"


@pytest.mark.parametrize("change", ["project", "alias", "shared_tags"])
def test_alias_revert_preserves_later_project_changes(srv, tmp_path, monkeypatch, change):
    # a revert must not restore an old projects.json over changes made after the approval
    monkeypatch.setattr(srv, "_projects", srv.Projects(str(tmp_path / "projects.json")))
    uid = "v2_alias_drift_" + change
    srv.add_memory("chore: rebrand coral-old -> coral-prime", user_id=uid)
    props = srv.propose_consolidation(user_id=uid, kinds="project_alias").structured_content
    pid = next(p["id"] for p in props["proposals"] if p["action"].get("project") == "coral-prime")
    assert srv.review_consolidation(pid, "approve", user_id=uid).structured_content["ok"]
    assert srv._projects.resolve("coral-old")[0] == "coral-prime"
    applied = srv._projects.data()
    if change == "project":
        srv.project_aliases("pearl-app", "pearl-old")
    elif change == "alias":
        srv.project_aliases("coral-prime", "coral-old,coral-cli")
    else:
        srv.project_aliases(shared_tags="infra,operations")
    later = srv._projects.data()
    assert later != applied

    rv = srv.review_consolidation(pid, "revert", user_id=uid).structured_content
    assert srv._projects.data() == later, rv
    assert not rv["ok"] and rv["status"] == "applied"
    assert [e["op"] for e in srv._get_aux().oplog(pid)] == ["apply"]


@pytest.mark.parametrize("change", ["edited", "deleted", "retired", "unchanged"])
def test_alias_proposal_rechecks_its_rename_statement(srv, tmp_path, monkeypatch, change):
    # approval re-checks the rename statement the alias proposal was made from
    monkeypatch.setattr(srv, "_projects", srv.Projects(str(tmp_path / "projects.json")))
    uid = "v2_alias_evidence_" + change
    ev = _id(srv.add_memory("chore: rebrand kelp-old -> kelp-prime", user_id=uid))
    props = srv.propose_consolidation(user_id=uid, kinds="project_alias").structured_content
    pid = next(p["id"] for p in props["proposals"] if p["action"].get("project") == "kelp-prime")
    if change == "edited":
        srv.update_memory(ev, "chore: rebrand kelp-old -> kelp-next")
    elif change == "deleted":
        srv.delete_memory(ev)
    elif change == "retired":
        srv.set_status(ev, "retired")

    res = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
    if change == "unchanged":
        assert res["ok"] and res["status"] == "applied"
        assert srv._projects.resolve("kelp-old")[0] == "kelp-prime"
    else:
        assert not res["ok"] and res["status"] == "stale", res
        assert srv._get_aux().get_proposal(pid)["status"] == "stale"
        assert srv._projects.data() == {"projects": {}}
        assert not srv._get_aux().oplog(pid)


# ---- 6. relations ---------------------------------------------------------------------

def test_multi_hop_recall_and_evidence_lifecycle(srv):
    uid = "v2_graph"
    _seed(srv, uid)
    srv.project_aliases("beta-recall", "beta-mcp")
    a = _id(srv.add_memory("beta-mcp stores its vectors in the volume beta-vol", user_id=uid,
                           tags="beta-mcp"))
    b = _id(srv.add_memory("beta-vol 볼륨은 snap-job 작업이 매일 03:30에 NAS로 백업한다",
                           user_id=uid, tags="infra"))
    q = "beta-recall 벡터 저장소는 언제 백업돼?"

    def via_of_b():
        res = srv.recall_context(q, project="beta-recall", user_id=uid, explain=True)
        items = {it["id"]: it for it in res.structured_content["items"]}
        assert a in items or a2_ref[0] in items or not items
        return (items.get(b) or {}).get("via")
    a2_ref = [None]
    got = _ids(srv.recall_context(q, project="beta-recall", user_id=uid))
    assert a in got and b in got
    assert via_of_b() and "beta-vol" in via_of_b()           # reached through the chain
    # superseding the bridging memory breaks the chain (b may still match by itself)
    a2 = _id(srv.add_memory("beta-mcp moved its vectors to an in-memory index", user_id=uid,
                            tags="beta-mcp", supersedes=a))
    a2_ref[0] = a2
    assert via_of_b() is None
    srv.set_status(a, "")
    srv.delete_memory(a2)
    assert via_of_b() and "beta-vol" in via_of_b()


def test_explicit_relation_requires_evidence_and_hides_when_it_changes(srv):
    uid = "v2_rel"
    _seed(srv, uid)
    ev = _id(srv.add_memory("gamma-cms runs schema migrations with alembic", user_id=uid,
                            tags="gamma-cms"))
    bad = srv.add_relation("gamma-cms", "migrates_with", "alembic", "", user_id=uid)
    assert bad.structured_content["ok"] is False
    stranger = srv.add_relation("gamma-cms", "migrates_with", "alembic", ev, user_id="v2_rel_x")
    assert stranger.structured_content["ok"] is False             # another user's memory
    ok = srv.add_relation("gamma-cms", "migrates_with", "alembic", ev, user_id=uid)
    assert ok.structured_content["ok"]

    def explicit_edges():
        res = srv.explore_relations("gamma-cms", user_id=uid).structured_content
        return [e for e in res["edges"] if e["kind"] == "explicit"]
    assert explicit_edges()
    srv.update_memory(ev, "gamma-cms runs schema migrations with a custom script")
    assert explicit_edges() == []                                 # evidence text changed
    srv.restore_memory(ev, 1)                                     # back to the stated text
    assert explicit_edges()
    srv.delete_memory(ev)
    assert explicit_edges() == []
    out = srv.restore_memory(ev, 1)                               # re-added as a NEW id
    assert "re-added" in out and explicit_edges()                 # evidence re-linked


# ---- 7. feedback ------------------------------------------------------------------------

def _feedback_setup(srv, uid):
    _seed(srv, uid)
    srv.project_aliases("eta-svc", "eta-old")
    x = _id(srv.add_memory("eta-svc cache is Redis with a 30 minute TTL", user_id=uid,
                           tags="eta-svc"))
    y = _id(srv.add_memory("eta-svc page cache uses Varnish in front of nginx", user_id=uid,
                           tags="eta-svc"))
    return x, y


def test_irrelevant_feedback_is_scoped_bounded_and_withdrawable(srv):
    uid = "v2_fb"
    x, y = _feedback_setup(srv, uid)
    q = "eta-svc cache"

    def order(query=q, project="eta-svc", user=uid):
        return _ids(srv.recall_context(query, project=project, user_id=user))

    def score(mid, query=q, project="eta-svc"):
        res = srv.recall_context(query, project=project, user_id=uid).structured_content
        return {it["id"]: it["score"] for it in res["items"]}.get(mid)
    first = order()[0]
    assert len(order()) >= 2
    other_q = score(x, "eta-svc 캐시 TTL")
    s0 = score(first)
    fb = srv.memory_feedback(first, "irrelevant", query=q, project="eta-svc", user_id=uid)
    assert fb.structured_content["ok"]
    s1 = score(first)
    assert s1 < s0 and first in order()                            # demoted, not hidden
    assert order()[0] != first                                     # the other one leads now
    assert score(x, "eta-svc 캐시 TTL") == other_q                  # other question unaffected
    srv.memory_feedback(first, "irrelevant", query=q, project="other-proj", user_id=uid)
    assert score(first) == s1                                      # other scope: no effect
    rows_before = len(srv._get_aux().list_feedback(uid))
    order()
    srv.search_memories(q, user_id=uid)
    assert len(srv._get_aux().list_feedback(uid)) == rows_before   # reads are not feedback
    srv.memory_feedback(first, "withdraw", feedback_id=fb.structured_content["feedback_id"],
                        user_id=uid)
    assert score(first) == s0 and order()[0] == first


def test_feedback_is_user_isolated_and_persists_across_restart(srv):
    uid = "v2_fb2"
    x, y = _feedback_setup(srv, uid)
    other = srv.memory_feedback(x, "wrong", user_id="v2_fb2_intruder")
    assert other.structured_content["ok"] is False
    q = "eta-svc cache"
    before = _ids(srv.recall_context(q, project="eta-svc", user_id=uid))
    srv.memory_feedback(before[0], "wrong", user_id=uid, note="stale")
    after = _ids(srv.recall_context(q, project="eta-svc", user_id=uid))
    assert after[0] != before[0]
    # "restart": drop the open handle and reopen the aux DB from disk
    srv._aux.close()
    srv._aux, srv._aux_error = None, None
    assert _ids(srv.recall_context(q, project="eta-svc", user_id=uid))[0] == after[0]
    # correcting the memory text lifts the 'wrong' flag (feedback is version-bound)
    srv.update_memory(before[0], srv._memory_text(before[0]) + " (verified)")
    assert _ids(srv.recall_context(q, project="eta-svc", user_id=uid))[0] == before[0]


def test_useful_feedback_cannot_make_an_irrelevant_memory_appear(srv):
    uid = "v2_fb3"
    x, y = _feedback_setup(srv, uid)
    unrelated = _id(srv.add_memory("eta-svc team lunch is on Thursdays", user_id=uid,
                                   tags="eta-svc"))
    q = "eta-svc cache 설정"
    srv.memory_feedback(unrelated, "useful", query=q, project="eta-svc", user_id=uid)
    assert unrelated not in _ids(srv.recall_context(q, project="eta-svc", user_id=uid))


def test_feedback_guards(srv, monkeypatch):
    uid = "v2_fb4"
    x, _ = _feedback_setup(srv, uid)
    assert srv.memory_feedback(x, "useful", user_id=uid).structured_content["ok"] is False
    assert srv.memory_feedback(x, "great", query="q", user_id=uid).structured_content["ok"] is False
    monkeypatch.setattr(srv, "_FEEDBACK_MAX_PER_MEMORY", 2)
    srv.memory_feedback(x, "useful", query="eta-svc cache a", user_id=uid)
    srv.memory_feedback(x, "useful", query="eta-svc ttl b", user_id=uid)
    capped = srv.memory_feedback(x, "useful", query="eta-svc redis c", user_id=uid)
    assert capped.structured_content["action"] == "refused"


def test_correction_feedback_goes_through_a_proposal(srv):
    uid = "v2_fb5"
    x, _ = _feedback_setup(srv, uid)
    fb = srv.memory_feedback(x, "correction", correction="eta-svc cache is Redis with a 10 "
                             "minute TTL", user_id=uid).structured_content
    pid = fb["proposal_id"]
    assert pid and srv._load_meta()["status"].get(x) is None       # nothing changed yet
    res = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
    assert res["ok"] and srv._load_meta()["status"].get(x) == "superseded"
    got = _ids(srv.recall_context("eta-svc cache TTL", project="eta-svc", user_id=uid))
    assert got and srv._memory_text(got[0]).endswith("10 minute TTL")
    srv.review_consolidation(pid, "revert", user_id=uid)
    assert srv._load_meta()["status"].get(x) is None
    assert x in _ids(srv.recall_context("eta-svc cache TTL", project="eta-svc", user_id=uid))


@pytest.mark.parametrize("case,fields,current", [
    ("expired", {"valid_from": "2001-01-01", "valid_to": "2001-02-01", "layer": "working"}, False),
    ("future", {"valid_from": "2099-01-01"}, False),
    ("temporary", {"layer": "working"}, True),
    ("default", {}, True),
])
def test_correction_preserves_lifecycle(srv, case, fields, current):
    uid = "v2_correct_time_" + case
    old = _id(srv.add_memory("Nimbus queue uses RabbitMQ", user_id=uid, **fields))
    before = srv.interval(old, srv._load_meta(), srv._corpus(uid).created)
    fb = srv.memory_feedback(old, "correction", correction="Nimbus queue uses Redis", user_id=uid)
    pid = fb.structured_content["proposal_id"]
    assert srv.review_consolidation(pid, "approve", user_id=uid).structured_content["ok"]
    meta = srv._load_meta()
    new = next(mid for mid, rel in meta["supersedes"].items() if old in rel["replaces"])
    assert meta["status"][old] == "superseded" and new not in meta["status"]
    assert meta["layers"].get(new) == meta["layers"].get(old)
    if case == "temporary":  # a new storage timestamp must not restart the working TTL
        assert srv.interval(new, meta, srv._corpus(uid).created)[:2] == before[:2]
    else:
        assert meta["validity"].get(new) == meta["validity"].get(old)
    assert (new in _ids(srv.recall_context("Nimbus queue", user_id=uid))) == current
    assert (new in srv.search_memories("Nimbus queue", user_id=uid)) == current


@pytest.mark.parametrize("tags,mem_type", [
    ("alpha", None), (None, "decision"), ("alpha", "decision"), ("", None), (None, ""), ("", ""),
])
def test_correction_uses_current_tags_and_type(srv, tags, mem_type):
    uid = f"v2_correct_meta_{tags}_{mem_type}"
    old = _id(srv.add_memory("Nimbus queue uses RabbitMQ", user_id=uid, tags="beta",
                             mem_type="fact"))
    fb = srv.memory_feedback(old, "correction", correction="Nimbus queue uses Redis", user_id=uid)
    pid = fb.structured_content["proposal_id"]
    if tags is not None:
        srv.tag_memory(old, tags)
    if mem_type is not None:
        srv.set_memory_type(old, mem_type)
    assert srv.review_consolidation(pid, "approve", user_id=uid).structured_content["ok"]
    meta = srv._load_meta()
    new = next(mid for mid, rel in meta["supersedes"].items() if old in rel["replaces"])
    assert meta["tags"].get(new) == meta["tags"].get(old)
    assert meta["types"].get(new) == meta["types"].get(old)
    if tags == "alpha":
        assert new in _ids(srv.recall_context("Nimbus queue", user_id=uid, project="alpha"))
        assert f"[id: {new}] (weak match, outside the scope)" in srv.search_memories(
            "Nimbus queue", user_id=uid, project="beta")


def test_correction_lookup_failure_is_retryable(srv, monkeypatch):
    uid = "v2_correct_retry"
    old = _id(srv.add_memory("Nimbus queue uses RabbitMQ", user_id=uid, layer="working"))
    fb = srv.memory_feedback(old, "correction", correction="Nimbus queue uses Redis", user_id=uid)
    pid = fb.structured_content["proposal_id"]
    get = srv.m.vector_store.get
    reads = 0

    def flaky_get(mid):
        nonlocal reads
        if mid == old:
            reads += 1
            if reads == 3:  # fingerprint and snapshot succeed, then the owner/TTL read fails
                raise TimeoutError("private store detail")
        return get(mid)

    with monkeypatch.context() as patch:
        patch.setattr(srv.m.vector_store, "get", flaky_get)
        res = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
    assert not res["ok"] and res["status"] == "pending" and not res["changes"]
    assert "private store detail" not in res["message"]
    assert not srv._get_aux().oplog(pid) and old not in srv._load_meta()["status"]
    assert srv.review_consolidation(pid, "approve", user_id=uid).structured_content["ok"]
    assert len(srv._get_all(uid)) == 2 and len(srv._get_aux().oplog(pid)) == 1


def test_revised_correction_replaces_the_pending_proposal(srv):
    # a corrected correction is proposed; only the latest one stays approvable
    uid = "v2_fb_revise"
    x = _id(srv.add_memory("theta-api keeps user sessions in Memcached", user_id=uid,
                           tags="theta-api"))
    aux = srv._get_aux()

    def correct(text):
        return srv.memory_feedback(x, "correction", correction=text,
                                   user_id=uid).structured_content

    def pending_corrections():
        props = srv.propose_consolidation(user_id=uid, analyze=False).structured_content
        return [p["id"] for p in props["proposals"] if p["kind"] == "correction"]

    first = correct("theta-api keeps user sessions in Redis")["proposal_id"]
    revised = correct("theta-api keeps user sessions in Redis with a 30 minute TTL")["proposal_id"]
    assert first and revised and revised != first
    assert aux.get_proposal(revised)["action"]["text"].endswith("30 minute TTL")
    assert pending_corrections() == [revised]
    assert aux.get_proposal(first)["status"] == "stale"
    assert correct("theta-api keeps user sessions in Redis with a 30 minute TTL")[
        "proposal_id"] == revised                        # the same text again: same proposal
    assert pending_corrections() == [revised]
    assert correct("theta-api keeps user sessions in Redis")["proposal_id"] == first
    assert pending_corrections() == [first]              # back to the first text
    assert srv.review_consolidation(revised, "approve", user_id=uid).structured_content[
        "status"] == "stale"
    res = srv.review_consolidation(first, "approve", user_id=uid).structured_content
    assert res["ok"] and res["status"] == "applied"
    assert srv._load_meta()["status"].get(x) == "superseded"


@pytest.mark.parametrize("query", ["", "where are user sessions kept"])
def test_correction_of_a_replaced_memory_is_not_applied(srv, query):
    # once a correction replaced the memory, a later one sent for the old memory goes
    # stale instead of adding a second corrected version next to the first
    uid = "v2_fb_replaced_" + ("same" if not query else "other")
    x = _id(srv.add_memory("iota-api keeps user sessions in Memcached", user_id=uid,
                           tags="iota-api"))
    first = srv.memory_feedback(x, "correction", correction="iota-api keeps user sessions in "
                                "Redis", user_id=uid).structured_content["proposal_id"]
    assert srv.review_consolidation(first, "approve", user_id=uid).structured_content["ok"]
    n = len(srv._get_all(uid))
    later = srv.memory_feedback(x, "correction", query=query, correction="iota-api keeps user "
                                "sessions in Redis with a 30 minute TTL",
                                user_id=uid).structured_content["proposal_id"]
    res = srv.review_consolidation(later, "approve", user_id=uid).structured_content
    assert not res["ok"] and res["status"] == "stale", res
    assert len(srv._get_all(uid)) == n and not srv._get_aux().oplog(later)


def test_degraded_mode_without_aux_keeps_recall_working(srv, monkeypatch):
    uid = "v2_degraded"
    x, _ = _feedback_setup(srv, uid)
    monkeypatch.setattr(srv, "_aux", None)
    monkeypatch.setattr(srv, "_aux_error", "simulated corrupt file")
    assert x in _ids(srv.recall_context("eta-svc cache TTL", project="eta-svc", user_id=uid))
    fb = srv.memory_feedback(x, "wrong", user_id=uid).structured_content
    assert fb["ok"] is False and "unavailable" in fb["message"]


@pytest.mark.parametrize("bad", ["2026/01/01", "yesterday"])
def test_bad_as_of_is_rejected(srv, bad):
    out = srv.search_memories("anything", user_id="v2_bad", as_of=bad)
    assert out.startswith("❌")
