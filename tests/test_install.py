"""install.sh with fake launchctl, venv and pip in a throwaway HOME (stdlib only): running
it again keeps the settings, and an agent definition it cannot read is never replaced."""
import json
import os
import plistlib
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LABEL = "com.only-my-mem0ry.server.plist"
pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")


class Machine:
    def __init__(self, tmp):
        self.home, self.repo, self.bin = tmp / "home", tmp / "my repo & co", tmp / "bin"
        self.log = tmp / "calls.txt"
        for d in (self.home, self.repo, self.bin):
            d.mkdir()
        for name in ("install.sh", "requirements.txt"):
            shutil.copy(os.path.join(ROOT, name), self.repo / name)
        shutil.copytree(os.path.join(ROOT, "launchd"), self.repo / "launchd")
        self._stub("launchctl", f'echo "launchctl $*" >> "{self.log}"')
        self._stub("python3", f'''if [ "$1 $2" = "-m venv" ]; then
  echo venv >> "{self.log}"; mkdir -p "$3/bin"
  printf '#!/bin/bash\\nexit 0\\n' > "$3/bin/python3"; chmod +x "$3/bin/python3"; exit 0
fi
exec "{sys.executable}" "$@"''')
        self.plist = self.home / "Library/LaunchAgents" / LABEL

    def _stub(self, name, body):
        (self.bin / name).write_text("#!/bin/bash\n" + body + "\n")
        (self.bin / name).chmod(0o755)

    def install(self, **env):
        base = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "LANG": "C.UTF-8"}
        return subprocess.run(["/bin/bash", str(self.repo / "install.sh")], env={**base, **env},
                              capture_output=True, text=True, timeout=60)

    def read(self):
        return plistlib.loads(self.plist.read_bytes())

    def edit(self, change):
        d = self.read()
        change(d)
        self.plist.write_bytes(plistlib.dumps(d))

    def backups(self):
        return sorted(p for p in self.plist.parent.iterdir() if ".bak." in p.name)


@pytest.fixture
def mac(tmp_path):
    return Machine(tmp_path)


def client(out):
    block = out[out.index('  "only-my-mem0ry": {'):out.index("How it runs")]
    return json.loads("{" + block + "}")["only-my-mem0ry"]


def test_first_install_uses_the_defaults(mac):
    r = mac.install()
    assert r.returncode == 0, r.stderr
    d = mac.read()
    env = d["EnvironmentVariables"]
    assert (env["MEM0_MCP_HOST"], env["MEM0_MCP_PORT"], env["MEM0_IDLE_TIMEOUT"],
            env["MEM0_EMBEDDER_DIMS"]) == ("127.0.0.1", "8765", "600", "384")
    assert env["MEM0_MCP_TRANSPORT"] == "http" and "MEM0_MAX_FILES" not in env
    assert d["ProgramArguments"] == [f"{mac.repo}/.venv/bin/python3",
                                     f"{mac.repo}/server/mem0_mcp_server.py"]
    assert d["SoftResourceLimits"] == d["HardResourceLimits"] == {"NumberOfFiles": 8192}
    assert d["ProcessType"] == "Standard" and "__" not in str(d)
    assert client(r.stdout) == {"command": f"{mac.repo}/.venv/bin/python3",
                                "args": [f"{mac.repo}/server/mem0_proxy.py"]}
    assert not mac.backups() and "launchctl load -w" in mac.log.read_text()


def test_an_old_venv_is_moved_before_the_current_python_recreates_it(mac):
    old = mac.repo / ".venv" / "bin"
    old.mkdir(parents=True)
    (old / "python3").write_text("#!/bin/bash\necho 3.9\n")
    (old / "python3").chmod(0o755)
    r = mac.install()
    assert r.returncode == 0, r.stderr
    backups = list(mac.repo.glob(".venv.bak.*"))
    assert len(backups) == 1 and "existing Python 3.9 venv moved" in r.stdout
    assert (mac.repo / ".venv" / "bin/python3").exists()


def test_running_it_again_keeps_every_setting(mac):
    assert mac.install(MEM0_MCP_PORT="8800", MEM0_IDLE_TIMEOUT="900", MEM0_MAX_FILES="4096",
                       MEM0_EMBEDDER_MODEL="a/b&c|d", MEM0_EMBEDDER_DIMS="768").returncode == 0

    def by_hand(d):
        d["EnvironmentVariables"].update(MEM0_CHROMA_PATH="/Volumes/x y/chroma", HF_TOKEN="s3cret")
        d["EnvironmentVariables"]["PATH"] = "/opt/mine/bin:" + d["EnvironmentVariables"]["PATH"]
        d["ProcessType"], d["Nice"] = "Background", 5
    mac.edit(by_hand)
    before = mac.plist.read_bytes()
    r = mac.install()
    assert r.returncode == 0, r.stderr
    d = mac.read()
    env = d["EnvironmentVariables"]
    assert {k: v for k, v in env.items() if k != "PATH"} == {
        "MEM0_MCP_TRANSPORT": "http", "MEM0_MCP_HOST": "127.0.0.1", "MEM0_MCP_PORT": "8800",
        "MEM0_IDLE_TIMEOUT": "900", "MEM0_EMBEDDER_MODEL": "a/b&c|d", "MEM0_EMBEDDER_DIMS": "768",
        "MEM0_CHROMA_PATH": "/Volumes/x y/chroma", "HF_TOKEN": "s3cret"}
    path = env["PATH"].split(":")
    assert path[:2] == [f"{mac.repo}/.venv/bin", "/opt/mine/bin"] and len(path) == len(set(path))
    assert d["SoftResourceLimits"] == {"NumberOfFiles": 4096} and d["ProcessType"] == "Standard"
    # what was kept, what was not, and where the old file went are all on the screen
    (backup,) = mac.backups()
    assert backup.read_bytes() == before and str(backup) in r.stdout
    assert "/Volumes/x y/chroma  [installed plist]" in r.stdout
    assert "not carried over from the installed plist: Nice" in r.stdout
    assert "HF_TOKEN" in r.stdout and "s3cret" not in r.stdout + r.stderr
    assert client(r.stdout)["env"] == {"MEM0_MCP_PORT": "8800", "MEM0_IDLE_TIMEOUT": "900"}


