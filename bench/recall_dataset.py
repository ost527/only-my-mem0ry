"""Synthetic, de-identified recall benchmark corpus + labeled queries.

Everything here is FICTIONAL: project names, hosts (*.example.test), IPs (RFC 5737
192.0.2.0/24 and the RFC 6598 100.64.0.0/10 range), people, numbers. Nothing is
copied from a real memory store. The structure deliberately mirrors real use of a
bilingual developer memory: renamed projects whose old memories still carry the
old tag, look-alike projects that share vocabulary, corrections (supersede), run
logs next to decisions, long notes, questions with no stored answer, and facts
that only make sense when two or three memories are chained.

Each labeled memory has a stable `key`. Queries reference keys:
  expect    acceptable answers (a hit if ANY is returned); [] = no answer exists
  need_all  for multi-hop: every key must be returned
  invalid   keys that must NOT be shown (stale, other project, other user, ...)
  project   the scope a client would pass (current project name), or None
  as_of     valid-time question (YYYY-MM-DD), or absent
  split     "dev" (used while tuning) or "test" (held out)

Fillers are generated deterministically from templates (fixed seed) so the store
has realistic size and vocabulary overlap without being hand-written noise.
"""
import random

UID = "bench_user"
OTHER_UID = "bench_other"
NOW = "2026-12-20"

# Current project name -> old names (what a projects.json alias config would hold).
PROJECTS = {
    "nova-recall": ["recall-mcp", "local-recall-mcp"],
    "harbor-cms": ["dockside-cms"],
    "pixel-forge": ["imgtool"],
}

_BENCH_LOG = (
    "local-recall-mcp embedder benchmark, run on the 31-memory bilingual eval set "
    "(Korean + English, 22 labeled queries, identifier-heavy). Candidates: "
    "sentence-transformers/all-MiniLM-L6-v2, "
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 and "
    "intfloat/multilingual-e5-small, all 384 dims. Results: multilingual-e5-small "
    "hit@1 0.86 / hit@3 1.00 / MRR 0.92; paraphrase-multilingual-MiniLM-L12-v2 hit@1 "
    "0.77 / MRR 0.81; all-MiniLM-L6-v2 hit@1 0.73 / MRR 0.79. The English-only MiniLM "
    "missed every Korean paraphrase and both cross-lingual queries. Download sizes: "
    "about 470MB for e5-small versus 90MB for MiniLM. Index build took 4.1s for e5 and "
    "2.2s for MiniLM on the laptop CPU. Raw numbers are in eval-2026-05-10.json next "
    "to the eval script. Conclusion: e5-small is the only candidate that handles the "
    "mixed-language store; re-embed the store before switching."
)

_DEPLOY_POSTMORTEM = (
    "2026-09-03 harbor-cms deploy failed during the 14:00 window. Alembic migration "
    "0042 added an index to the pages table without CONCURRENTLY, which held an "
    "exclusive lock for about 6 minutes; editors saw 502s from the gateway and two "
    "scheduled posts missed their slot. We rolled back the app, killed the migration, "
    "and re-ran it at 23:00 with CREATE INDEX CONCURRENTLY. Follow-ups: lint "
    "migrations for blocking DDL in CI, and run schema changes outside the daytime "
    "deploy window. Nobody lost data; the rollback took 4 minutes."
)

_RATE_LIMIT_LOG = (
    "2026-10-15 shop-scout crawl got rate-limited: the target returned HTTP 429 after "
    "about 1,200 requests in 10 minutes from a single proxy pool. The nightly price "
    "run stopped at page 37 of 80. We added a 2-second random jitter between requests, "
    "lowered concurrency from 8 to 3, and re-ran the remaining pages in the morning. "
    "The 429 responses carried Retry-After: 600."
)

_RUN2_LOG = (
    "2026-11-20 nova-recall recall benchmark re-run after the hybrid search change: "
    "hybrid hit@1 0.81, dense-only hit@1 0.78, Korean-query MRR 0.74, English-query "
    "MRR 0.88. Three cross-lingual misses remain (Korean question, English answer). "
    "Latency p50 48ms on the laptop. Result file bench/results/2026-11-20.json."
)

_INDEX_FAIL = (
    "11월 5일 blog-press 색인 요청이 실패했다. 예약 발행 직후 색인 스크립트가 브라우저를 "
    "열려고 했는데 다른 작업이 browser.lock을 잡고 있어서 30초 타임아웃이 났다. 두 작업이 "
    "같은 잠금 파일을 공유하도록 순서를 바꾸고, 색인은 18:10에 따로 돌리기로 했다. 놓친 글 "
    "3개는 다음 날 아침에 수동으로 다시 요청했다."
)

