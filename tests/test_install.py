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
        self.controller()
        self._stub("python3", f'''if [[ "$2" == *"_base_executable"* ]]; then echo "$0"; exit; fi
if [ "$1 $2" = "-m venv" ]; then
  echo venv >> "{self.log}"; mkdir -p "$3/bin"
  printf '#!/bin/bash\\nexit 0\\n' > "$3/bin/python3"; chmod +x "$3/bin/python3"; exit 0
fi
exec "{sys._base_executable}" "$@"''')
        self.plist = self.home / "Library/LaunchAgents" / LABEL

    def controller(self):
        self._stub("launchctl", f"""echo "launchctl $*" >> "{self.log}"
case "$1" in
  print)
    if [[ "$2" == */com.only-my-mem0ry.server && -f "$HOME/registered" ]]; then
      echo "state = not running"
      echo "        state = active"
      echo "path = $(cat "$HOME/registered")"
      echo "program = {self.repo}/.venv/bin/python3"
    else
      echo "Could not find service" >&2; exit 113
    fi ;;
  bootout) rm "$HOME/registered" ;;
  bootstrap)
    if [ -f "$HOME/fail-once" ]; then
      rm "$HOME/fail-once"; echo "bootstrap failed" >&2; exit 0
    fi
    echo "$3" > "$HOME/registered" ;;
esac""")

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
    assert not mac.backups() and "launchctl bootstrap" in mac.log.read_text()


def test_an_old_venv_is_moved_before_the_current_python_recreates_it(mac):
    old = mac.repo / ".venv" / "bin"
    old.mkdir(parents=True)
    (old / "python3").write_text("#!/bin/bash\necho 3.9\n")
    (old / "python3").chmod(0o755)
    r = mac.install()
    assert r.returncode == 0, r.stderr
    backups = list(mac.repo.glob(".venv.bak.*"))
    assert len(backups) == 1 and "Previous venv moved" in r.stdout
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


def uninstall(mac, *args, answer=""):
    return subprocess.run(["/bin/bash", os.path.join(ROOT, "uninstall.sh"), *args],
                          env={"HOME": str(mac.home), "PATH": f"{mac.bin}:/usr/bin:/bin",
                               "PYTHON": sys.executable}, input=answer, capture_output=True,
                          text=True, timeout=20)


ABSENT = 'echo "Could not find service" >&2; exit 113'


def test_python_fallback_and_explicit_choice(mac):
    (mac.bin / "python3").rename(mac.bin / "python3.13")
    mac._stub("python3", "echo 3.15")
    assert mac.install().returncode == 0
    before = mac.plist.read_bytes()
    assert mac.install(PYTHON="python3").returncode != 0
    assert mac.plist.read_bytes() == before
    assert mac.install(PYTHON="python3.13").returncode == 0


@pytest.mark.parametrize("script", ["exit 0", "exit 5", 'if [ "$1" = bootout ]; then exit 5; fi'])
def test_uninstall_refuses_unknown_or_active_service(mac, script):
    mac.install()
    mac._stub("launchctl", script)
    r = uninstall(mac)
    assert r.returncode and mac.plist.exists() and "Uninstalled" not in r.stdout


def test_reinstall_after_removal(mac):
    mac.install(MEM0_MCP_PORT="8801", MEM0_CONSOLIDATE_MINUTES="12")
    for _ in range(2):
        assert uninstall(mac).returncode == 0 and not mac.plist.exists()
    mac.controller()
    assert mac.install(MEM0_CONSOLIDATE_MINUTES="15").returncode == 0
    env = mac.read()["EnvironmentVariables"]
    assert (env["MEM0_MCP_PORT"], env["MEM0_CONSOLIDATE_MINUTES"]) == ("8801", "15")


