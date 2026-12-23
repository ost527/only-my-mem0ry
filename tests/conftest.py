"""Shared fixtures. The server module is imported ONCE per test session (it
builds the embedder and opens Chroma at import), so its throwaway store lives
for the whole session and every integration module shares it; tests isolate
themselves by user_id. Every path the server touches -- the Chroma store, the
sidecar, the core file, the aux DB, projects.json, and mem0's own history DB
(MEM0_DIR) -- points into the temp dir, and mem0 telemetry is off, so a test
run never writes into ~/.only-my-mem0ry or ~/.mem0.
"""
import os
import shutil
import tempfile

import pytest

# Read once, when the libraries are imported -- which a test module may do (importorskip)
# before the fixture below runs.
os.environ["MEM0_TELEMETRY"] = "False"
os.environ.setdefault("HF_HUB_OFFLINE", "1")


@pytest.fixture(scope="session")
def srv():
    pytest.importorskip("mem0")
    pytest.importorskip("chromadb")
    pytest.importorskip("sentence_transformers")
    tmp = tempfile.mkdtemp(prefix="mem0-test-")
    os.environ["MEM0_CHROMA_PATH"] = os.path.join(tmp, "chroma")
    os.environ["MEM0_IDLE_TIMEOUT"] = "0"
    os.environ["MEM0_DIR"] = os.path.join(tmp, "mem0home")
    os.makedirs(os.environ["MEM0_DIR"], exist_ok=True)
    import mem0_mcp_server as s
    try:
        yield s
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
