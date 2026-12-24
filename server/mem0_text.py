"""Bilingual (Korean/English) text analysis for recall v2. Pure stdlib.

Why: the v1 lexical path tokenizes `[a-z0-9]+|[^\\x00-\\x7f]+`, so a Korean word
keeps its particle ("임베딩은" != "임베딩") and nothing links "임베딩" to
"embedding". A Korean question about an English memory therefore had no lexical
signal at all and depended entirely on the embedder's cross-lingual reach.

This module provides, deterministically and without any model:
  - doc_tokens(text): index tokens -- stemmed English words, digit runs, whole
    identifiers ("proxy_rotate_every"), Hangul runs with particles stripped, and
    Hangul bigrams (so "화면공유" meets "화면 공유");
  - analyze_query(query, scope_terms): the query as weighted CONCEPTS, each with
    alternative surface forms (stem, glossary translations, bigrams), plus cues
    (event-style question, mentioned scope terms);
  - a small KO<->EN glossary of developer vocabulary (extensible by the user with
    a JSON file, see load_user_glossary).
"""
import os
import re
import json
import functools
import unicodedata

# ---- glossary --------------------------------------------------------------------
# Each group is ONE concept: every surface form expands to every other one. Groups
# hold developer/ops vocabulary that shows up in a working memory, in both
# languages (including Hangul transliterations of English terms). Matching is done
# on normalized forms (English stemmed, Korean particles stripped), so list the
# base forms; inflections are covered by the normalizer.
GLOSSARY = [
    ["embedding", "embedder", "embed", "임베딩", "임베더", "임베드"],
    ["model", "모델"],
    ["compare", "comparison", "benchmark", "bench", "versus", "vs", "eval", "evaluation",
     "evaluate", "비교", "벤치마크", "평가"],
    ["result", "outcome", "score", "결과", "점수", "성적"],
    ["search", "retrieval", "retrieve", "lookup", "검색", "조회"],
    ["recall", "회상", "리콜"],
    ["memory", "메모리", "기억"],
    ["store", "storage", "save", "persist", "저장", "보관", "저장소"],
    ["vector", "벡터"],
    ["database", "db", "데이터베이스", "디비"],
    ["config", "configuration", "setting", "설정", "구성"],
    ["environment", "env", "환경", "환경변수"],
    ["variable", "변수"],
    ["path", "경로"],
    ["directory", "folder", "dir", "디렉터리", "디렉토리", "폴더"],
    ["file", "파일"],
    ["port", "포트"],
    ["server", "서버"],
    ["backend", "백엔드"],
    ["frontend", "프론트엔드", "프런트엔드"],
    ["proxy", "프록시"],
    ["client", "클라이언트"],
    ["host", "호스트"],
    ["address", "addr", "url", "주소"],
    ["remote", "원격"],
    ["connect", "connection", "access", "접속", "연결", "접근"],
    ["network", "tailnet", "vpn", "네트워크"],
    ["deploy", "deployment", "release", "rollout", "배포", "릴리스", "출시"],
    ["build", "빌드"],
    ["test", "테스트"],
    ["error", "failure", "fail", "bug", "exception", "오류", "에러", "실패", "버그"],
    ["incident", "outage", "장애", "사고", "중단"],
    ["cause", "reason", "why", "원인", "이유"],
    ["fix", "repair", "resolve", "solution", "수정", "해결", "고침"],
    ["decision", "decide", "choose", "chose", "choice", "pick", "select", "결정", "선택",
     "채택"],
    ["default", "기본", "기본값", "디폴트"],
    ["prefer", "preference", "like", "선호", "취향"],
    ["style", "tone", "스타일", "말투", "어조", "문체"],
    ["reply", "answer", "response", "답변", "응답", "대답"],
    ["short", "concise", "terse", "brief", "짧게", "간결", "짧은"],
    ["korean", "한국어", "한글"],
    ["english", "영어"],
    ["language", "언어"],
    ["multilingual", "다국어"],
    ["schedule", "scheduled", "cron", "crontab", "일정", "스케줄", "예약", "크론"],
    ["time", "hour", "o'clock", "시간", "시각"],
    ["daily", "everyday", "nightly", "매일", "야간"],
    ["weekly", "매주"],
    ["interval", "period", "cycle", "every", "주기", "간격", "마다"],
    ["meeting", "회의", "미팅"],
    ["deadline", "due", "마감", "기한"],
    ["backup", "snapshot", "백업", "스냅샷"],
    ["restore", "recover", "recovery", "rollback", "복원", "복구", "롤백"],
    ["delete", "remove", "삭제", "제거"],
    ["update", "change", "modify", "업데이트", "변경", "갱신", "수정사항"],
    ["rename", "renamed", "rebrand", "이름변경", "개명", "이름"],
    ["old", "previous", "former", "legacy", "이전", "예전", "옛"],
    ["new", "신규", "새"],
    ["password", "passwd", "secret", "credential", "비밀번호", "암호", "패스워드"],
    ["key", "키"],
    ["token", "토큰"],
    ["log", "logs", "로그"],
    ["crawler", "crawl", "scraper", "scrape", "크롤러", "크롤링", "수집기"],
    ["collect", "gather", "수집"],
    ["price", "pricing", "가격"],
    ["screen", "display", "화면"],
    ["share", "sharing", "공유"],
    ["launcher", "런처"],
    ["run", "execute", "launch", "실행", "구동", "돌려", "돌림"],
    ["start", "시작"],
    ["stop", "shutdown", "중지", "종료"],
    ["restart", "재시작"],
    ["idle", "유휴", "대기"],
    ["timeout", "타임아웃", "제한시간"],
    ["limit", "cap", "quota", "한도", "제한", "상한"],
    ["latency", "speed", "fast", "slow", "지연", "속도", "빠른", "느린"],
    ["performance", "성능"],
    ["accuracy", "precision", "정확도", "정확성"],
    ["user", "사용자", "유저"],
    ["permission", "privilege", "권한"],
    ["auth", "authentication", "login", "인증", "로그인"],
    ["payment", "billing", "결제", "과금"],
    ["fee", "commission", "수수료"],
    ["cost", "price", "budget", "비용", "예산"],
    ["free", "무료"],
    ["image", "thumbnail", "picture", "이미지", "썸네일", "사진"],
    ["video", "영상", "동영상"],
    ["size", "width", "resolution", "크기", "사이즈", "해상도"],
    ["format", "포맷", "형식"],
    ["quality", "품질", "화질"],
    ["upscale", "upscaling", "업스케일", "확대"],
    ["blog", "블로그"],
    ["post", "article", "글", "게시물", "포스트"],
    ["publish", "발행", "게시"],
    ["index", "indexing", "색인", "인덱스", "인덱싱"],
    ["notification", "alert", "알림"],
    ["queue", "큐", "대기열"],
    ["job", "task", "work", "작업", "잡"],
    ["worker", "워커"],
    ["script", "스크립트"],
    ["command", "cmd", "명령", "명령어"],
    ["version", "버전"],
    ["upgrade", "업그레이드"],
    ["dependency", "package", "의존성", "패키지"],
    ["install", "설치"],
    ["migration", "migrate", "마이그레이션", "이관"],
    ["schema", "스키마"],
    ["similarity", "유사도"],
    ["duplicate", "중복"],
    ["conflict", "contradiction", "충돌", "모순"],
    ["merge", "병합", "통합", "머지"],
    ["approve", "approval", "승인"],
    ["reject", "거절", "반려"],
    ["feedback", "피드백"],
    ["relation", "relationship", "관계"],
    ["project", "프로젝트"],
    ["repository", "repo", "저장소명", "레포"],
    ["staging", "스테이징"],
    ["production", "prod", "운영", "프로덕션"],
    ["development", "dev", "개발"],
    ["local", "로컬"],
    ["container", "docker", "컨테이너", "도커"],
    ["cluster", "클러스터", "kubernetes", "k8s", "쿠버네티스"],
    ["cache", "캐시", "캐싱"],
    ["page", "페이지"],
    ["admin", "관리자", "어드민"],
    ["editor", "에디터", "편집기"],
    ["sync", "synchronize", "동기화", "싱크"],
    ["lock", "락", "잠금"],
    ["write", "writer", "쓰기"],
    ["read", "reader", "읽기"],
    ["account", "계좌", "계정"],
    ["order", "주문"],
    ["trade", "trading", "매매", "거래"],
    ["rebalance", "rebalancing", "리밸런싱", "리밸런스"],
    ["real", "실계좌", "실거래", "실제"],
    ["mock", "paper", "simulated", "모의", "모의투자"],
    ["selector", "셀렉터", "선택자"],
    ["detail", "상세"],
    ["card", "카드"],
    ["rotate", "rotation", "교체", "회전", "로테이션"],
    ["request", "요청"],
    ["rate", "비율", "율"],
    ["rule", "policy", "규칙", "정책"],
    ["commit", "커밋"],
    ["message", "메시지"],
    ["diff", "변경분"],
    ["refactor", "리팩터", "리팩토링"],
    ["fallback", "폴백", "대체"],
    ["descriptor", "fd", "디스크립터"],
    ["file descriptor", "파일디스크립터"],
    ["volume", "볼륨"],
    ["nas", "나스"],
    ["gpu", "그래픽카드", "graphics card", "rtx", "geforce", "radeon", "cuda"],
    ["bank", "banking", "은행"],
    ["exchange rate", "fx", "환율"],
    ["transaction", "거래"],
    ["reconcile", "reconciliation", "대사", "정산"],
    ["hybrid", "하이브리드"],
    ["fusion", "fuse", "융합", "결합"],
    ["working", "current", "ongoing", "now", "작업중", "진행중", "지금", "현재"],
    ["temporary", "temp", "임시"],
    ["mode", "dark", "모드", "다크모드"],
    ["wifi", "wi-fi", "와이파이"],
    ["office", "사무실"],
    ["birthday", "생일"],
    ["webhook", "웹훅"],
    ["retry", "재시도"],
    ["upload", "업로드"],
    ["youtube", "유튜브"],
    ["cdn", "씨디엔"],
    ["sla", "가용성"],
    ["number", "no", "번호", "넘버"],
    ["tool", "tooling", "utility", "도구", "툴"],
    ["window", "창", "시간대"],
    ["amount", "money", "금액", "돈"],
    ["date", "day", "날짜", "일자"],
    ["ip", "아이피"],
    # Hangul transliterations of common developer terms
    ["git", "깃"],
    ["github", "깃허브"],
    ["branch", "브랜치"],
    ["pipeline", "파이프라인"],
    ["domain", "도메인"],
    ["certificate", "cert", "인증서"],
    ["session", "세션"],
    ["cookie", "쿠키"],
    ["endpoint", "엔드포인트"],
    ["prompt", "프롬프트"],
    ["agent", "에이전트"],
    ["browser", "브라우저"],
    ["terminal", "터미널"],
    ["shell", "셸", "쉘"],
    ["redis", "레디스"],
    ["postgres", "postgresql", "포스트그레스"],
    ["nginx", "엔진엑스"],
    ["chrome", "크롬"],
]

