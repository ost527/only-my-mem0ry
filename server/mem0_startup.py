"""Start-up helpers (stdlib only; imported before any ML library).

A launchd-started backend that finds its embedder already in the local Hugging
Face cache does not need the Hub at all, yet by default huggingface_hub still
asks the network about the model on every start (~4-5 s here, and an outbound
request per start). `offline_default()` turns on HF offline mode for THIS
process only when the model is fully cached and the operator did not choose a
mode; a first install (nothing cached) keeps the normal online download. A
cache that looks complete but does not load is never retried online (models load
from local files only at runtime): the caller stops with `cache_repair_hint()`.
"""
import json
import os
import shlex
import sys

WEIGHTS = ("model.safetensors", "pytorch_model.bin", "onnx/model.onnx")
TOKENIZER = ("tokenizer.json", "sentencepiece.bpe.model", "vocab.txt", "tokenizer.model")


def hf_cache_dir() -> str:
    for var in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        if os.environ.get(var):
            return os.path.expanduser(os.environ[var])
    if os.environ.get("HF_HOME"):
        return os.path.join(os.path.expanduser(os.environ["HF_HOME"]), "hub")
    xdg = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(xdg, "huggingface", "hub")


def model_cached(repo_id: str, cache_dir: str = "") -> bool:
    """True when `repo_id` (a Hub id, or a local directory) can be loaded without
    the network: a ref and its snapshot holding a config, weights and a tokenizer."""
    if not repo_id:
        return False
    if os.path.isdir(os.path.expanduser(repo_id)):
        return True
    base = os.path.join(cache_dir or hf_cache_dir(), "models--" + repo_id.replace("/", "--"))
    try:
        with open(os.path.join(base, "refs", "main"), encoding="utf-8") as f:
            rev = f.read().strip()
    except OSError:
        return False
    snap = os.path.join(base, "snapshots", rev)

    def present(names):
        return any(os.path.exists(os.path.join(snap, n)) for n in names)
    return (bool(rev) and os.path.exists(os.path.join(snap, "config.json"))
            and present(WEIGHTS) and present(TOKENIZER))


def offline_default(repo_id: str) -> str:
    """Set HF offline mode for this process when it is safe. Returns 'explicit'
    (the operator set HF_HUB_OFFLINE / TRANSFORMERS_OFFLINE or opted out with
    MEM0_AUTO_OFFLINE=0), 'auto' (cached -> offline) or 'online' (not cached)."""
    if os.environ.get("MEM0_AUTO_OFFLINE", "1").strip().lower() in ("0", "false", "no", "off"):
        return "explicit"
    if os.environ.get("HF_HUB_OFFLINE") or os.environ.get("TRANSFORMERS_OFFLINE"):
        return "explicit"
    if not model_cached(repo_id):
        return "online"
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    return "auto"


def embedder_failed(error: BaseException) -> bool:
    """True when `error` comes from building the embedding model, the one failure that
    cache_repair_hint() can help with. Memory.from_config() also imports the model
    library and opens the vector store and the history DB; those keep their own error."""
    tb = error.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        if (frame.f_globals.get("__name__") or "").startswith("mem0.embeddings.") and \
                frame.f_code.co_name != "<module>":        # "<module>": still importing it
            return True
        tb = tb.tb_next
    return False


def cache_repair_hint(repo_id: str, error: BaseException) -> str:
    """Why the start stops when a cached model does not load offline, and the
    separate, explicit step that repairs it (the server never downloads at runtime).
    The command names this process's cache: a shell may be set up for another one."""
    if os.path.isdir(os.path.expanduser(repo_id)):
        return (f"the local embedding model directory {repo_id} does not load: {error}\n"
                "Fix or replace that directory, then start the server again.")
    cache = hf_cache_dir()
    code = ("from huggingface_hub import snapshot_download; snapshot_download("
            f"{json.dumps(repo_id)}, cache_dir={json.dumps(cache, ensure_ascii=False)}, "
            "force_download=True)")
    cmd = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"
    return (f"embedding model {repo_id} is in the Hugging Face cache ({cache}) but "
            f"does not load from local files: {error}\nThe server does not download models "
            "while it runs; re-download it once, with network access:\n  "
            f"{cmd}\nthen start the server again.")
