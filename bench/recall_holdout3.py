"""Holdout 3 -- frozen BEFORE the latency, cold-start, default-answer-size
and weak-match quality changes; scored at production-like scale.

Fictional and de-identified like the other sets. These labeled memories are
embedded in the large generated corpus of bench/synth_corpus.py (~2.3k long
bilingual notes), so every query competes with realistic distractors.

Focus: questions whose only matches are WEAK (shared vocabulary, absent fact),
Korean questions about an English record stored under an OLD project name, and
exact technical identifiers -- the last two must not regress while the first
improves. `split` is "tune" (allowed for adjusting thresholds) or "test" (only
reported; its first run is the independent result).
"""
PROJECTS = {
    "aurora-ledger": ["sunbeam-books"],
    "tidepool-sync": ["kelp-share"],
}

LABELED = [
    dict(key="h3_recon", tags=["sunbeam-books"], type="fact", created="2026-03-04",
         text="sunbeam-books reconciles the bank feeds every night with the job recon-nightly "
              "at 01:15 KST; when it fails it pages the ledger on-call and leaves a summary in "
              "the reconciliation channel. Typical runtime is 6-8 minutes for 40k rows."),
    dict(key="h3_fx", tags=["sunbeam-books"], type="decision", created="2026-03-11",
         text="sunbeam-books caches FX rates for 15 minutes (LEDGER_FX_CACHE_TTL=900) because "
              "the rate provider throttles above 60 requests per minute."),
    dict(key="h3_export", tags=["aurora-ledger"], type="fact", created="2026-08-02",
         text="aurora-ledger 월말 내보내기는 /srv/aurora/exports/fx-rates.parquet 와 "
              "ledger-close.csv 두 파일로 떨어진다. 파일은 30일 뒤 아카이브로 옮겨진다."),
    dict(key="h3_err", tags=["aurora-ledger"], type="error", created="2026-09-17",
         text="E_RECON_7731 means the bank feed arrived with a duplicated statement id; "
              "aurora-ledger skips the batch and the fix is to re-pull the feed for that day."),
    dict(key="h3_port", tags=["aurora-ledger"], type="fact", created="2026-08-05",
         text="aurora-ledger API listens on port 7811 behind the gateway host "
              "recon-01.example.test."),
    dict(key="h3_rename", tags=["aurora-ledger"], type="event", created="2026-07-30",
         text="sunbeam-books 프로젝트 이름을 aurora-ledger 로 바꿨다. 저장소와 배포 이름도 같이 바꿨다."),
    dict(key="h3_lens_gpu", tags=["aurora-lens"], type="fact", created="2026-05-20",
         text="aurora-lens renders previews on the build box with an RTX 4090 and caps "
              "concurrent renders at 3."),
    dict(key="h3_lens_cache", tags=["aurora-lens"], type="fact", created="2026-05-22",
         text="aurora-lens 썸네일 캐시는 7일 동안 보관하고 매주 일요일에 정리한다."),
    dict(key="h3_tide_conflict", tags=["kelp-share"], type="decision", created="2026-02-14",
         text="kelp-share resolves sync conflicts with last-writer-wins per field, and keeps "
              "the losing value in a conflict log for 14 days."),
    dict(key="h3_tide_rename", tags=["tidepool-sync"], type="event", created="2026-06-01",
         text="Renamed kelp-share to tidepool-sync after the branding review."),
    dict(key="h3_tide_quota", tags=["tidepool-sync"], type="fact", created="2026-06-10",
         text="tidepool-sync 무료 플랜은 기기 3대, 저장 용량 5GB 로 제한한다."),
    dict(key="h3_tide_ws", tags=["tidepool-sync"], type="instruction", created="2026-06-12",
         text="Always reconnect the tidepool-sync websocket with exponential backoff capped at "
              "30 seconds; never retry faster than once per second."),
    dict(key="h3_pref_units", tags=["preferences"], type="preference", created="2026-01-20",
         text="사용자는 숫자 단위를 표에서 SI 접두어(k, M, G)로 짧게 쓰는 걸 선호한다."),
    dict(key="h3_ops_cron", tags=["infra"], type="fact", created="2026-04-03",
         text="The shared build box runs housekeeping cron jobs at 04:40 and keeps their logs "
              "under /var/log/housekeeping for 10 days."),
]