def test_purge_confirmation_unknown_files_links_and_lock(mac):
    import fcntl
    mac.install()
    mac._stub("launchctl", ABSENT)
    data = mac.home / ".only-my-mem0ry"
    chroma = data / "chroma"
    chroma.mkdir(parents=True)
    lock = chroma / ".writer.lock"
    lock.touch()
    personal_db(chroma / "chroma.sqlite3")
    personal = mac.home / "important"
    personal.write_text("keep")
    meta = data / "memory_meta.json"
    meta.symlink_to(personal)
    assert uninstall(mac, "--purge", answer="no").returncode and mac.plist.exists()
    assert uninstall(mac, "--purge", answer="DELETE").returncode and meta.is_symlink()
    meta.unlink()
    meta.write_text("{}")
    unknown = data / "personal"
    unknown.touch()
    assert uninstall(mac, "--purge", answer="DELETE").returncode and meta.exists()
    unknown.unlink()
    with lock.open() as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert uninstall(mac, "--purge", answer="DELETE").returncode and meta.exists()
    r = uninstall(mac, "--purge", answer="DELETE")
    assert r.returncode and data.exists() and meta.exists(), r.stderr
    assert personal.read_text() == "keep"


def test_no_supported_python_leaves_install_intact(mac):
    assert mac.install().returncode == 0
    before = mac.plist.read_bytes(), mac.log.read_bytes()
    for name in ("python3", "python3.13", "python3.12", "python3.11", "python3.10"):
        mac._stub(name, "echo 3.15")
    result = mac.install()
    assert result.returncode == 1 and "PYTHON=" in result.stderr
    assert before == (mac.plist.read_bytes(), mac.log.read_bytes())


def test_bootout_verified_before_removal(mac):
    mac.install()
    assert (mac.home / "registered").exists()
    assert uninstall(mac).returncode == 0
    assert not (mac.home / "registered").exists() and not mac.plist.exists()


def test_purge_never_follows_custom_store_or_link(mac):
    other = mac.home / "other"
    other.mkdir()
    keep = other / "personal"
    keep.write_text("keep")
    mac.install(MEM0_CHROMA_PATH=str(other))
    mac._stub("launchctl", ABSENT)
    assert uninstall(mac, "--purge", answer="DELETE").returncode and mac.plist.exists()
    mac.edit(lambda d: d["EnvironmentVariables"].pop("MEM0_CHROMA_PATH"))
    (mac.home / ".only-my-mem0ry").symlink_to(other)
    assert uninstall(mac, "--purge", answer="DELETE").returncode
    assert keep.read_text() == "keep"


def test_uninstall_never_name_kills_or_discards_backups(mac):
    mac.install()
    mac.install()
    backups = mac.backups()
    mac._stub("launchctl", ABSENT)
    r = uninstall(mac)
    assert r.returncode == 0 and "plist.bak.*" in r.stdout
    assert backups and backups == mac.backups()
    for name in ("uninstall.sh", "launchd/uninstall.py"):
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            assert "pkill" not in f.read()


def personal_db(path):
    import sqlite3
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE personal(x)")
    db.close()


@pytest.mark.parametrize("stage", ["venv", "pip", "bootstrap"])
def test_failed_upgrade_restores_runtime(mac, stage):
    assert mac.install().returncode == 0
    old = mac.plist.read_bytes()
    marker = mac.repo / ".venv" / "original"
    marker.touch()
    if stage == "bootstrap":
        (mac.home / "fail-once").touch()
    else:
        stub = mac.bin / "python3"
        text = stub.read_text()
        if stage == "venv":
            text = text.replace("echo venv", "exit 7; echo venv")
        else:
            text = text.replace("exit 0", "exit 7")
        stub.write_text(text)
    r = mac.install(MEM0_MCP_PORT="9912")
    assert r.returncode and "Done." not in r.stdout
    assert mac.plist.read_bytes() == old and marker.exists()
    assert (mac.home / "registered").exists()


def test_empty_saved_refused(mac):
    mac.plist.parent.mkdir(parents=True)
    mac.plist.with_suffix(".plist.saved").write_bytes(plistlib.dumps({}))
    assert mac.install().returncode and not mac.log.exists()


def test_running_service_without_pid_blocks_removal(mac):
    assert mac.install().returncode == 0
    mac._stub("launchctl", 'echo "state = running"')
    assert uninstall(mac).returncode and mac.plist.exists()


