"""Optional local cross-encoder reranker (OFF by default).

Model: BAAI/bge-reranker-v2-m3 (Apache-2.0, XLM-RoBERTa cross-encoder, multilingual
incl. Korean). Chosen over Qwen3-Reranker-0.6B because it is an encoder scorer --
the same class of model as the embedder -- rather than a generative LLM, which
keeps the project's "no second LLM" rule, and because sentence-transformers'
CrossEncoder loads it natively (no custom prompt/logit code, no new dependency).

Safety and fallback:
  - loads with local_files_only=True and a pinned revision: it NEVER downloads at
    runtime; a missing model is a clean fallback with a hint on how to fetch it;
  - any load/inference error, or exceeding MEM0_RERANK_TIMEOUT, returns None and
    the caller keeps the light ranking (reported as reranker.state/fallback);
  - inference runs on one worker thread so the model is never used concurrently;
  - the score is used to RE-ORDER relevant candidates, not to decide relevance:
    measured on the bench, its absolute scores are poorly calibrated for
    Korean->English pairs and long notes, so the light evidence gate stays.

Env:
  MEM0_RERANKER            '' / 'none' (default, off) | 'bge-m3' | a local model id
  MEM0_RERANKER_REVISION   pinned revision (default for bge-m3: the fetched snapshot)
  MEM0_RERANKER_DEVICE     auto (mps if available, else cpu) | cpu | mps | cuda
  MEM0_RERANK_TOPN         candidates re-scored per query (default 16)
  MEM0_RERANK_TIMEOUT      seconds before falling back (default 8)
  MEM0_RERANKER_PRELOAD    1 = load in the background at server start
"""
import os
import math
import time
import logging
import threading
import concurrent.futures

logger = logging.getLogger("mem0-mcp.rerank")

ALIASES = {
    "bge-m3": "BAAI/bge-reranker-v2-m3",
    "bge-reranker-v2-m3": "BAAI/bge-reranker-v2-m3",
}
DEFAULT_REVISIONS = {"BAAI/bge-reranker-v2-m3": "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"}
FETCH_HINT = ("fetch it once (online): .venv/bin/python -c \"from huggingface_hub import "
              "snapshot_download; snapshot_download('BAAI/bge-reranker-v2-m3', revision="
              "'953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e', allow_patterns=['*.json', "
              "'model.safetensors', 'sentencepiece.bpe.model'])\"")


def configured_model() -> str:
    raw = os.environ.get("MEM0_RERANKER", "").strip()
    if raw.lower() in ("", "0", "none", "off", "false"):
        return ""
    return ALIASES.get(raw.lower(), raw)


class Reranker:
    def __init__(self, model: str = "", revision: str = "", device: str = "",
                 timeout: float = 0.0, max_length: int = 512):
        self.model_name = model if model else configured_model()
        self.revision = revision or os.environ.get("MEM0_RERANKER_REVISION", "") or \
            DEFAULT_REVISIONS.get(self.model_name, "")
        self.device_pref = (device or os.environ.get("MEM0_RERANKER_DEVICE", "auto")).lower()
        self.timeout = timeout or float(os.environ.get("MEM0_RERANK_TIMEOUT", "8"))
        self.max_length = max_length
        self.state = "disabled" if not self.model_name else "unloaded"
        self.error = ""
        self.device = ""
        self.load_seconds = None
        self._model = None
        self._lock = threading.Lock()
        self._future_lock = threading.Lock()
        self._load_future = None
        self._score_future = None
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1,
                                                           thread_name_prefix="rerank")

    @property
    def enabled(self) -> bool:
        return bool(self.model_name)

    def status(self) -> dict:
        return {"model": self.model_name or None, "state": self.state, "device": self.device or None,
                "error": self.error or None, "load_seconds": self.load_seconds}

    def _pick_device(self) -> str:
        if self.device_pref not in ("", "auto"):
            return self.device_pref
        try:
            import torch
            if torch.backends.mps.is_available():
                return "mps"
            if torch.cuda.is_available():
                return "cuda"
        except Exception:
            pass
        return "cpu"

    def load(self) -> bool:
        """Load the model once (thread-safe). Returns True when ready."""
        if not self.enabled:
            return False
        with self._lock:
            if self.state == "ready":
                return True
            if self.state == "failed":
                return False
            self.state = "loading"
            t0 = time.perf_counter()
            try:
                from sentence_transformers import CrossEncoder
                self.device = self._pick_device()
                kw = {"device": self.device, "local_files_only": True,
                      "max_length": self.max_length}
                if self.revision:
                    kw["revision"] = self.revision
                self._model = CrossEncoder(self.model_name, **kw)
                self.load_seconds = round(time.perf_counter() - t0, 2)
                self.state, self.error = "ready", ""
                logger.info("reranker %s ready on %s in %.1fs", self.model_name, self.device,
                            self.load_seconds)
                return True
            except ImportError as e:
                self.state, self.error = "failed", f"sentence-transformers unavailable: {e}"
            except OSError as e:
                self.state = "failed"
                self.error = f"model not available offline ({e.__class__.__name__}); {FETCH_HINT}"
            except Exception as e:
                self.state, self.error = "failed", f"load error: {e.__class__.__name__}: {e}"
            logger.warning("reranker disabled: %s", self.error)
            return False

    def _start_load(self):
        with self._future_lock:
            if self._load_future is None:
                future = concurrent.futures.Future()
                self._load_future = future

                def run():
                    try:
                        future.set_result(self.load())
                    except BaseException as e:
                        future.set_exception(e)

                threading.Thread(target=run, name="rerank-load", daemon=True).start()
                return future, True
            return self._load_future, False

    def _ready(self) -> bool:
        if self.state == "ready":
            return True
        if self.state == "failed" or not self.enabled:
            return False
        future, started = self._start_load()
        if not started and not future.done():
            self.error = "model load is still running (kept light ranking)"
            return False
        try:
            return bool(future.result(timeout=self.timeout if started else 0))
        except concurrent.futures.TimeoutError:
            self.error = f"model load timeout after {self.timeout}s (kept light ranking)"
            return False
        except Exception as e:
            self.error = f"load error: {e.__class__.__name__}: {e}"
            return False

    def preload_async(self) -> None:
        if self.enabled:
            self._start_load()

    def score(self, query: str, texts: list) -> "list | None":
        """Finite scalar relevance scores for every (query, text) pair, or None when the
        reranker is off, unavailable, malformed or too slow. A timed-out inference keeps
        running in its one worker thread; calls made meanwhile fall back immediately instead
        of queuing behind it."""
        if not texts or not self._ready():
            return None
        with self._future_lock:
            if self._score_future is not None and not self._score_future.done():
                self.error = "previous inference is still running (kept light ranking)"
                return None
            future = self._pool.submit(
                self._model.predict, [(query, t) for t in texts], batch_size=16,
                show_progress_bar=False)
            self._score_future = future
        try:
            out = future.result(timeout=self.timeout)
        except concurrent.futures.TimeoutError:
            self.error = f"timeout after {self.timeout}s (kept light ranking)"
            return None
        except Exception as e:
            self.error = f"inference error: {e.__class__.__name__}: {e}"
            return None
        try:
            values = [float(x) for x in out]
            if len(values) != len(texts) or not all(math.isfinite(x) for x in values):
                raise ValueError(f"expected {len(texts)} finite scalar scores, got {len(values)}")
        except Exception as e:
            self.error = f"invalid scores: {e.__class__.__name__}: {e}"
            return None
        self.error = ""
        return values