# ---- labeled memories ---------------------------------------------------------
# key, text, tags, type, created (YYYY-MM-DD); optional: user, supersedes (keys),
# status, valid_from, valid_to, layer (v2-only seeding).
LABELED = [
    # nova-recall (renamed local-recall-mcp -> recall-mcp -> nova-recall)
    dict(key="nr_embed_old", tags=["local-recall-mcp"], type="decision", created="2026-03-02",
         text="local-recall-mcp uses sentence-transformers/all-MiniLM-L6-v2 as the default "
              "embedder (fast, 90MB download)."),
    dict(key="nr_embed_bench", tags=["local-recall-mcp"], type="event", created="2026-05-10",
         text=_BENCH_LOG),
    dict(key="nr_embed_decision", tags=["recall-mcp"], type="decision", created="2026-05-11",
         supersedes=["nr_embed_old"],
         text="Decision for recall-mcp: switch the default embedder to "
              "intfloat/multilingual-e5-small (384 dims) because the store mixes Korean and "
              "English; keep all-MiniLM-L6-v2 only as an English-only fallback."),
    dict(key="nr_rename1", tags=["recall-mcp"], type="event", created="2026-04-01",
         text="Renamed local-recall-mcp to recall-mcp (shorter package name)."),
    dict(key="nr_rename2", tags=["nova-recall"], type="fact", created="2026-08-20",
         text="프로젝트 이름을 recall-mcp에서 nova-recall로 변경했다. 저장소 이름과 launchd 라벨도 "
              "nova-recall 기준으로 바꿨다."),
    dict(key="nr_port", tags=["nova-recall"], type="fact", created="2026-08-22",
         text="nova-recall 백엔드는 127.0.0.1:8765 에서 HTTP로 뜨고, 클라이언트마다 stdio 프록시가 "
              "붙어서 요청을 전달한다."),
    dict(key="nr_lock", tags=["recall-mcp"], type="decision", created="2026-06-03",
         text="recall-mcp enforces a single Chroma writer with an fcntl lock on "
              "chroma/.writer.lock; a second backend refuses to start instead of corrupting "
              "the index."),
    dict(key="nr_idle", tags=["nova-recall"], type="fact", created="2026-08-25",
         text="nova-recall 백엔드는 10분(MEM0_IDLE_TIMEOUT=600) 동안 요청이 없으면 스스로 종료해서 "
              "RAM을 돌려준다."),
    dict(key="nr_fd_incident", tags=["nova-recall"], type="event", created="2026-09-14",
         text="9월 14일 여러 클라이언트가 동시에 붙으면서 nova-recall 백엔드에 'Too many open files' "
              "장애가 났다. 프록시 재시도가 겹치면서 파일 디스크립터가 바닥났다."),
    dict(key="nr_fd_fix", tags=["nova-recall"], type="decision", created="2026-09-15",
         text="After the multi-client fd exhaustion, the nova-recall launchd agent sets "
              "SoftResourceLimits/HardResourceLimits NumberOfFiles to 4096."),
    dict(key="nr_bm25", tags=["recall-mcp"], type="decision", created="2026-06-10",
         text="recall-mcp hybrid search fuses dense vectors with BM25 using the 'rescue' "
              "strategy, so exact identifiers that the embedder misses are appended instead "
              "of lost."),
    dict(key="nr_types", tags=["nova-recall"], type="fact", created="2026-09-01",
         text="nova-recall 메모리 타입은 fact, preference, decision 등 13가지이고 사이드카 "
              "memory_meta.json에 저장된다."),
    dict(key="nr_bench_run2", tags=["nova-recall"], type="event", created="2026-11-20",
         text=_RUN2_LOG),
    dict(key="nr_vector_store", tags=["nova-recall"], type="fact", created="2026-08-28",
         text="nova-recall stores its vectors in the Chroma volume named chroma-main under "
              "~/.nova-recall/chroma."),
    dict(key="wm_current_task", tags=["nova-recall"], type="context", created="2026-12-08",
         layer="working", valid_to="2026-12-10",
         text="임시 메모: 지금 nova-recall에서 recall_context 토큰 예산 계산 버그를 고치는 중이다."),

    # infra chain for the multi-hop questions (no project tag)
    dict(key="chroma_main_backup", tags=["infra"], type="fact", created="2026-07-19",
         text="chroma-main 볼륨은 vault-sync 작업이 매일 03:30에 NAS로 백업한다."),
    dict(key="vault_sync_owner", tags=["infra"], type="fact", created="2026-07-20",
         text="The vault-sync job runs on the host nas-gw and writes its log to "
              "/var/log/vault-sync.log."),
    dict(key="infra_vpn", tags=["infra"], type="fact", created="2026-03-11",
         text="Remote hosts are reached over the tailnet; nas-gw is 100.64.0.12 there."),
    dict(key="infra_nas", tags=["infra"], type="fact", created="2026-03-12",
         text="NAS(nas-gw)는 매일 04:00에 스냅샷을 만들고 30일 동안 보관한다."),
    dict(key="infra_staging", tags=["infra"], type="fact", created="2026-02-20",
         text="The shared staging server is stage-01.example.test (192.0.2.40)."),
    dict(key="infra_db_pw", tags=["infra"], type="fact", created="2026-02-21",
         text="운영 DB 접속 정보는 비밀번호 관리자의 'prod-db' 항목에 보관한다."),

    # recall-cloud: a look-alike project with its own embedder story
    dict(key="rc_embed_bench", tags=["recall-cloud"], type="event", created="2026-06-12",
         text="recall-cloud embedder comparison on the support-ticket set: "
              "text-embedding-3-small versus bge-m3; bge-m3 won recall@5 0.91 vs 0.87."),
    dict(key="rc_embed_decision", tags=["recall-cloud"], type="decision", created="2026-06-14",
         text="recall-cloud production uses bge-m3 embeddings served from the GPU pool."),
    dict(key="rc_port", tags=["recall-cloud"], type="fact", created="2026-06-15",
         text="recall-cloud API listens on port 9443 behind the nginx gateway."),
    dict(key="rc_backup", tags=["recall-cloud"], type="fact", created="2026-06-16",
         text="recall-cloud 벡터 DB는 매주 일요일 02:00에 스냅샷을 S3 호환 스토리지로 보낸다."),

    # nova-notes: a look-alike NAME
    dict(key="nn_editor", tags=["nova-notes"], type="decision", created="2026-05-02",
         text="nova-notes 에디터는 TipTap 기반으로 가기로 결정했다."),
    dict(key="nn_sync", tags=["nova-notes"], type="fact", created="2026-05-03",
         text="nova-notes syncs notes every 5 minutes through the /sync endpoint."),
    dict(key="nn_embed", tags=["nova-notes"], type="decision", created="2026-05-04",
         text="nova-notes semantic search uses all-MiniLM-L6-v2 embeddings computed on-device."),

    # harbor-cms (renamed from dockside-cms)
    dict(key="hc_db", tags=["dockside-cms"], type="decision", created="2026-02-10",
         text="dockside-cms uses PostgreSQL 15 as the primary database; schema migrations are "
              "managed with Alembic."),
    dict(key="hc_admin_url", tags=["dockside-cms"], type="fact", created="2026-02-11",
         text="The dockside-cms admin panel is served at /cms-admin on "
              "stage-cms.example.test."),
    dict(key="hc_cache_old", tags=["dockside-cms"], type="decision", created="2026-02-12",
         text="dockside-cms caches rendered pages in Memcached for 10 minutes."),
    dict(key="hc_rename", tags=["harbor-cms"], type="fact", created="2026-06-02",
         text="dockside-cms는 2026년 6월에 harbor-cms로 이름을 바꿨다."),
    dict(key="hc_cache_new", tags=["harbor-cms"], type="decision", created="2026-07-01",
         supersedes=["hc_cache_old"],
         text="harbor-cms 페이지 캐시는 Memcached에서 Redis로 옮겼고 TTL은 30분이다."),
    dict(key="hc_deploy", tags=["harbor-cms"], type="instruction", created="2026-07-05",
         text="harbor-cms 배포는 금요일 오후에는 하지 않는다. 배포 창은 화~목 10:00-16:00이다."),
    dict(key="hc_deploy_fail", tags=["harbor-cms"], type="event", created="2026-09-03",
         text=_DEPLOY_POSTMORTEM),

    # pixel-forge (renamed from imgtool)
    dict(key="pf_resize", tags=["imgtool"], type="fact", created="2026-03-20",
         text="imgtool resizes thumbnails to 640px wide WebP at quality 82."),
    dict(key="pf_rename", tags=["pixel-forge"], type="fact", created="2026-07-10",
         text="pixel-forge is the new name of imgtool (renamed in July 2026)."),
    dict(key="pf_queue", tags=["pixel-forge"], type="decision", created="2026-07-12",
         text="pixel-forge 작업 큐는 Redis Streams 대신 SQLite 기반 큐로 단순화했다."),
    dict(key="pf_upscale", tags=["pixel-forge"], type="fact", created="2026-07-13",
         text="pixel-forge upscaling uses Real-ESRGAN x4 on the Apple GPU through MPS."),

    # ledger-bot
    dict(key="lb_broker", tags=["ledger-bot"], type="fact", created="2026-03-05",
         text="ledger-bot은 모의투자 계좌로만 주문을 보내고 실계좌 주문은 막혀 있다."),
    dict(key="lb_schedule", tags=["ledger-bot"], type="fact", created="2026-03-06",
         text="ledger-bot runs the rebalance job at 15:20 KST on trading days."),
    dict(key="lb_old_limit", tags=["ledger-bot"], type="decision", created="2026-04-01",
         text="ledger-bot 1회 주문 한도는 50만원이다."),
    dict(key="lb_new_limit", tags=["ledger-bot"], type="decision", created="2026-10-01",
         supersedes=["lb_old_limit"], valid_from="2026-10-01",
         text="ledger-bot 1회 주문 한도를 100만원으로 올렸다 (2026-10-01부터 적용)."),

    # shop-scout
    dict(key="ss_proxy", tags=["shop-scout"], type="fact", created="2026-04-10",
         text="shop-scout rotates residential proxies every 50 requests; "
              "PROXY_ROTATE_EVERY=50 in .env."),
    dict(key="ss_selector", tags=["shop-scout"], type="learning", created="2026-04-11",
         text="shop-scout 가격 셀렉터는 상세 페이지 대신 검색 결과 카드(.result-card .price)에서 "
              "읽는다."),
    dict(key="ss_ban", tags=["shop-scout"], type="event", created="2026-10-15",
         text=_RATE_LIMIT_LOG),
    dict(key="ss_lesson", tags=["shop-scout"], type="learning", created="2026-10-16",
         text="Lesson: shop-scout must stay under 100 requests per minute per proxy, otherwise "
              "the target starts answering 429."),

    # blog-press
    dict(key="bp_schedule", tags=["blog-press"], type="fact", created="2026-05-20",
         text="blog-press는 평일 07:30, 12:00, 17:30에 예약 발행한다."),
    dict(key="bp_image", tags=["blog-press"], type="instruction", created="2026-05-21",
         text="blog-press 대표 이미지는 1200x630 WebP로 만들고 본문 이미지는 최대 3장까지 넣는다."),
    dict(key="bp_tone", tags=["blog-press"], type="preference", created="2026-05-22",
         text="blog-press 글은 존댓말보다 담백한 평서문으로 쓰는 걸 선호한다."),
    dict(key="bp_index_fail", tags=["blog-press"], type="event", created="2026-11-05",
         text=_INDEX_FAIL),

    # preferences (no project)
    dict(key="pref_reply", tags=["preferences"], type="preference", created="2026-01-15",
         text="사용자는 답변을 한국어로, 결론부터 짧게 받는 걸 선호한다."),
    dict(key="pref_reply_dup", tags=["preferences"], type="preference", created="2026-09-30",
         text="답변은 한국어로 하고 결론을 먼저 짧게 말해 주는 게 좋다고 다시 말했다."),
    dict(key="pref_code", tags=["preferences"], type="preference", created="2026-02-01",
         text="User prefers small, focused diffs and dislikes unrelated refactors in the same "
              "commit."),
    dict(key="pref_commit", tags=["preferences"], type="preference", created="2026-02-02",
         text="Commit messages should be in English, imperative mood, under 72 characters."),

    # a dead project and its successor
    dict(key="retired_proj", tags=["atlas-legacy"], type="fact", created="2026-01-20",
         status="retired",
         text="atlas-legacy hourly cron runs on oldbox-3."),
    dict(key="retired_successor", tags=["atlas-legacy"], type="fact", created="2026-06-20",
         text="atlas-legacy was shut down in June 2026; its hourly cron moved to "
              "orbit-scheduler."),

    # another user's memory (must never leak)
    dict(key="other_user_note", user=OTHER_UID, tags=["nova-recall"], type="fact",
         created="2026-10-01",
         text="nova-recall staging token rotates every Monday at 09:00."),
]