def test_real_chroma_purge_rejects_mixed_store(mac):
    pytest.importorskip("chromadb")
    import sqlite3
    from mem0_aux import AuxStore

    assert mac.install().returncode == 0
    data = mac.home / ".only-my-mem0ry"
    chroma = data / "chroma"
    chroma.mkdir(parents=True)
    (chroma / ".writer.lock").touch()
    AuxStore(str(data / "memory_aux.sqlite3")).close()
    subprocess.run([sys.executable, "-c", """
import chromadb, sys
client = chromadb.PersistentClient(path=sys.argv[1])
client.create_collection('mem0').add(ids=['qa'], embeddings=[[1., 0.]])
client.create_collection('personal')
""", str(chroma)], check=True, env={**os.environ, "HOME": str(mac.home),
                                  "ANONYMIZED_TELEMETRY": "False"})
    db = chroma / "chroma.sqlite3"
    r = uninstall(mac, "--purge", answer="DELETE")
    assert r.returncode and "only the default" in r.stderr and db.exists(), r.stderr
    subprocess.run([sys.executable, "-c", """
import chromadb, sys
chromadb.PersistentClient(path=sys.argv[1]).delete_collection('personal')
""", str(chroma)], check=True, env={**os.environ, "HOME": str(mac.home),
                                  "ANONYMIZED_TELEMETRY": "False"})
    personal_db(db)
    assert uninstall(mac, "--purge", answer="DELETE").returncode and db.exists()
    conn = sqlite3.connect(db)
    conn.execute("DROP TABLE personal")
    conn.close()
    r = uninstall(mac, "--purge", answer="DELETE")
    assert r.returncode == 0 and not data.exists(), r.stderr


def test_bootout_does_not_mean_process_has_exited(mac):
    assert mac.install().returncode == 0
    mac._stub("launchctl", f"""if [ "$1" = bootout ]; then touch "$HOME/stopped"; exit 0; fi
if [[ "$2" == */com.mem0mcp.toggle || -f "$HOME/stopped" ]]; then {ABSENT}; fi
echo "state = running"
echo "path = {mac.plist}"
echo "program = {mac.repo}/.venv/bin/python3"
echo "pid = {os.getpid()}" """)
    r = uninstall(mac)
    assert r.returncode and "has not exited" in r.stderr and mac.plist.exists()


def test_interrupted_purge_quarantines_only_verified_store(mac):
    assert mac.install().returncode == 0
    mac._stub("launchctl", ABSENT)
    data = mac.home / ".only-my-mem0ry"
    chroma = data / "chroma"
    chroma.mkdir(parents=True)
    (chroma / ".writer.lock").touch()
    (chroma / "chroma.sqlite3").write_bytes(b"SQLite format 3\0")
    # Isolate the commit/cleanup phase from schema validation, tested above.
    result = subprocess.run([sys.executable, "-c", """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import uninstall
uninstall.validate_store = lambda *args: None
unlink = Path.unlink
def interrupt(path, *args, **kwargs):
    if path.name == "chroma.sqlite3":
        raise OSError("simulated failure")
    return unlink(path, *args, **kwargs)
Path.unlink = interrupt
uninstall.purge()
""", os.path.join(ROOT, "launchd")], capture_output=True, text=True,
                            env={"HOME": str(mac.home), "PATH": f"{mac.bin}:/usr/bin:/bin"})
    assert result.returncode and "Check remaining files in" in result.stderr
    assert not data.exists()
    (staged,) = mac.home.glob(".only-my-mem0ry-purge-*/store/chroma/chroma.sqlite3")
    assert staged.is_file()


@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("value", [{}, {"Label": "other"}])
def test_invalid_agent_label_is_untouched(mac, saved, value):
    mac.plist.parent.mkdir(parents=True)
    path = mac.plist.with_suffix(".plist.saved") if saved else mac.plist
    before = plistlib.dumps(value)
    path.write_bytes(before)
    assert mac.install().returncode and not mac.log.exists()
    assert path.read_bytes() == before


