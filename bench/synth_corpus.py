"""Deterministic, fictional, production-SCALE corpus for latency/token/quality runs.

~2.3k long bilingual (Korean/English) notes across ~45 made-up projects, rich in
identifiers (env vars, paths, hosts under example.test, ports, versions, error
codes, job names) like real developer notes, plus a large sidecar (archived
versions, usage stats, provenance) of ~3 MB -- the shape of a real store without
any real content. Frozen together with bench/recall_holdout3.py.
"""
import random

PROJECTS = [
    "orbit-ui", "atlas-api", "quill-docs", "sonar-alerts", "mesa-etl", "kite-mobile",
    "delta-sync", "ember-chat", "fjord-search", "glint-analytics", "harbor-metrics",
    "pixel-cast", "rivet-queue", "saffron-cms", "tundra-store", "umbra-auth", "vortex-cdn",
    "willow-forms", "xenon-batch", "yarrow-maps", "zephyr-mail", "basalt-billing",
    "cobalt-crm", "dune-scheduler", "elm-notify", "flint-ledger", "garnet-video",
    "hazel-wiki", "iris-vision", "juniper-ci", "krill-proxy", "lotus-shop", "magma-logs",
    "nimbus-backup", "onyx-reports", "prism-design", "quartz-export", "raven-crawler",
    "sable-voice", "tidal-stream", "upland-iot", "vale-hr", "wren-survey", "yucca-fleet",
    "zinnia-events",
]
SVC = ["api", "worker", "gateway", "db", "cache", "cron", "web", "ingest", "render", "auth"]
TOOLS = ["Redis", "PostgreSQL", "SQLite", "Kafka", "RabbitMQ", "NATS", "nginx", "Caddy",
         "Grafana", "Prometheus", "Sentry", "Terraform", "Ansible", "Helm", "Argo CD",
         "Playwright", "FFmpeg", "DuckDB", "ClickHouse", "MinIO", "Celery", "Temporal"]
WORDS = ["cache", "queue", "export", "import", "render", "sync", "billing", "search", "upload",
         "thumbnail", "session", "webhook", "invoice", "report", "backup", "index", "deploy",
         "crawler", "notify", "token", "retry", "quota", "audit", "metrics", "schema"]
KO_TOPICS = ["배포", "캐시", "로그", "백업", "알림", "재시도", "결제", "웹훅", "대시보드", "권한",
             "큐", "인덱스", "썸네일", "세션", "요금", "보고서", "마이그레이션", "모니터링",
             "장애", "점검", "용량", "속도 제한", "키 교체", "데이터베이스", "검색"]
ROLES = ["on-call engineer", "release manager", "QA lead", "platform team", "data team",
         "support desk", "security reviewer", "SRE rotation"]
KO_ROLES = ["당번 엔지니어", "릴리스 담당", "QA 리드", "플랫폼 팀", "데이터 팀", "지원팀", "보안 검토자"]
TYPES = ["fact", "fact", "fact", "decision", "decision", "instruction", "event", "event",
         "learning", "observation", "context", "error", "preference", "artifact"]


def _ident(r, proj):
    w = r.choice(WORDS)
    return r.choice([
        f"{proj.split('-')[0].upper()}_{w.upper()}_{r.choice(['TTL', 'LIMIT', 'MAX', 'TIMEOUT', 'BATCH'])}"
        f"={r.choice([5, 10, 30, 60, 90, 120, 300, 600, 900, 3600])}",
        f"/srv/{proj}/{w}/{r.choice(['current', 'archive', 'tmp', 'out'])}/{w}-{r.randint(1, 99):02d}"
        f".{r.choice(['json', 'csv', 'parquet', 'log', 'yaml'])}",
        f"{r.choice(SVC)}-{r.randint(1, 12):02d}.{proj}.example.test",
        f"port {r.choice([3000, 5432, 6379, 7000, 8080, 8443, 9000, 9090, 9443])}{r.randint(0, 9)}"[:9],
        f"v{r.randint(0, 4)}.{r.randint(0, 19)}.{r.randint(0, 9)}",
        f"E_{w.upper()}_{r.randint(1000, 9999)}",
        f"{proj}-{w}-{r.choice(['nightly', 'hourly', 'weekly', 'backfill'])}",
        f"{w.capitalize()}{r.choice(['Service', 'Worker', 'Client', 'Planner', 'Store'])}",
    ])