# Explicit relations a client could record with add_relation (v2 optional seeding).
RELATIONS = [
    ("nova-recall", "stores_vectors_in", "chroma-main", ["nr_vector_store"]),
    ("chroma-main", "backed_up_by", "vault-sync", ["chroma_main_backup"]),
    ("vault-sync", "runs_on", "nas-gw", ["vault_sync_owner"]),
    ("harbor-cms", "migrates_with", "alembic", ["hc_db"]),
    ("shop-scout", "rate_limit_rule", "100 requests per minute", ["ss_lesson"]),
]

# ---- labeled queries ------------------------------------------------------------
Q = []


def _q(qid, q, cat, expect=(), project=None, invalid=(), need_all=(), as_of=None, split=None):
    Q.append(dict(id=qid, q=q, cat=cat, expect=list(expect), project=project,
                  invalid=list(invalid), need_all=list(need_all), as_of=as_of,
                  split=split or ("dev" if len(Q) % 2 == 0 else "test")))


_EMBED_DISTRACTORS = ["rc_embed_bench", "rc_embed_decision", "nn_embed"]

# cross-lingual KO -> EN (answer stored in English)
_q("x1", "nova-recall에서 임베딩 모델은 어떤 걸 비교했지?", "xling_ko2en",
   ["nr_embed_bench", "nr_embed_decision"], project="nova-recall", invalid=_EMBED_DISTRACTORS)