@pytest.mark.parametrize("args", [(), ("--purge",)])
@pytest.mark.parametrize("field", ["path", "program"])
def test_same_label_other_service_is_untouched(mac, args, field):
    assert mac.install().returncode == 0
    before = mac.plist.read_bytes()
    stub = mac.bin / "launchctl"
    text = stub.read_text()
    stub.write_text(text.replace(f'echo "{field} = ', f'echo "{field} = /other/'))
    result = uninstall(mac, *args, answer="DELETE")
    assert result.returncode and "bootout" not in mac.log.read_text()
    assert mac.plist.read_bytes() == before and (mac.home / "registered").exists()


@pytest.mark.parametrize("persistent", [True, False])
def test_uncertain_bootstrap_preserves_previous_install(mac, persistent):
    assert mac.install(MEM0_MCP_PORT="55001", MEM0_CONSOLIDATE_MINUTES="60").returncode == 0
    before = mac.plist.read_bytes()
    marker = mac.repo / ".venv" / "original"
    marker.touch()
    stub = mac.bin / "launchctl"
    text = stub.read_text().replace("  bootstrap)", """  bootstrap)
    if [ ! -e "$HOME/injected" ]; then
      touch "$HOME/injected" "$HOME/error1" "$HOME/error2"
    fi""")
    text = text.replace("  print)", """  print)
    for f in "$HOME/error1" "$HOME/error2"; do
      if [ -e "$f" ]; then
        %s
        exit 5
      fi
    done""" % (":" if persistent else 'rm "$f"'))
    stub.write_text(text)
    result = mac.install(MEM0_MCP_PORT="55002", MEM0_CONSOLIDATE_MINUTES="90")
    assert result.returncode and "Done." not in result.stdout
    if persistent:
        (backup,) = mac.repo.glob(".venv.bak.*")
        assert (backup / "original").exists() and str(backup) in result.stderr
        assert any(b.read_bytes() == before and str(b) in result.stderr for b in mac.backups())
        assert mac.log.read_text().count("bootout") == 1
        env = mac.read()["EnvironmentVariables"]
        assert (env["MEM0_MCP_PORT"], env["MEM0_CONSOLIDATE_MINUTES"]) == ("55002", "90")
        assert "Rollback paused" in result.stderr and "PID" in result.stderr
        # Once the mock service is confirmed absent, follow the recovery instructions.
        (mac.home / "registered").unlink()
        (mac.repo / ".venv").rename(mac.repo / "failed-env")
        backup.rename(mac.repo / ".venv")
        shutil.copy2(mac.backups()[0], mac.plist)
        assert marker.exists() and mac.plist.read_bytes() == before
        assert (mac.repo / ".venv/bin/python3").is_file()
    else:
        assert marker.exists() and mac.plist.read_bytes() == before
        assert (mac.home / "registered").exists()


@pytest.mark.parametrize("selection", ["explicit", "activated", "unavailable"])
def test_upgrade_pins_external_python_before_moving_venv(mac, selection):
    assert mac.install(MEM0_MCP_PORT="58001", MEM0_CONSOLIDATE_MINUTES="60").returncode == 0
    before = mac.plist.read_bytes(), mac.log.read_bytes()
    current = mac.repo / ".venv/bin/python3"
    base = mac.bin / "base-python"
    (mac.bin / "python3").rename(base)
    mac._stub("python3", "exit 9")  # never fall through PATH after moving the venv
    current.write_text(f"""#!/bin/bash
if [[ "$2" == *"_base_executable"* ]]; then echo "{base}"; exit 0; fi
exec "{sys.executable}" "$@"
""")
    env = {"PYTHON": str(current)}
    if selection == "activated":
        env = {"PATH": f"{current.parent}:{mac.bin}:/usr/bin:/bin"}
    if selection == "unavailable":
        base.unlink()
    result = mac.install(**env)
    if selection == "unavailable":
        assert result.returncode and "base Python" in result.stderr
        assert before == (mac.plist.read_bytes(), mac.log.read_bytes())
        assert current.exists() and not list(mac.repo.glob(".venv.bak.*"))
    else:
        assert result.returncode == 0, result.stderr
        settings = mac.read()["EnvironmentVariables"]
        assert (settings["MEM0_MCP_PORT"], settings["MEM0_CONSOLIDATE_MINUTES"]) == ("58001", "60")
