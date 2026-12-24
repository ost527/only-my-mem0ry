"""What the server answers when the answer is not obvious, and which facts it presents as
current: on the real server and a throwaway store (see conftest.py)."""
import re
import json
import datetime

import pytest

from test_integration_v2 import _id, _ids, _seed

_LIST_ID = re.compile(r"\[id: ([0-9a-f-]{36})\]")


def _day(n):
    return (datetime.date.today() + datetime.timedelta(days=n)).isoformat()


def _add(srv, uid, text, days_ago=0, **kw):
    mid = _id(srv.add_memory(text, user_id=uid, **kw))
    if days_ago:
        col = srv.m.vector_store.collection
        payload = dict(col.get(ids=[mid], include=["metadatas"])["metadatas"][0])
        born = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)
        payload["created_at"] = born.isoformat()
        col.update(ids=[mid], metadatas=[payload])
        srv._store_changed()
    return mid


def _text(res):
    return res if isinstance(res, str) else res.content[0].text


def _call(prompt_or_resource):
    return getattr(prompt_or_resource, "fn", prompt_or_resource)


# ---- a stored fact is never called "not stored" --------------------------------------

_HARD = [      # a fact, and a question that shares hardly a word with it or is in the other language
    ("백업 NAS는 2층 서버실에 있다", "which floor is the NAS on?"),
    ("사용자는 새우 알레르기가 있다", "do I have any food allergies?"),
    ("Customer data must stay in the Seoul region", "고객 데이터 리전 제한 있어?"),
    ("The monthly report goes to Minji in accounting", "월간 보고서 누구한테 보내?"),
    ("Passwords are hashed with argon2id", "비밀번호 해시 뭐 써?"),
    ("쿠폰 코드는 대문자 8자리로 만든다", "how are coupon codes formatted?"),
    ("회의실 예약은 구글 캘린더로 한다", "회의실 잡으려면 어디로 가?"),
]


@pytest.mark.parametrize("filled", [False, True], ids=["small_store", "filled_store"])
def test_a_stored_fact_is_shown_at_least_as_a_weak_match(srv, filled):
    uid = f"ans_hard_{filled}"
    if filled:
        _seed(srv, uid)
    ids = [_add(srv, uid, fact) for fact, _ in _HARD]
    for mid, (fact, q) in zip(ids, _HARD):
        r = srv.recall_context(q, user_id=uid)
        assert mid in _ids(r), (q, r.content[0].text)
        assert mid in srv.search_memories(q, user_id=uid), q
        assert "not stored rather than" not in r.content[0].text


def test_two_facts_of_which_one_changed_are_both_found(srv):
    # the gate let neither through: recall said that nothing was stored
    uid = "ans_monday"
    text = "The gateway backup job for enterprise accounts runs every {} night on the main server"
    ids = {_add(srv, uid, text.format(day)) for day in ("Monday", "Tuesday")}
    q = "gateway backup job은 무슨 요일에 돌아?"
    assert set(_ids(srv.recall_context(q, user_id=uid))) == ids
    assert set(_LIST_ID.findall(srv.search_memories(q, user_id=uid))) == ids


def test_the_closest_ones_are_marked_short_and_different(srv):
    uid = "ans_closest"
    _seed(srv, uid)
    for _ in range(6):
        _add(srv, uid, "창고 열쇠는 관리실 두 번째 서랍에 있다", force=True)
    _add(srv, uid, "분기 보고서 양식은 회계팀 폴더에 있다. " + "항목마다 담당자가 서명한다. " * 60)
    r = srv.recall_context("보일러 점검 업체 연락처 알려줘", user_id=uid)
    data = r.structured_content
    assert data["no_answer"] is True and 1 < len(data["items"]) <= 3
    assert {it["match"] for it in data["items"]} == {"weak"}
    texts = [it["text"] for it in data["items"]]
    assert len(set(texts)) == len(texts)                      # copies do not take the places
    assert all(srv.estimate_tokens(t) <= 95 for t in texts)
    for budget in (60, 150, 400):
        data = srv.recall_context("보일러 점검 업체 연락처 알려줘", user_id=uid,
                                  token_budget=budget).structured_content
        assert data["budget"]["used_estimate"] <= budget or not data["items"]
    used = set(srv._meta_view()["access"])                    # shown for want of better: no use
    assert not used & {it["id"] for it in r.structured_content["items"]}