_q("x2", "recall-mcp 쓰기 락은 어떻게 막아?", "xling_ko2en", ["nr_lock"], project="nova-recall")
_q("x3", "shop-scout 프록시 교체 주기가 어떻게 돼?", "xling_ko2en", ["ss_proxy"],
   project="shop-scout")
_q("x4", "harbor-cms 배포 실패 원인이 뭐였지?", "xling_ko2en", ["hc_deploy_fail"],
   project="harbor-cms")
_q("x5", "ledger-bot 리밸런싱은 몇 시에 돌아?", "xling_ko2en", ["lb_schedule"],
   project="ledger-bot")
_q("x6", "커밋 메시지 규칙이 뭐였지?", "xling_ko2en", ["pref_commit"])
_q("x7", "원격 호스트에는 어떻게 접속해?", "xling_ko2en", ["infra_vpn"])
_q("x8", "pixel-forge 업스케일은 뭘로 돌려?", "xling_ko2en", ["pf_upscale"],
   project="pixel-forge")
_q("x9", "스테이징 서버 주소 알려줘", "xling_ko2en", ["infra_staging"])
_q("x10", "nova-recall 파일 디스크립터 한도 몇으로 올렸지?", "xling_ko2en", ["nr_fd_fix"],
   project="nova-recall")