def _en(r, proj):
    t, w, tool, role = r.choice(TOOLS), r.choice(WORDS), r.choice(TOOLS), r.choice(ROLES)
    i1, i2 = _ident(r, proj), _ident(r, proj)
    n, hh, mm = r.choice([3, 5, 7, 14, 30, 90]), r.randint(0, 23), r.choice([0, 10, 15, 30, 45])
    return r.choice([
        f"{proj} keeps its {w} state in {t}; the setting {i1} was tuned after load tests.",
        f"The {w} job for {proj} runs at {hh:02d}:{mm:02d} and writes to {i2}.",
        f"If {i1} shows up in the {proj} logs, restart the {w} worker and tell the {role}.",
        f"{proj} decided to move {w} from {t} to {tool} because of operational cost.",
        f"Retention for {proj} {w} data is {n} days; older files go to cold storage.",
        f"Alerts for {proj} {w} failures go to the {role} through the paging tool.",
        f"{proj} caps {w} requests at {r.choice([10, 30, 60, 120, 600])} per minute per client.",
        f"During the {proj} incident the {w} queue backed up for {r.randint(5, 90)} minutes; "
        f"root cause was {i1}.",
        f"Benchmark for {proj} {w}: p50 {r.randint(5, 300)} ms, p95 {r.randint(300, 1500)} ms "
        f"on {r.choice(['the laptop', 'staging', 'a 2-core VM'])}.",
        f"Use {i2} when debugging {proj}; it is safe to delete after {n} days.",
        f"{proj} renders {w} previews with {tool} and limits concurrency to {r.randint(1, 8)}.",
        f"Runbook: drain {proj} {w}, apply {i1}, then re-enable traffic gradually.",
        f"The {role} reviews {proj} {w} changes every {r.choice(['Monday', 'Wednesday', 'Friday'])}.",
        f"{proj} rotates its {w} signing keys every {n} days via {i2}.",
        f"Dark mode is the default theme in {proj} since {i1}.",
        f"{proj} retries failed {w} calls {r.randint(2, 6)} times with jittered backoff.",
        f"{proj} stores {w} backups in {tool} snapshots taken at {hh:02d}:00.",
    ])


def _ko(r, proj):
    topic, t, role = r.choice(KO_TOPICS), r.choice(TOOLS), r.choice(KO_ROLES)
    i1, i2 = _ident(r, proj), _ident(r, proj)
    n, hh = r.choice([3, 5, 7, 14, 30, 90]), r.randint(0, 23)
    return r.choice([
        f"{proj} {topic} 설정은 {i1} 로 맞춰 두었다.",
        f"{proj} {topic} 작업은 매일 {hh:02d}시에 돌고 결과는 {i2} 에 남는다.",
        f"{proj} 에서 {topic} 문제가 생기면 {role}에게 먼저 알린다.",
        f"{proj} {topic} 데이터는 {n}일 동안 보관하고 그 뒤에 정리한다.",
        f"{proj} 는 {topic} 처리를 {t} 로 옮기기로 결정했다.",
        f"{proj} {topic} 장애는 {i1} 때문이었고 재시작으로 복구했다.",
        f"{proj} {topic} 속도는 평균 {r.randint(10, 900)}ms 정도였다.",
        f"{proj} {topic} 관련 키는 {n}일마다 교체한다.",
        f"{proj} {topic} 은 {role}가 매주 점검한다.",
        f"{proj} 대시보드에서 {topic} 지표를 {i2} 로 확인할 수 있다.",
        f"{proj} {topic} 재시도는 최대 {r.randint(2, 6)}번까지만 한다.",
        f"{proj} {topic} 백업은 {t} 스냅샷으로 남긴다.",
    ])


def _note(r, proj, target):
    ko = r.random() < 0.6
    parts = []
    while len(" ".join(parts)) < target:
        parts.append(_ko(r, proj) if (r.random() < 0.8) == ko else _en(r, proj))
    return " ".join(parts)


def corpus(n: int = 2300, seed: int = 20261221) -> list:
    """[{key, text, tags, type, created, history: [old texts], access, status}]"""
    r = random.Random(seed)
    out = []
    for k in range(n):
        proj = r.choice(PROJECTS)
        target = int(min(5200, max(120, r.lognormvariate(6.65, 0.42))))
        if r.random() < 0.04:
            target = r.randint(2500, 5200)            # long meeting-style notes
        month, day = r.randint(1, 12), r.randint(1, 28)
        text = _note(r, proj, target)
        hist = [_note(r, proj, max(100, int(target * r.uniform(0.6, 1.1))))
                for _ in range(r.choice([0, 0, 0, 1, 1, 2, 3]))]
        out.append(dict(key=f"s{k:04d}", text=text, tags=[proj] + ([r.choice(["infra", "ops"])]
                                                                   if r.random() < 0.1 else []),
                        type=r.choice(TYPES), created=f"2026-{month:02d}-{day:02d}",
                        history=hist, access=r.randint(0, 40),
                        status=("superseded" if r.random() < 0.02 else
                                "retired" if r.random() < 0.005 else "")))
    return out