def test_a_copy_that_is_met_twice_is_named_once(srv, monkeypatch):
    """The copies of a weak match can both share a word with the question and stand out by
    meaning, so they are met in both lists that weak matches come from."""
    uid = "ans_copies"
    _seed(srv, uid)
    door = _add(srv, uid, "온실 출입 암호는 주방 게시판에 적혀 있다")
    copies = {_add(srv, uid, "온실 물은 겨울에 사흘마다 준다", force=True) for _ in range(3)}
    monkeypatch.setattr(srv, "_dense_scores", lambda c, *_: [
        .95 if i == door else .8205 if i in copies else .8 for i in c.ids])
    r = srv.recall_context("온실 출입 암호가 적힌 게시판 위치랑 담당 직원 연락처, 교체 날짜 알려줘", user_id=uid)
    strong, weak = r.structured_content["items"][:2]
    assert strong["id"] == door and weak["match"] == "weak"
    assert sorted([weak["id"], *weak["duplicates"]]) == sorted(copies)


_AURORA = [
    "오로라 프로젝트 담당자는 지훈이다", "오로라 계약 기간은 2027년 3월까지다", "Aurora invoices are sent on the 25th",
    "오로라 요구사항 문서는 구글 드라이브에 있다", "Aurora's brand color is #2F6FED",
    "오로라 주간 회의는 목요일 오후 4시다", "The Aurora app supports iOS 17 and later",
    "오로라 서버는 AWS 서울 리전에 있다", "Aurora bug reports come in through Linear",
    "오로라 결제는 토스페이먼츠를 쓴다"]


@pytest.mark.parametrize("filled", [False, True], ids=["small_store", "filled_store"])
def test_strong_matches_that_miss_the_point_are_not_the_whole_answer(srv, filled):
    """Notes in the language of the question name its subject and clear the bar, while the
    answer is written in the other language: its best note is added as a weak match."""
    uid = f"ans_subject_{filled}"
    if filled:
        _seed(srv, uid)
    ids = {t: _add(srv, uid, t) for t in _AURORA}
    for q, n in (("오로라 청구서는 언제 보내?", 2), ("오로라 버그는 어디로 접수돼?", 8),
                 ("aurora contract end date", 1)):
        items = srv.recall_context(q, user_id=uid).structured_content["items"]
        match = {it["id"]: it["match"] for it in items}
        assert match.get(ids[_AURORA[n]]), (q, [(it["text"], it["match"]) for it in items])
        assert ids[_AURORA[n]] in srv.search_memories(q, user_id=uid), q
        order = [it["match"] == "weak" for it in items]
        assert order == sorted(order)                         # after the strong ones
    # one that says most of what was asked is enough
    r = srv.recall_context("오로라 주간 회의 요일과 시간", user_id=uid).structured_content
    assert r["items"][0]["id"] == ids[_AURORA[5]] and not r["no_answer"]
    assert not [it for it in r["items"] if it["match"] == "weak" and it["text"].isascii()]


def test_the_word_user_alone_is_no_strong_match(srv):
    uid = "ans_owner"
    _seed(srv, uid)
    for t in ("사용자는 새우 알레르기가 있다", "사용자의 딸 이름은 서연이다", "The user prefers short answers",
              "The user lives in Daejeon", "사용자는 커밋 메시지를 한국어로 쓴다"):
        _add(srv, uid, t)
    bike = _add(srv, uid, "사용자의 자전거는 파란색 브롬톤이다")
    for q in ("user blood type", "사용자 혈액형", "user birthday", "사용자 생일이 언제야?"):
        assert srv.recall_context(q, user_id=uid).structured_content["no_answer"] is True, q
    r = srv.recall_context("사용자 자전거 색", user_id=uid).structured_content
    assert not r["no_answer"] and r["items"][0]["id"] == bike