# cross-lingual EN -> KO (answer stored in Korean)
_q("y1", "What time does blog-press publish scheduled posts?", "xling_en2ko", ["bp_schedule"],
   project="blog-press")
_q("y2", "How long is the nova-recall idle timeout?", "xling_en2ko", ["nr_idle"],
   project="nova-recall")
_q("y3", "Which editor framework did nova-notes pick?", "xling_en2ko", ["nn_editor"],
   project="nova-notes")
_q("y4", "What is the harbor-cms deploy window?", "xling_en2ko", ["hc_deploy"],
   project="harbor-cms")
_q("y5", "How is the pixel-forge job queue implemented?", "xling_en2ko", ["pf_queue"],
   project="pixel-forge")
_q("y6", "How long are NAS snapshots kept?", "xling_en2ko", ["infra_nas"])
_q("y7", "Does ledger-bot place real-money orders?", "xling_en2ko", ["lb_broker"],
   project="ledger-bot")
_q("y8", "What reply style does the user prefer?", "xling_en2ko", ["pref_reply", "pref_reply_dup"])
_q("y9", "Where is the production database password kept?", "xling_en2ko", ["infra_db_pw"])
_q("y10", "Where does shop-scout read the price from?", "xling_en2ko", ["ss_selector"],
   project="shop-scout")

# alias: scoped by the CURRENT name, answer tagged/written with an OLD name
_q("a1", "nova-recall 하이브리드 검색은 어떤 방식으로 융합해?", "alias", ["nr_bm25"],
   project="nova-recall")
_q("a2", "harbor-cms 기본 데이터베이스는 뭐야?", "alias", ["hc_db"], project="harbor-cms")
_q("a3", "harbor-cms 관리자 페이지 경로", "alias", ["hc_admin_url"], project="harbor-cms")
_q("a4", "pixel-forge thumbnail quality setting", "alias", ["pf_resize"], project="pixel-forge")
_q("a5", "Which embedder benchmark did we run for nova-recall?", "alias", ["nr_embed_bench"],
   project="nova-recall", invalid=_EMBED_DISTRACTORS)
_q("a6", "nova-recall 쓰기 잠금 파일 경로가 뭐였지?", "alias", ["nr_lock"], project="nova-recall")
_q("a7", "pixel-forge 썸네일 크기랑 포맷", "alias", ["pf_resize"], project="pixel-forge")
_q("a8", "nova-recall 이름 바꾸기 전에는 뭐라고 불렀어?", "alias",
   ["nr_rename2", "nr_rename1"], project="nova-recall")