# Generic head nouns ("번호", "방법", "value", ...): they shape a question but rarely
# appear in the answer ("port number?" -> "port 9443"), so they count half.
GENERIC = frozenset("""
번호 값 방법 방식 종류 목록 정보 내용 상태 여부 위치 경우 문제 부분 기준 사항 관련 대상
설정 구성 규칙 정책 원인 이유 목적 용도 역할
number value way method kind list info information detail location thing part case problem
config configuration setting rule policy reason cause purpose role
""".split())
W_GENERIC = 0.5

# The owner of the notes. "user bicycle" asks WHOSE, not only what: any note may say "the
# user", so sharing nothing but this word is no evidence that a note has the answer.
# (Plural "users" and identifiers such as user-service are about a product.)
OWNER = frozenset("user 사용자 유저".split())

# English phrasal verbs that name one thing ("backs up" -> backup): joined before
# tokenizing, in queries and memories alike.
_PHRASAL = [
    (re.compile(r"\b(?:back|backs|backed|backing)\s+up\b"), "backup"),
    (re.compile(r"\b(?:set|sets|setting)\s+up\b"), "setup"),
    (re.compile(r"\b(?:log|logs|logged|logging)\s+in\b"), "login"),
    (re.compile(r"\b(?:sign|signs|signed|signing)\s+in\b"), "login"),
    (re.compile(r"\b(?:roll|rolls|rolled|rolling)\s+back\b"), "rollback"),
    (re.compile(r"\b(?:shut|shuts|shutting)\s+down\b"), "shutdown"),
    (re.compile(r"\b(?:clean|cleans|cleaned|cleaning)\s+up\b"), "cleanup"),
    (re.compile(r"\b(?:look|looks|looked|looking)\s+up\b"), "lookup"),
    (re.compile(r"\b(?:start|starts|started|starting)\s+up\b"), "startup"),
]