Q = []


def _q(qid, q, cat, split, expect=(), project=None, invalid=()):
    Q.append(dict(id=qid, q=q, cat=cat, split=split, expect=list(expect), project=project,
                  invalid=list(invalid), need_all=[], as_of=None))


# Korean question -> English record under the OLD project name (must not regress)
_q("w1", "aurora-ledger 은행 거래 대사 작업은 몇 시에 돌아?", "alias_ko2en", "tune", ["h3_recon"],
   project="aurora-ledger")
_q("w2", "aurora-ledger 환율 캐시는 몇 분이야?", "alias_ko2en", "test", ["h3_fx"],
   project="aurora-ledger")
_q("w3", "tidepool-sync 동기화 충돌은 어떻게 해결해?", "alias_ko2en", "tune", ["h3_tide_conflict"],
   project="tidepool-sync")
_q("w4", "tidepool-sync 이전 이름이 뭐였지?", "alias_ko2en", "test", ["h3_tide_rename"],
   project="tidepool-sync")
_q("w5", "aurora-ledger 대사 작업 실패하면 누구한테 알림 가?", "alias_ko2en", "test", ["h3_recon"],
   project="aurora-ledger")
# exact technical identifiers (must not regress)
_q("w6", "LEDGER_FX_CACHE_TTL", "identifier", "tune", ["h3_fx"])
_q("w7", "E_RECON_7731", "identifier", "test", ["h3_err"])
_q("w8", "/srv/aurora/exports/fx-rates.parquet", "identifier", "test", ["h3_export"])
_q("w9", "recon-01.example.test", "identifier", "tune", ["h3_port"])
_q("w10", "port 7811", "identifier", "test", ["h3_port"])
# look-alike projects
_q("w11", "aurora-lens GPU는 뭐 써?", "lookalike", "tune", ["h3_lens_gpu"], project="aurora-lens",
   invalid=["h3_fx", "h3_recon"])
_q("w12", "aurora-ledger API port", "lookalike", "test", ["h3_port"], project="aurora-ledger",
   invalid=["h3_lens_gpu"])
_q("w13", "aurora-lens 썸네일 캐시 보관 기간", "lookalike", "test", ["h3_lens_cache"],
   project="aurora-lens", invalid=["h3_fx"])
# ordinary questions
_q("w14", "tidepool-sync 무료 플랜 제한", "general", "tune", ["h3_tide_quota"], project="tidepool-sync")
_q("w15", "How should the tidepool-sync websocket reconnect?", "general", "test", ["h3_tide_ws"],
   project="tidepool-sync")
_q("w16", "표에서 숫자 단위는 어떻게 써?", "general", "test", ["h3_pref_units"])
_q("w17", "When do the housekeeping cron jobs run on the build box?", "general", "tune",
   ["h3_ops_cron"])
_q("w18", "aurora-ledger 월말 내보내기 파일은 어디에 떨어져?", "general", "test", ["h3_export"],
   project="aurora-ledger")
# WEAK-only: shared vocabulary, the asked fact is not stored anywhere
_q("n1", "aurora-ledger 감사 로그 보관 기간은?", "weak_noanswer", "tune", project="aurora-ledger")
_q("n2", "tidepool-sync 모바일 푸시 알림 설정", "weak_noanswer", "test", project="tidepool-sync")
_q("n3", "What GPU does aurora-ledger use?", "weak_noanswer", "test", project="aurora-ledger")
_q("n4", "aurora-lens 결제 실패 재시도 정책", "weak_noanswer", "tune", project="aurora-lens")
_q("n5", "tidepool-sync 데이터베이스 백업 주기", "weak_noanswer", "test", project="tidepool-sync")
_q("n6", "aurora-ledger 대시보드 다크 모드 기본값", "weak_noanswer", "test", project="aurora-ledger")
_q("n7", "build box GPU 드라이버 버전", "weak_noanswer", "tune")
_q("n8", "사용자가 선호하는 커밋 메시지 언어는?", "weak_noanswer", "test")
_q("n9", "aurora-lens API rate limit", "weak_noanswer", "test", project="aurora-lens")
_q("n10", "tidepool-sync 웹훅 서명 키 교체 주기", "weak_noanswer", "tune", project="tidepool-sync")

QUERIES = Q
