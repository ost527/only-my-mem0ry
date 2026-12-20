"""Holdout queries for the recall benchmark (written before final tuning, run once).

Same rules as recall_dataset.py: everything is fictional and de-identified.
These memories are ADDED to the main corpus (so the store keeps its size and
distractors) and only these queries are scored. Two more renamed projects, a
look-alike, corrections, run logs, a multi-hop chain and questions without an
answer -- in a different vocabulary from the main set.
"""
PROJECTS = {
    "trail-mapper": ["geo-sketch"],
    "inkwell": ["draft-bot"],
}

LABELED = [
    dict(key="hx_tm_tiles", tags=["geo-sketch"], type="fact", created="2026-02-15",
         text="geo-sketch renders map tiles with MapLibre on tiles-01 and caches them as PNG "
              "in ~/geo-sketch/tiles for 7 days."),
    dict(key="hx_tm_rename", tags=["trail-mapper"], type="fact", created="2026-07-02",
         text="geo-sketch는 7월에 trail-mapper로 이름을 바꿨다."),
    dict(key="hx_tm_zoom", tags=["trail-mapper"], type="decision", created="2026-07-10",
         text="trail-mapper 최대 줌 레벨은 16으로 제한하기로 했다. 17 이상은 타일 용량이 너무 "
              "커진다."),
    dict(key="hx_tm_geocoder", tags=["geo-sketch"], type="decision", created="2026-03-01",
         text="geo-sketch uses Nominatim for geocoding, self-hosted on the box tiles-01."),
    dict(key="hx_tm_geocoder_new", tags=["trail-mapper"], type="decision", created="2026-09-01",
         supersedes=["hx_tm_geocoder"],
         text="trail-mapper switched geocoding from Nominatim to Photon because the Nominatim "
              "import took 30 hours."),
    dict(key="hx_tm_outage", tags=["trail-mapper"], type="event", created="2026-10-12",
         text="10월 12일 trail-mapper 타일 서버 디스크가 100%가 되어 멈췄다. 오래된 타일 캐시를 "
              "정리하고 7일 보관 규칙을 다시 켰다."),
    dict(key="hx_tiles01", tags=["infra"], type="fact", created="2026-03-02",
         text="tiles-01 is a 2-core VM with a 200GB disk; its disk usage alert fires at 85%."),
    dict(key="hx_old_port", tags=["trail-mapper"], type="fact", created="2026-07-15",
         text="trail-mapper API runs on port 7300."),
    dict(key="hx_new_port", tags=["trail-mapper"], type="fact", created="2026-11-20",
         supersedes=["hx_old_port"],
         text="trail-mapper API moved to port 7400 behind Caddy."),
    dict(key="hx_tc_storage", tags=["trail-cam"], type="fact", created="2026-05-05",
         text="trail-cam uploads motion clips to the bucket cam-clips and keeps them 14 days."),
    dict(key="hx_tc_zoom", tags=["trail-cam"], type="fact", created="2026-05-06",
         text="trail-cam 카메라 줌은 2배 디지털 줌만 지원한다."),
    dict(key="hx_backup_cam", tags=["infra"], type="fact", created="2026-05-07",
         text="cam-clips 버킷은 매일 05:00에 cold-archive로 복제된다."),
    dict(key="hx_ink_model", tags=["draft-bot"], type="decision", created="2026-04-01",
         text="draft-bot drafts emails with a local 3B model through llama.cpp; no cloud API."),
    dict(key="hx_ink_rename", tags=["inkwell"], type="event", created="2026-06-15",
         text="Renamed draft-bot to inkwell after the trademark check."),
    dict(key="hx_ink_tone", tags=["inkwell"], type="preference", created="2026-06-20",
         text="inkwell 초안은 존댓말로, 세 문단 이내로 쓰는 걸 선호한다."),
    dict(key="hx_ink_hotkey", tags=["inkwell"], type="fact", created="2026-06-22",
         text="inkwell opens with the global shortcut Ctrl+Option+I."),
    dict(key="hx_ink_crash", tags=["inkwell"], type="event", created="2026-11-02",
         text="2026-11-02 inkwell crashed on long threads: the 3B model ran out of context at 8k "
              "tokens; threads longer than 40 messages are now summarized first."),
    dict(key="hx_runlog", tags=["inkwell"], type="event", created="2026-12-01",
         text="12월 1일 inkwell 회귀 테스트 실행: 42개 중 40개 통과, 실패 2개는 이모지 처리 문제였다."),
    dict(key="hx_pref_lang", tags=["preferences"], type="preference", created="2026-03-03",
         text="User wants code comments in English but chat replies in Korean."),
    dict(key="hx_kb_layout", tags=["preferences"], type="preference", created="2026-03-04",
         text="사용자는 한/영 전환을 Caps Lock 키로 한다."),
]