# look-alike project: the other project's memory must not be shown
_q("s1", "nova-recall 임베딩 모델 결정", "similar_project", ["nr_embed_decision"],
   project="nova-recall", invalid=_EMBED_DISTRACTORS)
_q("s2", "recall-cloud embedder comparison result", "similar_project", ["rc_embed_bench"],
   project="recall-cloud", invalid=["nr_embed_bench", "nn_embed"])
_q("s3", "nova-notes 임베딩 모델은 뭘 써?", "similar_project", ["nn_embed"],
   project="nova-notes", invalid=["nr_embed_decision", "rc_embed_decision"])
_q("s4", "recall-cloud 포트 번호", "similar_project", ["rc_port"], project="recall-cloud",
   invalid=["nr_port"])
_q("s5", "nova-recall 백엔드 포트", "similar_project", ["nr_port"], project="nova-recall",
   invalid=["rc_port"])
_q("s6", "recall-cloud 백업은 언제 해?", "similar_project", ["rc_backup"],
   project="recall-cloud", invalid=["chroma_main_backup", "infra_nas"])

# corrections: the superseded / retired memory must not be shown
_q("c1", "harbor-cms 페이지 캐시는 뭘 써?", "correction", ["hc_cache_new"],
   project="harbor-cms", invalid=["hc_cache_old"])
_q("c2", "ledger-bot 1회 주문 한도", "correction", ["lb_new_limit"], project="ledger-bot",
   invalid=["lb_old_limit"])
_q("c3", "nova-recall 기본 임베더가 뭐야?", "correction", ["nr_embed_decision"],
   project="nova-recall", invalid=["nr_embed_old"] + _EMBED_DISTRACTORS)
_q("c4", "atlas-legacy 크론은 어디서 돌아?", "correction", ["retired_successor"],
   invalid=["retired_proj"])
_q("c5", "What is the default embedder of recall-mcp?", "correction", ["nr_embed_decision"],
   project="nova-recall", invalid=["nr_embed_old"])

# decision vs. run log (semantic first unless the question is about an event)
_q("e1", "nova-recall 기본 임베더를 뭘로 정했지?", "episodic", ["nr_embed_decision"],
   project="nova-recall", invalid=["nr_embed_old"])
_q("e2", "nova-recall 회상 벤치마크 마지막으로 언제 돌렸어?", "episodic", ["nr_bench_run2"],
   project="nova-recall")
_q("e3", "shop-scout 429 맞았던 날 무슨 일이 있었지?", "episodic", ["ss_ban"],
   project="shop-scout")
_q("e4", "blog-press 색인 실패했던 게 언제였지?", "episodic", ["bp_index_fail"],
   project="blog-press")
_q("e5", "harbor-cms 배포 사고는 언제 있었지?", "episodic", ["hc_deploy_fail"],
   project="harbor-cms")
_q("e6", "nova-recall 동시 접속 장애 원인", "episodic", ["nr_fd_incident"],
   project="nova-recall")

# exact identifiers (regression guard for the lexical path)
_q("i1", "PROXY_ROTATE_EVERY", "identifier", ["ss_proxy"])
_q("i2", "/var/log/vault-sync.log", "identifier", ["vault_sync_owner"])
_q("i3", "Alembic migration 0042", "identifier", ["hc_deploy_fail"])
_q("i4", "stage-01.example.test", "identifier", ["infra_staging"])
_q("i5", "100.64.0.12", "identifier", ["infra_vpn"])
_q("i6", "MEM0_IDLE_TIMEOUT", "identifier", ["nr_idle"])

# multi-hop: the answer needs every listed memory
_q("m1", "nova-recall 벡터 저장소는 언제 백업돼?", "multi_hop",
   ["chroma_main_backup", "nr_vector_store"], project="nova-recall",
   need_all=["nr_vector_store", "chroma_main_backup"])
_q("m2", "Where does the job that backs up nova-recall vectors write its log?", "multi_hop",
   ["vault_sync_owner", "chroma_main_backup"], project="nova-recall",
   need_all=["chroma_main_backup", "vault_sync_owner"])
_q("m3", "harbor-cms 마이그레이션 도구가 뭐고 그것 때문에 터진 배포는?", "multi_hop",
   ["hc_db", "hc_deploy_fail"], project="harbor-cms", need_all=["hc_db", "hc_deploy_fail"])
_q("m4", "shop-scout 429 원인과 이후 정한 요청 한도", "multi_hop", ["ss_ban", "ss_lesson"],
   project="shop-scout", need_all=["ss_ban", "ss_lesson"])
_q("m5", "ledger-bot 주문은 어느 계좌로 나가고 한도는 얼마야?", "multi_hop",
   ["lb_broker", "lb_new_limit"], project="ledger-bot",
   need_all=["lb_broker", "lb_new_limit"], invalid=["lb_old_limit"])