# Recognizable value shapes get a marker token, so "포트"/"port" meets
# "127.0.0.1:8765" and "경로"/"path" meets "~/.x/y".
_SHAPES = [
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), ("ip", "address")),
    (re.compile(r"(?<![\d:])[a-z0-9.\-]+:\d{2,5}\b"), ("port",)),
    (re.compile(r"\bport\s+\d{2,5}\b"), ("port",)),
    (re.compile(r"https?://\S+"), ("url", "address")),
    (re.compile(r"(?:^|\s)(?:~|\.{1,2})?/[\w.\-]+(?:/[\w.\-]*)+"), ("path",)),
    (re.compile(r"\b\d{1,2}:\d{2}\b(?!:\d{2,5})"), ("time",)),
    (re.compile(r"\b20\d\d-\d\d-\d\d\b"), ("date",)),
]


def _phrasal(low: str) -> str:
    for rx, rep_ in _PHRASAL:
        low = rx.sub(rep_, low)
    return low


# "don't", "what's", "user's": the auxiliary and the ending are not words of the question
_CONTRACTED = re.compile(r"\b[a-z]+n['’]t\b|(?<=[a-z0-9가-힣])['’](?:s|re|ve|ll|d|m)\b")

# ---- stopwords (question scaffolding, not content) ---------------------------------
STOP_EN = frozenset("""
a an the of to in on for with at by from about into over under and or not no is are was were
be been being do does did done doing have has had having i we you he she it they me us my our
your their this that these those there here what which who whom whose when where why how can
could should would will shall may might must just also any some all each per via than then so
if as up out its it's let lets tell show give get got please again last first one
use used uses using know remember
""".split())