def test_the_answer_prompt_keeps_the_weak_mark(srv):
    uid = "ans_prompt"
    for t in ("DB 비밀번호는 Infra 보관함에 있다", "프론트엔드 배포는 목요일 오후에 한다", "강아지 이름은 비스킷이다"):
        _add(srv, uid, t)
    out = srv._answer_context("와이파이 이름이 뭐야?", uid=uid)
    assert "(weak match)" in out and "no_answer" in out and "do NOT guess" in out
    out = srv._answer_context("프론트엔드 배포는 언제 해?", uid=uid)
    assert "no_answer" not in out and "목요일 오후" in out


# ---- what a scope, a filter or time leaves out ----------------------------------------

def test_a_memory_filed_under_an_area_is_not_hidden_by_the_project(srv):
    uid = "ans_area"
    _seed(srv, uid)
    area = {_add(srv, uid, t, tags=tag): q for t, tag, q in (
        ("로그인 토큰은 45분 뒤 만료된다", "auth", "로그인 토큰은 언제 만료돼?"),
        ("데이터베이스 백업은 매일 새벽 3시에 돌린다", "database", "데이터베이스 백업은 몇 시에 돌려?"),
        ("The invoice table is partitioned by month", "database", "how is the invoice table partitioned?"),
        ("Buttons use an 8px corner radius", "ui", "what corner radius do buttons use?"))}
    named = _add(srv, uid, "tern-shop의 배포 승인은 두 명이 한다", tags="release")
    for configured in (False, True):
        if configured:
            srv.project_aliases("tern-shop", "old-tern")
        for mid, q in area.items():
            r = srv.recall_context(q, project="tern-shop", user_id=uid)
            it = next(i for i in r.structured_content["items"] if i["id"] == mid)
            assert it["match"] == "weak" and it["outside_scope"] and it["tags"], q
            assert f"[id: {mid}] (weak match, outside the scope)" in srv.search_memories(
                q, project="tern-shop", user_id=uid)
        # whatever its tag, a memory that names the project belongs to it
        r = srv.recall_context("배포 승인은 몇 명이 해?", project="tern-shop", user_id=uid)
        assert r.structured_content["items"][0]["id"] == named and not r.structured_content["no_answer"]
        q = "tern-shop 데이터베이스 백업은 몇 시에 돌려?"            # the scope named in the question
        assert next(iter(area)) and [m for m, x in area.items() if x[:4] in q][0] in _ids(
            srv.recall_context(q, user_id=uid))
    late = _add(srv, uid, "tern-shop의 장애 알림은 온콜 담당에게 간다", tags="ops")     # stored after the look-up
    r = srv.recall_context("장애 알림은 누구한테 가?", project="tern-shop", user_id=uid).structured_content
    assert not r["no_answer"] and r["items"][0]["id"] == late


def test_another_configured_project_is_told_but_not_shown(srv):
    uid = "ans_foreign"
    _seed(srv, uid)
    srv.project_aliases("heron-api", "old-heron")
    srv.project_aliases("ibis-web", "ibis-old")
    theirs = _add(srv, uid, "결제 화면의 최대 시도 횟수는 7번이다", tags="ibis-old")
    for r in (srv.recall_context("결제 화면 최대 시도 횟수", project="heron-api", user_id=uid),
              srv.recall_context("heron-api 결제 화면 최대 시도 횟수", user_id=uid)):
        text, data = r.content[0].text, r.structured_content
        assert theirs not in text and "7번" not in text + json.dumps(data, ensure_ascii=False)
        assert data["left_out"] == {"count": 1, "reasons": {"scope": 1}, "tags": {"ibis-old": 1}}
        assert "ibis-old 1" in text and "not stored rather than" not in text
    mine = _add(srv, uid, "heron-api 결제 화면의 최대 시도 횟수는 3번이다", tags="heron-api")
    r = srv.recall_context("결제 화면 최대 시도 횟수", project="heron-api", user_id=uid)
    assert _ids(r)[0] == mine and r.structured_content["left_out"]["count"] == 1
    assert "left out" not in r.content[0].text                  # an answer: no line for the rest