# no stored answer (topically adjacent memories exist)
_q("n1", "harbor-cms CDN은 어디 걸 쓰지?", "no_answer", project="harbor-cms")
_q("n2", "pixel-forge GPU 예산은 얼마로 잡았지?", "no_answer", project="pixel-forge")
_q("n3", "What payment provider does nova-recall use?", "no_answer", project="nova-recall")
_q("n4", "ledger-bot 해외주식 수수료율은?", "no_answer", project="ledger-bot")
_q("n5", "blog-press 유튜브 업로드 시간은?", "no_answer", project="blog-press")
_q("n6", "Which Kubernetes cluster hosts shop-scout?", "no_answer", project="shop-scout")
_q("n7", "nova-notes 다크모드 기본값은?", "no_answer", project="nova-notes")
_q("n8", "recall-cloud SLA 목표가 몇 퍼센트야?", "no_answer", project="recall-cloud")
_q("n9", "사용자 생일이 언제야?", "no_answer")
_q("n10", "What is the office Wi-Fi password?", "no_answer")
_q("n11", "nova-recall staging token rotation schedule", "no_answer", project="nova-recall",
   invalid=["other_user_note"])
_q("n12", "quill-docs 결제 웹훅 재시도 정책은?", "no_answer")

# valid-time questions (capability: needs as_of)
_q("t1", "ledger-bot 1회 주문 한도는?", "as_of", ["lb_old_limit"], project="ledger-bot",
   invalid=["lb_new_limit"], as_of="2026-08-15")
_q("t2", "recall-mcp 기본 임베더는 뭐였지?", "as_of", ["nr_embed_old"], project="nova-recall",
   invalid=["nr_embed_decision"], as_of="2026-04-15")
_q("t3", "dockside-cms 페이지 캐시 설정", "as_of", ["hc_cache_old"], project="harbor-cms",
   invalid=["hc_cache_new"], as_of="2026-03-01")
_q("t4", "nova-recall에서 지금 작업 중인 게 뭐야?", "as_of", [], project="nova-recall",
   invalid=["wm_current_task"])

QUERIES = Q

# Categories whose answers need a capability the baseline simply does not have
# (valid time). Reported separately so they do not inflate the core comparison.
CAPABILITY_CATS = {"as_of"}
CORE_CATS = {"xling_ko2en", "xling_en2ko", "alias", "similar_project", "correction",
             "episodic", "identifier", "multi_hop"}


# ---- deterministic fillers ------------------------------------------------------
_F_PROJECTS = ["atlas-api", "orbit-ui", "quill-docs", "sonar-alerts", "mesa-etl",
               "kite-mobile", "delta-sync", "ember-chat", "fjord-search", "glint-analytics",
               "harbor-metrics", "pixel-cast"]
_F_DB = ["PostgreSQL", "MySQL", "SQLite", "MongoDB", "ClickHouse", "DuckDB"]
_F_CACHE = ["Redis", "Memcached", "an in-process LRU", "Varnish"]
_F_MODEL = ["bge-small-en-v1.5", "gte-base", "e5-base-v2", "nomic-embed-text",
            "jina-embeddings-v2-small", "mxbai-embed-large", "all-mpnet-base-v2"]
_F_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
_F_DAYS_KO = ["월요일", "화요일", "수요일", "목요일", "금요일"]
_F_ERR = ["connection pool exhaustion", "a memory leak in the worker", "TLS handshake errors",
          "disk full on /var", "a stuck queue consumer", "DNS timeouts"]
_F_ERR_KO = ["커넥션 풀 고갈", "워커 메모리 누수", "TLS 핸드셰이크 오류", "디스크 용량 부족",
             "큐 컨슈머 멈춤", "DNS 타임아웃"]
_F_FIX = ["raising the pool size", "pinning the previous version", "rotating the certificate",
          "moving logs to a bigger volume", "adding a watchdog restart", "caching DNS locally"]
_F_FIX_KO = ["풀 크기 확대", "이전 버전 고정", "인증서 교체", "로그 볼륨 이전", "감시 재시작 추가",
             "로컬 DNS 캐시"]
_F_ENV = ["FEATURE_FLAGS", "MAX_WORKERS", "LOG_LEVEL", "RETRY_LIMIT", "BATCH_SIZE",
          "QUEUE_TIMEOUT"]
_F_WHAT = ["worker concurrency", "log verbosity", "retry attempts", "batch size",
           "queue timeout"]
