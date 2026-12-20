"""Second holdout (written after holdout 1 exposed the loanword gap and BEFORE the
fix for it was implemented; scored once). Fictional and de-identified like the
others. Mixed vocabulary on purpose: transliterated loanwords, native Korean
words, and English.
"""
PROJECTS = {"sky-lantern": ["kite-light"], "parcel-hub": []}

LABELED = [
    dict(key="h2_sl_db", tags=["kite-light"], type="decision", created="2026-03-10",
         text="kite-light keeps flight logs in TimescaleDB; raw points are compressed after "
              "7 days."),
    dict(key="h2_sl_rename", tags=["sky-lantern"], type="fact", created="2026-09-02",
         text="kite-light는 9월에 sky-lantern으로 프로젝트 이름을 바꿨다."),
    dict(key="h2_sl_map", tags=["sky-lantern"], type="fact", created="2026-09-05",
         text="sky-lantern draws flight paths with deck.gl on a Mapbox basemap."),
    dict(key="h2_sl_battery", tags=["sky-lantern"], type="learning", created="2026-09-07",
         text="배터리 잔량이 15% 미만이면 sky-lantern이 자동 귀환 명령을 보낸다."),
    dict(key="h2_sl_fw_old", tags=["sky-lantern"], type="fact", created="2026-04-01",
         text="sky-lantern drones run firmware 2.1."),
    dict(key="h2_sl_fw_new", tags=["sky-lantern"], type="fact", created="2026-11-03",
         supersedes=["h2_sl_fw_old"],
         text="sky-lantern drones were upgraded to firmware 2.4 in November."),
    dict(key="h2_sl_crash", tags=["sky-lantern"], type="event", created="2026-10-20",
         text="10월 20일 시험 비행 중 GPS 신호가 끊겨 기체 한 대가 추락했다. 원인은 안테나 케이블 "
              "접촉 불량이었다."),
    dict(key="h2_ph_sla", tags=["parcel-hub"], type="fact", created="2026-05-01",
         text="parcel-hub promises same-day dispatch for orders placed before 14:00."),
    dict(key="h2_ph_queue", tags=["parcel-hub"], type="decision", created="2026-06-11",
         text="parcel-hub 주문 큐는 RabbitMQ에서 NATS JetStream으로 옮기기로 했다."),
    dict(key="h2_phut_queue", tags=["parcel-hut"], type="decision", created="2026-06-12",
         text="parcel-hut uses Amazon SQS for its order queue."),
    dict(key="h2_ph_label", tags=["parcel-hub"], type="fact", created="2026-06-20",
         text="parcel-hub prints shipping labels on the Zebra printer label-02 over USB."),
    dict(key="h2_label02", tags=["infra"], type="fact", created="2026-06-21",
         text="label-02 프린터 드라이버는 매주 월요일 03:00에 자동으로 업데이트된다."),
    dict(key="h2_pref_review", tags=["preferences"], type="preference", created="2026-02-14",
         text="코드 리뷰 코멘트는 제안 형태로 부드럽게 쓰는 걸 선호한다."),
    dict(key="h2_pref_branch", tags=["preferences"], type="instruction", created="2026-02-15",
         text="Always open feature branches from main and squash-merge them."),
    dict(key="h2_runlog", tags=["parcel-hub"], type="event", created="2026-12-05",
         text="2026-12-05 parcel-hub load test: 1,800 orders/min sustained, p95 latency 420ms, "
              "3 timeouts."),
]

Q = []


def _q(qid, q, cat, expect=(), project=None, invalid=(), need_all=(), as_of=None):
    Q.append(dict(id=qid, q=q, cat=cat, expect=list(expect), project=project,
                  invalid=list(invalid), need_all=list(need_all), as_of=as_of,
                  split="holdout2"))


_q("h2x1", "sky-lantern 비행 로그는 어디에 저장해?", "alias", ["h2_sl_db"], project="sky-lantern")
_q("h2x2", "sky-lantern 지도 렌더링은 뭘로 해?", "xling_ko2en", ["h2_sl_map"],
   project="sky-lantern")
_q("h2x3", "When does sky-lantern trigger return-to-home?", "xling_en2ko", ["h2_sl_battery"],
   project="sky-lantern")
_q("h2x4", "sky-lantern 펌웨어 버전", "correction", ["h2_sl_fw_new"], project="sky-lantern",
   invalid=["h2_sl_fw_old"])
_q("h2x5", "sky-lantern firmware version", "as_of", ["h2_sl_fw_old"], project="sky-lantern",
   invalid=["h2_sl_fw_new"], as_of="2026-06-01")
_q("h2x6", "sky-lantern 추락 사고 원인이 뭐였지?", "episodic", ["h2_sl_crash"],
   project="sky-lantern")
_q("h2x7", "parcel-hub 주문 큐는 뭘 써?", "similar_project", ["h2_ph_queue"],
   project="parcel-hub", invalid=["h2_phut_queue"])
_q("h2x8", "What queue does parcel-hut use for orders?", "similar_project", ["h2_phut_queue"],
   project="parcel-hut", invalid=["h2_ph_queue"])
_q("h2x9", "parcel-hub 당일 출고 마감 시간", "xling_ko2en", ["h2_ph_sla"], project="parcel-hub")
_q("h2x10", "parcel-hub 라벨 프린터 드라이버는 언제 업데이트돼?", "multi_hop", ["h2_label02"],
   project="parcel-hub", need_all=["h2_ph_label", "h2_label02"])
_q("h2x11", "label-02", "identifier", ["h2_ph_label", "h2_label02"])
_q("h2x12", "parcel-hub 부하 테스트 결과", "episodic", ["h2_runlog"], project="parcel-hub")
_q("h2x13", "How should I phrase code review comments?", "xling_en2ko", ["h2_pref_review"])
_q("h2x14", "기능 브랜치는 어디서 따고 어떻게 머지해?", "xling_ko2en", ["h2_pref_branch"])
_q("h2x15", "What was sky-lantern called before?", "alias", ["h2_sl_rename"],
   project="sky-lantern")
_q("h2x16", "parcel-hub 송장 출력은 어떤 프린터로 해?", "xling_ko2en", ["h2_ph_label"],
   project="parcel-hub")
_q("h2x17", "TimescaleDB 압축 주기", "identifier", ["h2_sl_db"])
_q("h2n1", "sky-lantern 카메라 해상도는?", "no_answer", project="sky-lantern")
_q("h2n2", "parcel-hub 환불 정책", "no_answer", project="parcel-hub")
_q("h2n3", "What is the office parking policy?", "no_answer")
_q("h2n4", "sky-lantern 보험사 이름", "no_answer", project="sky-lantern")
_q("h2n5", "parcel-hub 결제 수단은 뭐 지원해?", "no_answer", project="parcel-hub")
_q("h2n6", "사용자가 좋아하는 IDE 테마는?", "no_answer")

QUERIES = Q