@pytest.mark.parametrize("why", ["mem_type", "tags", "retired", "expired", "not_started", "superseded"])
def test_an_empty_answer_says_what_was_left_out(srv, why):
    uid = "ans_left_" + why
    mid = _add(srv, uid, "택배 수령 장소는 1층 로비 안내 데스크다")
    q, kw, current = "택배 수령 장소는 어디야?", {}, None
    if why == "mem_type":
        kw = {"mem_type": "decision"}
    elif why == "tags":
        kw = {"tags": "없는-태그"}
    elif why == "retired":
        srv.set_status(mid, "retired")
    elif why == "superseded":
        current = _add(srv, uid, "사내 카페는 주말에 쉰다", supersedes=mid)
    else:
        srv.set_validity(mid, **({"valid_to": _day(-1)} if why == "expired" else {"valid_from": _day(9)}))
    r = srv.recall_context(q, user_id=uid, **kw)
    assert mid not in _ids(r) and r.structured_content["left_out"]["reasons"] == {why: 1}
    for text in (r.content[0].text, srv.search_memories(q, user_id=uid, **kw)):
        assert 'Do not call it "not stored"' in text and "not stored rather than" not in text
    if not kw:                                            # the way it names does show them
        assert mid in _ids(srv.recall_context(q, user_id=uid, include_superseded=True))
    assert current is None or current in srv.search_memories("사내 카페", user_id=uid)


def test_a_relation_walk_says_what_the_scope_left_out(srv):
    uid = "ans_relations"
    mid = _add(srv, uid, "vault-sync writes to the osprey-bucket every hour", tags="crow-ops")
    srv.add_relation("vault-sync", "writes_to", "osprey-bucket", mid, user_id=uid)
    srv.project_aliases("crow-ops", "old-crow")
    r = srv.explore_relations("vault-sync", user_id=uid, project="lark-web")
    assert r.structured_content["edges"] == []
    assert r.structured_content["left_out"]["tags"] == {"crow-ops": 1} and "left out" in _text(r)
    srv.update_memory(mid, "vault-sync writes to the osprey-bucket every day")
    assert "changed since" in _text(srv.explore_relations("vault-sync", user_id=uid))


def test_no_analysis_of_a_large_store_is_said(srv, monkeypatch):
    uid = "ans_large"
    for t in ("배포 승인은 두 사람이 한다", "배포 승인은 두 사람이 한다."):
        _add(srv, uid, t, force=True)
    p, = srv.propose_consolidation(user_id=uid).structured_content["proposals"]
    monkeypatch.setattr(srv, "_DUP_MAX_DOCS", 1)
    r = srv.propose_consolidation(user_id=uid)
    assert "were not looked for" in _text(r) and "merge_duplicates" in r.structured_content["not_analyzed"]
    assert [q["id"] for q in r.structured_content["proposals"]] == [p["id"]]      # and not withdrawn


# ---- when a fact held ------------------------------------------------------------------

def test_a_fact_that_had_ended_is_found_by_date(srv):
    uid = "val_ended"
    mid = _add(srv, uid, "테넌트 포털 주소는 portal-a.example이다", valid_to=_day(-30))
    q = "테넌트 포털 주소가 뭐야?"
    assert mid in _ids(srv.recall_context(q, user_id=uid, as_of=_day(-31)))
    assert mid in srv.search_memories(q, user_id=uid, as_of=_day(-31))
    assert mid not in _ids(srv.recall_context(q, user_id=uid, as_of=_day(-30)))
    assert mid not in _ids(srv.recall_context(q, user_id=uid))


def test_set_validity_changes_only_the_given_side(srv):
    uid = "val_sides"
    mid = _add(srv, uid, "주차장 코드 담당은 도윤이다", valid_from=_day(-300))
    q = "주차장 코드 담당은 누구야?"
    out = srv.set_validity(mid, valid_to=_day(-100))
    assert "Not in normal recall now" in out
    assert srv._load_meta()["validity"][mid] == {"from": _day(-300), "to": _day(-100)}
    assert mid in _ids(srv.recall_context(q, user_id=uid, as_of=_day(-200)))
    refused = srv.set_validity(mid, valid_from=_day(-50))
    assert "must be after" in refused and "valid_to was set before" in refused
    srv.set_validity(mid, valid_from="none")
    assert srv._load_meta()["validity"][mid] == {"to": _day(-100)}
    srv.set_validity(mid)
    assert mid not in srv._load_meta()["validity"]
    assert mid in _ids(srv.recall_context(q, user_id=uid))