STOP_KO = frozenset("""
어떤 어떻게 어떤걸 무엇 무엇을 무슨 뭐 뭘 뭐야 뭐였지 뭐였어 뭔가 뭔지 언제 언제야 어디 어디서 어디에
누가 누구 왜 걸 것 거 게 그 이 저 좀 정도 관련 대해 대한 있는 있어 있었 있었지 없는 했어 했지 했나
하는 하고 하면 해줘 알려줘 알려 우리 내가 제가 너 그거 이거 저거 쓰지 써 쓰는 돼 되는 됐 됐어 인가
인지 얼마 얼마야 얼마로 뭘로 뭐로 무엇으로 몇 다시 어느 어디로 어디야 뭐지 뭐냐 뭐고 뭔데 몇시 무엇인가
무엇인지 마지막으로 처음 그리고 또 및 등 때 때문 거야 건지 건가 했던 하나
이랑 랑 과 와 는 은 이 가 을 를 에 의 도 만 로 으로 에서 까지 부터 해 줘 기억나 나 요
""".split())

# Particles / endings stripped from the END of a Hangul run (longest first). A
# strip is only applied when at least two syllables remain, so "회의" keeps its
# final syllable while "모델을" -> "모델".
_JOSA = sorted(set("""
에서는 으로는 에게서 까지는 부터는 이라는 이라고 에서도 으로도 하고는 했는데 했지만 했었지 했었나
했나요 했지요 했어요 합니다 하는지 이었지 이었나 였는지 였지 였나 였다 이다 입니다 인지 인가 에서
으로 에게 한테 까지 부터 처럼 보다 이랑 하고 이나 이며 이고 라는 라고 에는 에도 와는 과는 했지
했나 했던 했어 했다 하는 해서 하게 하면 되는 된다 됐다 됐지 돼서 이야 이지 이요 한다 하다 해요 하며
시킨다 시켰다 은 는 이 가 을 를
에 의 도 만 와 과 로 랑 나 요 지 야 냐 고 서 게 며 돼
""".split()), key=len, reverse=True)

_CORE_JOSA = frozenset("은는을를이가")
_HANGUL = re.compile(r"[가-힣]+")
_IDENT = re.compile(r"[a-z0-9]+(?:[._/:\-][a-z0-9]+)+")
_PIECE = re.compile(r"[a-z0-9]+|[가-힣]+")
_VOWELS = set("aeiouy")

# Cue words that make a question about a specific EVENT (a past run, an incident)
# rather than standing knowledge. Episodic memories are demoted unless one of
# these (or a date) appears.
_EVENT_CUES_KO = ("언제", "지난", "어제", "그저께", "엊그제", "오늘", "지난주", "저번", "당시", "그때",
                  "무슨 일", "있었", "났었", "났던", "터진", "터졌", "발생", "사고", "장애", "실패했",
                  "실패한", "맞았", "돌렸", "실행했", "로그", "이력", "히스토리", "며칠", "몇 월",
                  "몇월", "마지막으로")
_EVENT_CUES_EN = ("when", "last time", "yesterday", "ago", "happened", "incident", "outage",
                  "failed", "failure", "crash", "ran ", "run log", "history", "what happened",
                  "did we run", "postmortem", "post-mortem")
_DATE_RE = re.compile(r"\b20\d\d-\d\d(-\d\d)?\b|\d{1,2}월\s*\d{1,2}일|\b\d{1,2}/\d{1,2}\b")


