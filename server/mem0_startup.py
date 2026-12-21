"""Start-up helpers (stdlib only; imported before any ML library).

A launchd-started backend that finds its embedder already in the local Hugging
Face cache does not need the Hub at all, yet by default huggingface_hub still
asks the network about the model on every start (~4-5 s here, and an outbound
request per start). `offline_default()` turns on HF offline mode for THIS
process only when the model is fully cached and the operator did not choose a
mode; a first install (nothing cached) keeps the normal online download, and a
damaged cache falls back to online in the caller.
"""
import os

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


def back_online() -> None:
    """Undo an automatic offline mode inside a running process (damaged cache)."""
    os.environ["HF_HUB_OFFLINE"] = "0"
    os.environ["TRANSFORMERS_OFFLINE"] = "0"
    try:
        import huggingface_hub.constants as hfc
        hfc.HF_HUB_OFFLINE = False
    except Exception:
        pass