def test_a_set_end_does_not_outlive_the_replacement(srv):
    uid = "val_wifi"
    old = _add(srv, uid, "사무실 와이파이 담당은 준이다", 90, valid_from=_day(-90), valid_to=_day(300))
    new = _add(srv, uid, "사무실 와이파이 담당은 소라다", 40)
    srv.supersede_memory(new, old)
    q = "사무실 와이파이 담당이 누구야?"
    assert _ids(srv.recall_context(q, user_id=uid, as_of=_day(-20))) == [new]
    assert _ids(srv.recall_context(q, user_id=uid, as_of=_day(-60))) == [old]


def test_going_back_to_an_earlier_decision(srv):
    uid = "val_back"
    a, b, c = (_add(srv, uid, f"캐시 서버는 {name}로 정했다", days) for name, days in
               (("Redis", 90), ("Memcached", 60), ("Valkey", 30)))
    q = "캐시 서버는 뭘로 정했어?"
    srv.supersede_memory(b, a)
    out = srv.supersede_memory(a, b, "되돌림")
    assert "current again" in out and _ids(srv.recall_context(q, user_id=uid))[0] == a
    assert b not in _ids(srv.recall_context(q, user_id=uid))
    assert "superseded by" not in _text(srv.get_memories(a, user_id=uid))
    assert b in _ids(srv.recall_context(q, user_id=uid, as_of=_day(-40)))
    assert a not in _ids(srv.recall_context(q, user_id=uid, as_of=_day(-40)))    # replaced then
    srv.supersede_memory(b, a)
    srv.supersede_memory(c, b)
    refused = srv.supersede_memory(a, b)
    assert "Nothing changed" in refused and c in refused
    srv.supersede_memory(a, c)
    assert _ids(srv.recall_context(q, user_id=uid)) == [a]


@pytest.mark.parametrize("state", ["retired", "expired", "not_started"])
def test_a_memory_that_does_not_hold_replaces_nothing(srv, state):
    uid = "val_blocked_" + state
    old = _add(srv, uid, "회의실 예약은 구글 캘린더로 한다")
    new = _add(srv, uid, "회의실 예약은 아웃룩으로 한다")
    window = {"expired": {"valid_to": _day(-1)}, "not_started": {"valid_from": _day(20)}}.get(state)
    if window:
        srv.set_validity(new, **window)
    else:
        srv.set_status(new, "retired")
    before = json.dumps(srv._load_meta(), sort_keys=True)
    assert "Nothing changed" in srv.supersede_memory(new, old)
    assert json.dumps(srv._load_meta(), sort_keys=True) == before
    q = "회의실 예약은 어떻게 해?"
    assert _ids(srv.recall_context(q, user_id=uid)) == [old]
    if window:
        out = srv.add_memory("회의실 예약은 노션으로 한다", user_id=uid, supersedes=old, **window)
        assert out.startswith("❌ Nothing stored") and "노션" not in srv.list_memories(user_id=uid)


def test_the_lean_tool_set_is_not_told_to_set_dates(srv, monkeypatch):
    uid = "val_lean"
    old = _add(srv, uid, "구독 요금은 월 9천 원이다")
    ended = _add(srv, uid, "구독 요금은 월 8천 원이다", valid_to=_day(-3))
    later = _add(srv, uid, "구독 요금은 월 1만 2천 원이다", valid_from=_day(9))
    answers = {}
    for tools in ("full", "lean"):
        monkeypatch.setattr(srv, "_TOOLSET", tools)
        answers[tools] = [
            srv.supersede_memory(ended, old), srv.supersede_memory(later, old), srv.set_status(ended, "active"),
            srv.add_memory("구독 요금은 월 1만 원이다", user_id=uid, supersedes=old, valid_from=_day(5))]
    assert all("set_validity" in a for a in answers["full"])
    assert not [a for a in answers["lean"] if "set_validity" in a]
    monkeypatch.setattr(srv, "_DUP_GATE", True)
    for text in ("구독 요금은 월 8천 원이다", "구독 요금은 월 1만 2천 원이다"):
        out = srv.add_memory(text, user_id=uid)
        assert "Not stored" in out and "set_validity" not in out and "REPLACES" in out