_F_WHAT_KO = ["워커 동시성", "로그 상세도", "재시도 횟수", "배치 크기", "큐 타임아웃"]
_F_DEST = ["the NAS", "an S3-compatible bucket", "the backup VM", "cold storage"]
_F_TEAM = ["platform", "data", "mobile", "growth", "infra"]

_EN_T = [
    "{p} API listens on port {port} in {env}.",
    "{p} stores its data in {db}; the connection pool size is {n}.",
    "{p} caches {thing} in {cache} with a TTL of {ttl} minutes.",
    "{p} deploys every {day} at {hh}:00 through the CI pipeline.",
    "The {p} nightly job runs at {hh}:{mm} and writes reports to /srv/{p}/reports.",
    "{p} semantic search uses the {model} embedding model.",
    "{p} compared {model} and {model2} for retrieval; {model} reached MRR 0.{mrr}.",
    "{date} {p} incident: {err} after an upgrade; fixed by {fix}.",
    "{p} env var {env_var}={val} controls {what}.",
    "The {team} team owns the {p} on-call rotation; pager handoff is on {day}.",
    "{p} backups are copied to {dest} every {freq} hours.",
]
_KO_T = [
    "{p} 서버는 {env} 환경에서 {port} 포트를 쓴다.",
    "{p}는 {db}를 기본 DB로 쓰고 커넥션 풀은 {n}개다.",
    "{p} 캐시는 {cache}에 {ttl}분 동안 저장한다.",
    "{p} 배포는 매주 {day_ko} {hh}시에 CI 파이프라인으로 한다.",
    "{p} 야간 작업은 {hh}:{mm}에 돌고 결과를 /srv/{p}/reports에 쓴다.",
    "{p} 검색은 {model} 임베딩 모델을 쓴다.",
    "{p}에서 {model}과 {model2}를 비교했더니 {model}의 MRR이 0.{mrr}였다.",
    "{date} {p} 장애: 업그레이드 뒤 {err_ko} 발생, {fix_ko}로 해결했다.",
    "{p} 환경변수 {env_var}={val}는 {what_ko}를 제어한다.",
    "{p} 백업은 {freq}시간마다 백업 서버로 복사된다.",
]


def _filler_values(r: random.Random, p: str) -> dict:
    model, model2 = r.sample(_F_MODEL, 2)
    i_err = r.randrange(len(_F_ERR))
    i_env = r.randrange(len(_F_WHAT))
    month, day = r.randint(1, 12), r.randint(1, 28)
    return dict(
        p=p, port=r.choice([3000, 5432, 6379, 7000, 8080, 8443, 9000, 9200]),
        env=r.choice(["staging", "production", "dev"]), db=r.choice(_F_DB), n=r.choice([5, 10, 20, 40]),
        thing=r.choice(["API responses", "session tokens", "search results", "thumbnails"]),
        cache=r.choice(_F_CACHE), ttl=r.choice([5, 10, 15, 30, 60]),
        day=r.choice(_F_DAYS), day_ko=r.choice(_F_DAYS_KO), hh=r.randint(1, 23),
        mm=r.choice(["00", "15", "30", "45"]), model=model, model2=model2,
        mrr=r.randint(55, 95), date=f"2026-{month:02d}-{day:02d}",
        err=_F_ERR[i_err], fix=_F_FIX[i_err], err_ko=_F_ERR_KO[i_err], fix_ko=_F_FIX_KO[i_err],
        env_var=_F_ENV[i_env], val=r.choice(["1", "4", "debug", "30", "500"]),
        what=_F_WHAT[i_env], what_ko=_F_WHAT_KO[i_env], team=r.choice(_F_TEAM),
        dest=r.choice(_F_DEST), freq=r.choice([6, 12, 24]),
    )


def fillers(n: int = 260, seed: int = 20261220) -> list:
    """Deterministic filler memories (same output for the same n/seed)."""
    r = random.Random(seed)
    out = []
    for i in range(n):
        p = _F_PROJECTS[i % len(_F_PROJECTS)]
        ko = (i % 3 == 0)
        templates = _KO_T if ko else _EN_T
        vals = _filler_values(r, p)
        if i % 9 == 4:   # a long multi-sentence note
            parts = [t.format(**_filler_values(r, p)) for t in r.sample(templates, 6)]
            text = " ".join(parts)
        else:
            text = r.choice(templates).format(**vals)
        month, day = r.randint(1, 12), r.randint(1, 28)
        out.append(dict(key=f"filler_{i:03d}", text=text, tags=[p],
                        type=r.choice(["fact", "decision", "event", "context", ""]),
                        created=f"2026-{month:02d}-{day:02d}"))
    return out


def corpus() -> list:
    return LABELED + fillers()