@functools.lru_cache(maxsize=200_000)
def stem_en(w: str) -> str:
    """Conservative English stemmer (plural, -ing/-ed, trailing e). Deterministic;
    only meant to conflate obvious inflections for lexical matching."""
    if len(w) <= 3 or not w.isalpha():
        return w
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    for suf, keep in (("ing", 3), ("ed", 4)):
        if w.endswith(suf) and len(w) - len(suf) >= keep and _VOWELS & set(w[:-len(suf)]):
            w = w[:-len(suf)]
            if len(w) >= 3 and w[-1] == w[-2] and w[-1] not in "lsz":
                w = w[:-1]
            break
    if w.endswith("e") and len(w) > 4:
        w = w[:-1]
    return w


_JOSA_BY_LEN = {}
for _j in _JOSA:
    _JOSA_BY_LEN.setdefault(len(_j), set()).add(_j)
_JOSA_LENS = sorted(_JOSA_BY_LEN, reverse=True)


@functools.lru_cache(maxsize=200_000)
def strip_josa(run: str, strict: bool = False) -> str:
    """Strip one trailing particle/ending from a Hangul run when >= 2 syllables
    remain ("임베딩은" -> "임베딩", "모델을" -> "모델", "회의" -> "회의"). A
    two-syllable run ending in a core case particle ("큐는") loses it too unless
    `strict` (used for glossary entries such as "평가"). Longest ending first."""
    for n in _JOSA_LENS:
        if len(run) - n >= 2 and run[-n:] in _JOSA_BY_LEN[n]:
            return run[:-n]
    if not strict and len(run) == 2 and run[-1] in _CORE_JOSA:
        return run[:-1]
    return run


# Single Hangul syllables that, standing alone (typically glued to an ASCII word,
# "RAM을"), are particles rather than words.
_LONE_PARTICLES = frozenset("은는이가을를의에도와과로만")
# Endings that mark a Korean predicate ("막아", "정했지", "돌렸어"): such a word is
# question scaffolding more than content, so it weighs less in coverage.
_PREDICATE_ENDINGS = ("어", "아", "지", "요", "냐", "니", "까", "나", "다", "해", "돼", "줘",
                      "래", "죠", "네", "군", "했", "됐", "렸", "였", "았", "었", "켰", "웠")


def looks_predicate(tok: str) -> bool:
    return bool(_HANGUL.fullmatch(tok)) and tok.endswith(_PREDICATE_ENDINGS)


BIGRAM = "§"   # marks a Hangul bigram token, distinct from a real 2-syllable word


def _bigrams(run: str) -> list:
    """Bigram tokens of a Hangul word ("화면공유" -> §화면 §면공 §공유); a
    two-syllable word is its own bigram, so "화면 공유" and "화면공유" meet
    through the bigram class while the real word "번호" does not match the
    inside of "비밀번호" at full weight."""
    if len(run) == 2:
        return [BIGRAM + run]
    return [BIGRAM + run[i:i + 2] for i in range(len(run) - 1)] if len(run) >= 3 else []


def norm_word(tok: str, strict: bool = False) -> str:
    """Normalize one surface token the way the index does."""
    if _HANGUL.fullmatch(tok):
        return strip_josa(tok, strict)
    if tok.isalpha():
        return stem_en(tok)
    return tok


def norm_key(s: str) -> str:
    """Separator/case-insensitive key for matching tag and project names:
    'Only-My_Mem0ry' -> 'onlymymem0ry'."""
    return re.sub(r"[^0-9a-z가-힣]+", "", unicodedata.normalize("NFC", s or "").lower())


def word_pieces(text: str) -> list:
    """The words of a text in order, each as (as written, without its particle)."""
    return [(w, strip_josa(w)) if _HANGUL.fullmatch(w) else (w,)
            for w in _PIECE.findall((text or "").lower())]


def is_korean(text: str) -> bool:
    return bool(_HANGUL.search(text or ""))


def doc_tokens(text: str) -> list:
    """Index tokens for a memory (a multiset, order irrelevant)."""
    low = _phrasal((text or "").lower())
    out = []
    for rx, marks in _SHAPES:
        if rx.search(low):
            out.extend(marks)
    for m in _IDENT.finditer(low):            # whole identifiers, e.g. proxy_rotate_every
        out.append(m.group(0))
    for m in _PIECE.finditer(low):
        tok = m.group(0)
        if not tok.isalpha() and tok.isascii():
            out.append(tok)
        elif _HANGUL.fullmatch(tok):
            if len(tok) == 1 and tok in _LONE_PARTICLES:
                continue
            stem = strip_josa(tok)
            out.append(stem)
            if stem != tok:
                out.append(tok)
            out.extend(_bigrams(stem))
        else:
            out.append(stem_en(tok))
    return out