def test_replacing_with_something_that_ends_is_said(srv):
    uid = "val_ends"
    old = _add(srv, uid, "배포 창구는 화요일이다")
    out = srv.add_memory("이번 달만 배포 창구는 수요일이다", user_id=uid, supersedes=old, valid_to=_day(20))
    assert "holds only until" in out and old in out
    out = srv.set_status(_id(out), "retired")
    assert "none of them is in normal recall" in out and old in out
    assert "is active again" in srv.set_status(old, "active")
    assert _ids(srv.recall_context("배포 창구는 언제야?", user_id=uid)) == [old]
    assert "superseded by" not in _text(srv.get_memories(old, user_id=uid))


def test_the_end_of_a_validity_is_shown_as_a_local_day(srv):
    uid = "val_local"
    mid = _add(srv, uid, "이번 주 온콜은 하린이다")
    end = datetime.datetime.combine(datetime.date.today() + datetime.timedelta(days=5),
                                    datetime.time(23, 30)).astimezone()
    srv.set_validity(mid, valid_to=end.astimezone(datetime.timezone(datetime.timedelta(hours=-11)))
                     .isoformat())
    other = _add(srv, uid, "지난 온콜은 도윤이다")
    srv.set_validity(other, valid_to=(end - datetime.timedelta(days=5, hours=-0.25)).astimezone(
        datetime.timezone(datetime.timedelta(hours=14))).isoformat())
    r = srv.get_memories(f"{mid} {other}", user_id=uid)
    assert [it["valid_to"][:10] for it in r.structured_content["items"]] == [_day(5), _day(0)]
    assert f"→{_day(5)})" in _text(r) and f"→{_day(0)})" in _text(r)


# ---- only what holds now is presented as current ---------------------------------------

def _core(srv):
    with open(srv.CORE_FILE, encoding="utf-8") as f:
        return f.read()


def test_core_memory_holds_only_what_holds_now(srv):
    uid = srv.DEFAULT_USER
    old = _add(srv, uid, "운영 DB 주소는 db-old.example이다")
    srv.pin_memory(old)
    try:
        assert "db-old" in _core(srv)
        out = srv.add_memory("운영 DB 주소는 db-new.example이다", user_id=uid, supersedes=old)
        new = _id(out)
        assert "db-old" not in _core(srv) and f"pin_memory('{new}')" in out
        shown = _call(srv.load_context)("운영 DB 주소")
        assert "db-new" in shown and "db-old" not in shown and f"pin_memory('{new}')" in shown
        assert f"pin_memory('{new}')" in _call(srv.memory_core)()
        srv.unpin_memory(old)
        srv.pin_memory(new)
        for change, back in ((lambda: srv.set_status(new, "retired"), lambda: srv.set_status(new, "active")),
                             (lambda: srv.set_validity(new, valid_to=_day(-1)), lambda: srv.set_validity(new)),
                             (lambda: srv.set_validity(new, valid_from=_day(3)), lambda: srv.set_validity(new))):
            assert "core memory leaves it out" in change() and "db-new" not in _core(srv)
            back()
            assert "db-new" in _core(srv)
        srv.set_validity(new, valid_to=_day(5))
        assert f"holds until {_day(5)}" in _core(srv)
        assert f"holds until {_day(5)}" in _call(srv.load_context)("")
        # what is left out does not use up the budget
        big = _add(srv, uid, "코어 한도 시험 " + "가" * (srv.CORE_BUDGET - 20))
        assert "budget exceeded" in srv.pin_memory(big)
        srv.set_status(new, "retired")
        assert "Pinned to core" in srv.pin_memory(big)
        assert "over its budget" in srv.set_status(new, "active")
        srv.unpin_memory(big)
    finally:
        for mid in list(srv._load_meta()["pinned"]):
            srv.unpin_memory(mid)


def test_a_match_in_core_memory_is_not_called_not_stored(srv):
    mid = _add(srv, srv.DEFAULT_USER, "사용자는 새우 알레르기가 있다")
    srv.pin_memory(mid)
    try:
        out = _call(srv.load_context)("do I have any food allergies?")
        assert f"[id: {mid}] (weak match)" in out, out
        out = _call(srv.load_context)("새우 알레르기")
        assert out.count(mid) == 1 and "is in the core memory above" in out, out
    finally:
        srv.unpin_memory(mid)