def test_an_environment_variable_given_now_wins(mac):
    mac.install(MEM0_MCP_PORT="8800", MEM0_IDLE_TIMEOUT="900")
    r = mac.install(MEM0_MCP_PORT="8765", MEM0_CHROMA_PATH="/new", MEM0_IDLE_TIMEOUT="",
                    MEM0_MCP_TRANSPORT="stdio", MEM0_PROXY_KEEPALIVE="9")
    env = mac.read()["EnvironmentVariables"]
    assert (env["MEM0_MCP_PORT"], env["MEM0_CHROMA_PATH"], env["MEM0_IDLE_TIMEOUT"]) == (
        "8765", "/new", "900")
    assert env["MEM0_MCP_TRANSPORT"] == "http" and "MEM0_PROXY_KEEPALIVE" not in env
    assert "8765  [environment, was 8800]" in r.stdout
    assert client(r.stdout)["env"] == {"MEM0_IDLE_TIMEOUT": "900"}


@pytest.mark.parametrize("damage", [b"", b"<plist><dict><key>Label", b"[1]", "binary-list",
                                    "env-not-a-dict", "limits", "arguments",
                                    "unreadable", "dangling"])
def test_an_unreadable_agent_definition_stops_the_install(mac, damage):
    assert mac.install(MEM0_MCP_PORT="8800").returncode == 0
    if damage == "binary-list":
        damage = plistlib.dumps([1])
    if damage == "env-not-a-dict":
        damage = plistlib.dumps({"EnvironmentVariables": ["x"]})
    if damage == "limits":
        damage = plistlib.dumps({"SoftResourceLimits": 8192})
    if damage == "arguments":
        damage = plistlib.dumps({"ProgramArguments": 1})
    if damage == "dangling":
        mac.plist.unlink()
        mac.plist.symlink_to(mac.home / "gone")
    elif damage == "unreadable":
        if os.geteuid() == 0:
            pytest.skip("root ignores file modes")
        mac.plist.chmod(0)
    else:
        mac.plist.write_bytes(damage)
    calls = mac.log.read_text()
    r = mac.install()
    assert r.returncode == 1 and "Nothing was changed" in r.stderr and str(mac.plist) in r.stderr
    assert "Traceback" not in r.stderr and mac.log.read_text() == calls and not mac.backups()
    if isinstance(damage, bytes):
        assert mac.plist.read_bytes() == damage


@pytest.mark.parametrize("name,value", [("MEM0_MCP_PORT", "88oo"), ("MEM0_MCP_PORT", "0"),
                                        ("MEM0_IDLE_TIMEOUT", "nan"), ("MEM0_MAX_FILES", "-1")])
def test_a_wrong_number_stops_before_anything_changes(mac, name, value):
    r = mac.install(**{name: value})
    assert r.returncode == 1 and name in r.stderr and not mac.plist.exists() and not mac.log.exists()


@pytest.mark.parametrize("host,told", [("::1", "::1"), ("::", "::1"), ("0.0.0.0", None)])
def test_the_client_is_told_an_address_it_can_reach(mac, host, told):
    r = mac.install(MEM0_MCP_HOST=host)
    assert mac.read()["EnvironmentVariables"]["MEM0_MCP_HOST"] == host
    assert client(r.stdout).get("env", {}).get("MEM0_MCP_HOST") == told


def test_a_linked_definition_stays_a_link(mac, tmp_path):
    mac.install()
    real = tmp_path / "dotfiles.plist"
    mac.plist.rename(real)
    mac.plist.symlink_to(real)
    assert mac.install(MEM0_MCP_PORT="8801").returncode == 0
    assert mac.plist.is_symlink()
    assert plistlib.loads(real.read_bytes())["EnvironmentVariables"]["MEM0_MCP_PORT"] == "8801"


def test_uninstall_does_not_name_kill_unrelated_processes_and_lists_full_state():
    text = open(os.path.join(ROOT, "uninstall.sh"), encoding="utf-8").read()
    assert "pkill -f" not in text and "DATA_DIR=" in text and "(memories, metadata" in text
    assert "plist.bak.*" in text