# ---- loanword transliteration (Hangul <-> Latin consonant skeleton) ----------------------
# Developer Korean is full of loanwords written in Hangul (지오코딩 = geocoding,
# 스레드 = thread, 프린터 = printer). No glossary can list them all, so both scripts
# are reduced to the same consonant skeleton with the usual Korean transcription
# rules (f/v/b -> p, s/z/j/ch/sh/soft g -> s, l/r -> r, non-rhotic r dropped,
# final ng -> n, vowels and h/w/y dropped). Equal skeletons of >= 3 consonants link
# a Hangul word and an English word of the same store, at reduced weight.
_CHO = "kknttrmppss" + "_" + "sssktph"
_CHO_MAP = ["k", "k", "n", "t", "t", "r", "m", "p", "p", "s", "s", "", "s", "s", "s", "k",
            "t", "p", ""]
_JONG_MAP = ["", "k", "k", "k", "n", "n", "n", "t", "r", "k", "m", "r", "r", "r", "p", "r",
             "m", "p", "p", "t", "t", "n", "t", "t", "k", "t", "p", ""]
_EN_MAP = {"b": "p", "f": "p", "v": "p", "p": "p", "c": "k", "k": "k", "q": "k", "g": "k",
           "x": "ks", "d": "t", "t": "t", "s": "s", "z": "s", "j": "s", "l": "r", "r": "r",
           "m": "m", "n": "n"}
W_TRANSLIT = 0.6
MIN_SKELETON = 3


def _collapse(chars) -> str:
    out = []
    for ch in chars:
        if ch and (not out or out[-1] != ch):
            out.append(ch)
    return "".join(out)