def test_a_corrected_pinned_memory_names_its_successor(srv):
    uid = "val_corrected"
    mid = _add(srv, uid, "송장 내보내기는 9시에 돈다")
    srv.pin_memory(mid)
    try:
        fb = srv.memory_feedback(mid, "correction", correction="송장 내보내기는 7시 반에 돈다", user_id=uid)
        out = _text(srv.review_consolidation(fb.structured_content["proposal_id"], "approve", user_id=uid))
        new = re.search(r"added ([0-9a-f-]{36})", out).group(1)
        assert f"pin_memory('{new}')" in out and "9시에" not in _core(srv)
    finally:
        srv.unpin_memory(mid)


def test_the_legacy_path_marks_what_does_not_hold(srv, monkeypatch):
    uid = srv.DEFAULT_USER
    old = _add(srv, uid, "문서 서버는 docs-old.example이다")
    new = _add(srv, uid, "문서 서버는 docs-new.example이다", supersedes=old)
    monkeypatch.setattr(srv, "_PIPELINE", "legacy")
    for out in (_call(srv.answer)("문서 서버 주소"), _call(srv.memory_search)("문서 서버 주소")):
        assert f"[id: {old}] ⚠️SUPERSEDED by {new}" in out and f"[id: {new}] 문서" in out
    assert old not in _call(srv.load_context)("문서 서버 주소")


def test_a_text_that_does_not_hold_is_marked_wherever_it_is_shown(srv):
    uid = srv.DEFAULT_USER
    old = _add(srv, uid, "사내 VPN 주소는 vpn-old.example이다")
    new = _add(srv, uid, "사내 VPN 주소는 vpn-new.example이다", supersedes=old)
    gone = _add(srv, uid, "이번 주는 사무실이 쉰다", valid_to=_day(-2))
    marks = {old: f"⚠️SUPERSEDED by {new}", gone: f"⌛EXPIRED {_day(-2)}"}
    outputs = {
        "list": srv.list_memories(), "all": _call(srv.memory_all)(),
        "curate": _call(srv.curate_memories)(),
        "search": srv.search_memories("사내 VPN 주소 사무실이 쉰다", include_superseded=True),
        "add": srv.add_memory("사내 VPN 주소는 vpn-x.example이고 이번 주는 사무실이 쉰다"),
    }
    for where, out in outputs.items():
        for mid, mark in marks.items():
            line = next(x for x in out.splitlines() if mid in x and ("vpn-old" in x or "쉰다" in x))
            assert mark in line, (where, line)
    assert marks[old] in srv.memory_history(old)
    r = srv.recall_context("사무실이 이번 주에 쉬어?", include_superseded=True)
    assert "⌛EXPIRED" in next(x for x in _text(r).splitlines() if gone in x)
    shown = _call(srv.load_context)("")                          # context is what holds now
    assert old not in shown and gone not in shown


def test_load_context_without_a_question_says_that_it_is_a_part(srv, monkeypatch):
    for n in range(4):
        _add(srv, srv.DEFAULT_USER, f"목록 시험 {n}번 기억", force=True)
    monkeypatch.setattr(srv, "SEARCH_TOPK", 3)
    out = _call(srv.load_context)("")
    assert re.search(r"The 3 newest of \d+ stored memories", out) and "목록 시험 3번 기억" in out
    assert out.count("- [id: ") == 3


# ---- proposals never offer to lose a fact ------------------------------------------------

_REPLACED = {
    "weekday": ("백업 작업은 매주 월요일 밤에 서버에서 실행된다", "백업 작업은 매주 화요일 밤에 서버에서 실행된다", "월요일 → 화요일"),
    "on_off": ("게이트웨이 원격 로그 수집은 켜져 있다", "게이트웨이 원격 로그 수집은 꺼져 있다", "켜져 → 꺼져"),
    "region": ("운영 데이터베이스는 서울 리전에서 돌아간다", "운영 데이터베이스는 도쿄 리전에서 돌아간다", "서울 → 도쿄"),
    "owner": ("결제 모듈 코드 리뷰는 민수가 담당한다", "결제 모듈 코드 리뷰는 지영이 담당한다", "민수가 → 지영이"),
    "minus": ("서버실 냉각 장치의 목표 온도는 -5도다", "서버실 냉각 장치의 목표 온도는 5도다", "-5도다 → 5도다"),
    "unit": ("The gateway cache keeps a session for 30m", "The gateway cache keeps a session for 60m",
             "30m → 60m"),
}