Q = []


def _q(qid, q, cat, expect=(), project=None, invalid=(), need_all=(), as_of=None):
    Q.append(dict(id=qid, q=q, cat=cat, expect=list(expect), project=project,
                  invalid=list(invalid), need_all=list(need_all), as_of=as_of, split="holdout"))


_q("hx1", "trail-mapper 지오코딩은 뭘 써?", "xling_ko2en", ["hx_tm_geocoder_new"],
   project="trail-mapper", invalid=["hx_tm_geocoder"])
_q("hx2", "trail-mapper 타일 캐시 위치와 보관 기간", "alias", ["hx_tm_tiles"],
   project="trail-mapper")
_q("hx3", "inkwell은 어떤 모델로 초안을 써?", "alias", ["hx_ink_model"], project="inkwell")
_q("hx4", "What is the maximum zoom level for trail-mapper?", "xling_en2ko", ["hx_tm_zoom"],
   project="trail-mapper", invalid=["hx_tc_zoom"])
_q("hx5", "trail-cam 클립은 어디에 저장돼?", "similar_project", ["hx_tc_storage"],
   project="trail-cam", invalid=["hx_tm_tiles"])
_q("hx6", "trail-mapper API port", "correction", ["hx_new_port"], project="trail-mapper",
   invalid=["hx_old_port"])
_q("hx7", "trail-mapper 타일 서버 장애 언제 났었지?", "episodic", ["hx_tm_outage"],
   project="trail-mapper")
_q("hx8", "inkwell이 긴 스레드에서 죽은 이유", "episodic", ["hx_ink_crash"], project="inkwell")
_q("hx9", "Ctrl+Option+I", "identifier", ["hx_ink_hotkey"])
_q("hx10", "tiles-01", "identifier", ["hx_tiles01", "hx_tm_tiles"])
_q("hx11", "trail-cam 영상 클립 백업은 언제 돼?", "multi_hop", ["hx_backup_cam", "hx_tc_storage"],
   project="trail-cam", need_all=["hx_tc_storage", "hx_backup_cam"])
_q("hx12", "trail-mapper 타일 서버 디스크 경보는 몇 퍼센트에서 울려?", "multi_hop", ["hx_tiles01"],
   project="trail-mapper", need_all=["hx_tm_tiles", "hx_tiles01"])
_q("hx13", "What language should code comments be in?", "xling_en2ko", ["hx_pref_lang"])
_q("hx14", "inkwell 실행 단축키", "xling_ko2en", ["hx_ink_hotkey"], project="inkwell")
_q("hx15", "inkwell 회귀 테스트 결과 어땠어?", "episodic", ["hx_runlog"], project="inkwell")
_q("hx16", "inkwell 초안 스타일 선호", "episodic", ["hx_ink_tone"], project="inkwell")
_q("hx17", "What did we call inkwell before?", "alias", ["hx_ink_rename"], project="inkwell")
_q("hx25", "Why did trail-mapper cap the zoom level?", "xling_en2ko", ["hx_tm_zoom"],
   project="trail-mapper")
_q("hx26", "trail-cam zoom", "similar_project", ["hx_tc_zoom"], invalid=["hx_tm_zoom"])
_q("hx27", "한영 전환 키 뭐 쓰지?", "xling_en2ko", ["hx_kb_layout"])
_q("hx18", "trail-mapper 결제 플랜 가격은?", "no_answer", project="trail-mapper")
_q("hx19", "inkwell 모바일 앱 출시일은?", "no_answer", project="inkwell")
_q("hx20", "Which GPU does trail-cam use for detection?", "no_answer")
_q("hx21", "사용자가 좋아하는 커피 브랜드는?", "no_answer")
_q("hx22", "trail-cam 야간 모드 해상도", "no_answer", project="trail-cam")
_q("hx28", "inkwell 라이선스는 뭐야?", "no_answer", project="inkwell")
_q("hx23", "trail-mapper 지오코딩 엔진", "as_of", ["hx_tm_geocoder"], project="trail-mapper",
   invalid=["hx_tm_geocoder_new"], as_of="2026-05-01")
_q("hx24", "trail-mapper API 포트", "as_of", ["hx_old_port"], project="trail-mapper",
   invalid=["hx_new_port"], as_of="2026-08-01")

QUERIES = Q