@functools.lru_cache(maxsize=200_000)
def skeleton_ko(word: str) -> str:
    parts = []
    for ch in word:
        code = ord(ch) - 0xAC00
        if not 0 <= code < 11172:
            return ""
        parts.append(_CHO_MAP[code // 588])
        parts.append(_JONG_MAP[code % 28])
    return _collapse("".join(parts))


@functools.lru_cache(maxsize=200_000)
def skeleton_en(word: str) -> str:
    w = (word or "").lower()
    if not w.isalpha():
        return ""
    for a, b in (("ph", "p"), ("th", "s"), ("sh", "s"), ("ch", "s"), ("ck", "k"), ("qu", "k")):
        w = w.replace(a, b)
    w = re.sub(r"ng$", "n", w)
    w = re.sub(r"c(?=[eiy])", "s", w)
    w = re.sub(r"g(?=[ei])", "s", w)
    out = []
    for i, ch in enumerate(w):
        nxt = w[i + 1] if i + 1 < len(w) else ""
        if ch in "aeiouywh":
            continue
        if ch == "r" and nxt not in tuple("aeiouy"):
            continue                            # non-rhotic: printer -> 프린터
        out.append(_EN_MAP.get(ch, ""))
    return _collapse("".join(out))


def doc_words(text: str) -> set:
    """Distinct lowercase word pieces of a memory (input of translit_map)."""
    return set(_PIECE.findall(_phrasal((text or "").lower())))


def translit_map(texts=None, words=None) -> dict:
    """skeleton -> {index token: surface} over the words of a corpus (English words
    of >= 4 letters and Hangul words), used by analyze_query(translit=...). Pass
    the distinct `words` (doc_words) to avoid re-scanning texts."""
    if words is None:
        words = set()
        for text in texts or ():
            words |= doc_words(text)
    out = {}
    for tok in sorted(words):
        if _HANGUL.fullmatch(tok):
            stem = strip_josa(tok)
            sk = skeleton_ko(stem)
            if len(sk) >= MIN_SKELETON:
                out.setdefault(sk, {}).setdefault(stem, stem)
        elif tok.isalpha() and len(tok) >= 4:
            st = stem_en(tok)
            for sk in {skeleton_en(tok), skeleton_en(st)}:
                if len(sk) >= MIN_SKELETON:
                    out.setdefault(sk, {}).setdefault(st, tok)
    return out


# ---- glossary index ------------------------------------------------------------------

def _normalize_group(group) -> list:
    out = []
    for g in group:
        g = str(g).strip().lower()
        if not g:
            continue
        out.append(" ".join(norm_word(p, strict=True) for p in g.split()))
    return out


class GlossaryIndex(dict):
    """normalized form -> set of the other normalized forms of its group(s), plus
    `surfaces[form]` = the original (un-normalized) members of those groups in
    glossary order, used to build a readable translated query for embedding."""

    def __init__(self, groups):
        super().__init__()
        self.surfaces = {}
        for group in groups:
            forms = _normalize_group(group)
            originals = [str(g).strip().lower() for g in group if str(g).strip()]
            for f in forms:
                self.setdefault(f, set()).update(x for x in forms if x != f)
                self.surfaces.setdefault(f, [])
                for o in originals:
                    if o not in self.surfaces[f]:
                        self.surfaces[f].append(o)


def build_glossary_index(groups) -> GlossaryIndex:
    return GlossaryIndex(groups)


def load_user_glossary(path: str) -> list:
    """Extra synonym groups from a JSON file: {"groups": [["term", "용어"], ...]}.
    Missing/invalid file -> []. Never raises."""
    if not path:
        return []
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            data = json.load(f)
        groups = data.get("groups") if isinstance(data, dict) else data
        return [list(map(str, g)) for g in (groups or []) if isinstance(g, list) and g]
    except (OSError, ValueError, TypeError):
        return []


_GLOSSARY_INDEX = build_glossary_index(GLOSSARY)


def glossary_index(extra_groups=None) -> GlossaryIndex:
    if not extra_groups:
        return _GLOSSARY_INDEX
    return build_glossary_index(list(GLOSSARY) + list(extra_groups))


# ---- query analysis -------------------------------------------------------------------

class Concept:
    """One content unit of the query with weighted alternative index tokens.
    `cov_weight` is its share in coverage (relevance gating); a project or tag
    name keeps its lexical weight for ranking but does not count as coverage,
    since matching it says "same project", not "answers the question". `whose` (the
    owner of the notes) counts only together with another concept."""
    __slots__ = ("surface", "alts", "weight", "cov_weight", "whose")

    def __init__(self, surface: str, alts: dict, weight: float = 1.0):
        self.surface = surface
        self.alts = alts          # index token -> weight in (0, 1]
        self.weight = weight
        self.cov_weight = weight
        self.whose = False

    def __repr__(self):
        return f"Concept({self.surface!r}, w={self.weight}, alts={sorted(self.alts)})"


W_EXPAND = 0.75    # glossary translation / synonym
W_BIGRAM = 0.45    # Hangul bigram of a longer word
W_PART = 0.5       # one part of a compound identifier
W_SURFACE = 0.9    # un-stripped Hangul run
W_PREDICATE = 0.3  # concept weight of a Korean predicate-looking word


def _expansions(form: str, gidx) -> set:
    # multi-word glossary forms ("file descriptor") only serve the translation
    return {x for x in gidx.get(form, ()) if " " not in x}


def _translation(form: str, gidx) -> str:
    """First glossary member in the OTHER script, as originally written."""
    want_ko = not is_korean(form)
    for o in getattr(gidx, "surfaces", {}).get(form, ()):
        if is_korean(o) == want_ko:
            return o
    return ""


def analyze_query(query: str, scope_terms=(), gidx=None, translit=None) -> dict:
    """Split a query into weighted concepts.

    scope_terms: normalized project/alias keys (norm_key) detected by the caller.
    Tokens matching them are reported in `scope_hits` and are NOT content (a
    project name says where to look, not what to find).

    Returns {concepts, scope_hits, event, content_text, cut, translated}:
    `content_text` is the query without the words that say where or whose (embedding
    variant; `cut` tells whether there were any); `translated` is a short bag of
    glossary translations of the content concepts (cross-lingual embedding variant)
    or "". `translit` (translit_map of the store) links words the glossary does not
    know to same-sounding words of the other script.
    """
    gidx = gidx if gidx is not None else _GLOSSARY_INDEX
    low = _CONTRACTED.sub(" ", _phrasal((query or "").lower()))
    scope_keys = {k for k in scope_terms if k}
    concepts, scope_hits, seen, cut, owner = [], [], set(), [], []     # owner: spans
    translit_surf = {}
    chars = list(low)
    for m in _IDENT.finditer(low):
        ident = m.group(0)
        a, b = m.span()
        for i in range(a, b):
            chars[i] = " "
        if norm_key(ident) in scope_keys:
            scope_hits.append(ident)
            cut.append((a, b))
            continue
        if ident in seen:
            continue
        seen.add(ident)
        concepts.append(Concept(ident, {ident: 1.0}, 1.0))
        for p in _PIECE.findall(ident):
            np_ = norm_word(p)
            if np_ in seen or np_ in STOP_EN or np_ in STOP_KO:
                continue
            seen.add(np_)
            concepts.append(Concept(p, {np_: 1.0}, W_PART))
    rest = "".join(chars)
    for m in _PIECE.finditer(rest):
        tok = m.group(0)
        if norm_key(tok) in scope_keys:
            scope_hits.append(tok)
            cut.append(m.span())
            continue
        if tok in STOP_EN or tok in STOP_KO:
            continue
        if _HANGUL.fullmatch(tok):
            if len(tok) == 1 and tok in _LONE_PARTICLES:
                continue
            stem = strip_josa(tok)
            if stem in OWNER:
                owner.append(m.span())
            if stem in STOP_KO or stem in seen:
                continue
            seen.add(stem)
            alts = {stem: 1.0}
            if stem != tok:
                alts[tok] = W_SURFACE
            strict = strip_josa(tok, strict=True)
            if strict != stem:
                alts.setdefault(strict, W_SURFACE)
            for form in {stem, strict, tok}:
                for e in _expansions(form, gidx):
                    alts.setdefault(e, W_EXPAND)
            for bg in _bigrams(stem):
                alts.setdefault(bg, W_BIGRAM)
            known = any(form in gidx for form in (stem, strict, tok))
            if translit and not known:
                for tk, surf in (translit.get(skeleton_ko(stem)) or {}).items():
                    if not _HANGUL.search(tk):
                        alts.setdefault(tk, W_TRANSLIT)
                        translit_surf.setdefault(stem, surf)
            weight = W_PREDICATE if (looks_predicate(stem) and not known) else 1.0
            if stem in GENERIC or strict in GENERIC:
                weight = W_GENERIC
            concepts.append(Concept(stem, alts, weight))
            continue
        if tok in OWNER:
            owner.append(m.span())
        st = stem_en(tok) if tok.isalpha() else tok
        if st in seen or st in STOP_EN:
            continue
        seen.add(st)
        alts = {st: 1.0}
        for e in _expansions(st, gidx):
            alts.setdefault(e, W_EXPAND)
        if translit and st not in gidx and tok.isalpha():
            for sk in {skeleton_en(tok), skeleton_en(st)}:
                for tk in (translit.get(sk) or {}):
                    if _HANGUL.search(tk):
                        alts.setdefault(tk, W_TRANSLIT)
        concepts.append(Concept(st, alts, W_GENERIC if (st in GENERIC or tok in GENERIC)
                                else 1.0))
    if owner and any(c.weight >= 1.0 and c.surface not in OWNER for c in concepts):
        cut += owner                    # it asks for something OF the user
        for c in concepts:
            c.whose = c.surface in OWNER and c.weight >= 1.0
    content = low
    for a, b in sorted(cut, reverse=True):
        content = content[:a] + " " + content[b:]
    translated = []
    for c in concepts:
        if c.whose:
            continue
        t = _translation(c.surface, gidx) or next(
            (_translation(a, gidx) for a, w in c.alts.items() if w >= W_SURFACE
             and _translation(a, gidx)), "") or translit_surf.get(c.surface, "")
        if t:
            translated.append(t)
    event = bool(_DATE_RE.search(low)) or any(c in low for c in _EVENT_CUES_KO) or any(
        c in f" {low} " for c in _EVENT_CUES_EN)
    return {
        "concepts": concepts,
        "scope_hits": scope_hits,
        "event": event,
        "content_text": re.sub(r"\s+", " ", content).strip(),
        "cut": bool(cut),
        "translated": " ".join(dict.fromkeys(translated)),
    }


def content_terms(query: str, gidx=None) -> set:
    """Flat set of normalized content tokens of a query (no expansions): used to
    compare two queries (feedback scoping) and to pick evidence sentences."""
    return {c.surface if c.surface in c.alts else next(iter(c.alts))
            for c in analyze_query(query, (), gidx)["concepts"]}


def concept_keys(query: str, gidx=None) -> set:
    """Language-independent concept keys of a query: each concept is keyed by the
    smallest member of {surface} U glossary expansions, so '임베딩 비교' and
    'embedding comparison' share keys. Used to decide whether two queries are
    'the same question' (feedback scoping)."""
    gidx = gidx if gidx is not None else _GLOSSARY_INDEX
    keys = set()
    for c in analyze_query(query, (), gidx)["concepts"]:
        group = {a for a, w in c.alts.items() if w >= W_EXPAND} | {c.surface}
        keys.add(min(group))
    return keys