@pytest.mark.parametrize("case", _REPLACED)
def test_a_changed_fact_is_asked_about_not_called_a_duplicate(srv, case):
    old, new, words = _REPLACED[case]
    uid = "prop_" + case
    ids = [_add(srv, uid, t, force=True) for t in (old, new)]
    p, = srv.propose_consolidation(user_id=uid).structured_content["proposals"]
    assert p["kind"] == "resolve_conflict" and words in p["summary"], p["summary"]
    # pinned, the older one replaces nothing -- nor through a proposal an earlier build left
    srv.pin_memory(ids[0])
    try:
        p, = srv.propose_consolidation(user_id=uid).structured_content["proposals"]
        assert p["kind"] == "resolve_conflict" and p["action"]["keep"] == ids[1]
        assert f"{ids[0][:8]} is pinned" in p["summary"]
        members = [(mid, srv._thash(srv._memory_text(mid))) for mid in ids]
        pid = srv._proposal_id("merge_duplicates", members)
        srv._get_aux().upsert_proposal(
            pid, uid, "merge_duplicates", ids, ",".join(h for _, h in members), {},
            {"op": "supersede", "keep": ids[0], "supersede": [ids[1]]}, "2 near-duplicates")
        res = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
        assert not res["ok"] and res["status"] == "stale"
        assert not {*ids} & set(srv._load_meta()["status"])
    finally:
        srv.unpin_memory(ids[0])


def test_different_preferences_are_never_offered_as_one(srv):
    uid = "prop_prefs"
    ids = [_add(srv, uid, f"사용자는 {what} 선호한다", mem_type="preference") for what in
           ("탭을", "다크 모드를", "짧은 답변을", "오전 회의를", "창가 자리를", "표보다 글머리표를")]
    assert srv.propose_consolidation(user_id=uid).structured_content["proposals"] == []
    again = _add(srv, uid, "사용자는 간결한 답변을 원한다", mem_type="preference")
    p, = srv.propose_consolidation(user_id=uid).structured_content["proposals"]
    assert p["kind"] == "merge_preferences" and set(p["member_ids"]) == {ids[2], again}
    # and one that an earlier build left does not go through
    members = [(mid, srv._thash(srv._memory_text(mid))) for mid in ids]
    pid = srv._proposal_id("merge_preferences", members)
    srv._get_aux().upsert_proposal(
        pid, uid, "merge_preferences", ids, ",".join(h for _, h in members), {},
        {"op": "supersede", "keep": ids[-1], "supersede": ids[:-1]}, "6 statements of one preference")
    res = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
    assert res["status"] == "stale" and "다크" in res["message"]


def test_an_approved_proposal_can_be_taken_back(srv):
    uid = "prop_revert"
    ids = [_add(srv, uid, t, force=True) for t in _REPLACED["region"][:2]]
    p, = srv.propose_consolidation(user_id=uid).structured_content["proposals"]
    before = srv._snapshot(srv._load_meta(), ids)

    def review(decision):
        return srv.review_consolidation(p["id"], decision, user_id=uid).structured_content
    q = "운영 데이터베이스는 어느 리전에 있어?"
    assert review("approve")["ok"] and _ids(srv.recall_context(q, user_id=uid)) == [ids[1]]
    assert review("revert")["ok"] and srv._snapshot(srv._load_meta(), ids) == before
    assert set(_ids(srv.recall_context(q, user_id=uid))) == {*ids}
    assert not review("approve")["ok"] and srv._snapshot(srv._load_meta(), ids) == before   # decided
    srv.supersede_memory(ids[1], ids[0])                        # by hand it still can be done
    assert _ids(srv.recall_context(q, user_id=uid)) == [ids[1]]
