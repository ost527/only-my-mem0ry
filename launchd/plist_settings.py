#!/usr/bin/env python3
"""Settings of the launchd agent, for install.sh (Python 3 standard library only).

    plist_settings.py check   REPO PLIST   show what an install would use; writes nothing
    plist_settings.py write   REPO PLIST   back up PLIST, then replace it
    plist_settings.py client  REPO PLIST   print the MCP client entry for PLIST

Each setting comes from, in this order: an environment variable given to install.sh,
the installed plist, the default. A plist that cannot be read stops the install: going
on with the defaults could move the backend to another store, port or embedder.
"""
import json
import os
import plistlib
import shutil
import sys
import tempfile
import time

DEFAULTS = {
    "MEM0_MCP_HOST": "127.0.0.1",
    "MEM0_MCP_PORT": "8765",
    "MEM0_IDLE_TIMEOUT": "600",
    "MEM0_EMBEDDER_MODEL": "intfloat/multilingual-e5-small",
    "MEM0_EMBEDDER_DIMS": "384",
}
FILES = "MEM0_MAX_FILES"          # not an environment variable of the agent: a launchd limit
LIMITS = ("SoftResourceLimits", "HardResourceLimits")
# read by the proxy, or fixed by the way the agent runs
NOT_FOR_THE_AGENT = ("MEM0_MCP_TRANSPORT", "MEM0_SERVER_LABEL", "MEM0_BACKEND_READY_TIMEOUT")
SYSTEM_PATH = ["/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
NUMBERS = {"MEM0_MCP_PORT": (int, 1, 65535), "MEM0_IDLE_TIMEOUT": (float, 0, 1e9),
           "MEM0_EMBEDDER_DIMS": (int, 1, 1e6), FILES: (int, 1, 1e9)}


class Stop(Exception):
    pass


def read_installed(path: str) -> dict:
    if not os.path.lexists(path):
        return {}
    try:
        with open(path, "rb") as f:
            old = plistlib.load(f)
        if not isinstance(old, dict):
            raise ValueError("it is not a launchd agent definition")
        for key, kind in {"EnvironmentVariables": dict, "ProgramArguments": list,
                          **dict.fromkeys(LIMITS, dict)}.items():
            if not isinstance(old.get(key, kind()), kind):
                raise ValueError(f"{key} is not {'a dictionary' if kind is dict else 'an array'}")
        return old
    except Exception as e:
        raise Stop(f"cannot read the installed agent definition {path}\n"
                   f"  ({type(e).__name__}: {e})\n"
                   "Nothing was changed. It may hold your port, store path or embedder. Repair it "
                   "(plutil -lint shows where)\nor restore a .bak file next to it; to install with "
                   "the defaults instead, move it away. Then run install.sh again.") from e


def settings(old: dict, env) -> "tuple[dict, dict]":
    """({name: value}, {name: where it came from})"""
    limit = (old.get(LIMITS[0]) or old.get(LIMITS[1]) or {}).get("NumberOfFiles")
    had = {k: str(v) for k, v in (old.get("EnvironmentVariables") or {}).items()
           if k != "PATH" and k != "MEM0_MCP_TRANSPORT"}
    if limit is not None:
        had[FILES] = str(limit)
    values = {**DEFAULTS, FILES: "8192"}
    source = dict.fromkeys(values, "default")
    for k, v in had.items():
        if v or k not in values:
            values[k], source[k] = v, "installed plist"
    for k in sorted(env):
        if k.startswith("MEM0_") and not k.startswith("MEM0_PROXY_") \
                and k not in NOT_FOR_THE_AGENT and env[k]:
            if values.get(k) != env[k]:
                source[k] = "environment" + (f", was {had[k]}" if had.get(k) else "")
            values[k] = env[k]
    for k, (kind, low, high) in NUMBERS.items():
        try:
            ok = low <= kind(values[k]) <= high
        except ValueError:
            ok = False
        if not ok:
            raise Stop(f"{k}={values[k]!r} ({source[k]}) is not a usable number. "
                       "Nothing was changed.")
    return values, source


def fill(node, marks: dict):
    if isinstance(node, dict):
        return {k: fill(v, marks) for k, v in node.items()}
    if isinstance(node, list):
        return [fill(v, marks) for v in node]
    if isinstance(node, str):
        for mark, value in marks.items():
            node = node.replace(mark, value)
    return node


def render(repo: str, old: dict, values: dict) -> dict:
    venv = os.path.join(repo, ".venv", "bin")
    label = "com.only-my-mem0ry.server.plist.template"
    with open(os.path.join(repo, "launchd", label), "rb") as f:
        new = fill(plistlib.load(f), {"__REPO__": repo, "__HOME__": os.path.expanduser("~")})
    env = new["EnvironmentVariables"]
    env.update({k: v for k, v in values.items() if k != FILES})
    for k in LIMITS:
        new[k] = {"NumberOfFiles": int(values[FILES])}
    # directories the user added to PATH stay, in their order; the old venv's does not
    args = old.get("ProgramArguments") or [""]
    had = str((old.get("EnvironmentVariables") or {}).get("PATH") or "").split(":")
    path = [venv]
    for d in had + SYSTEM_PATH:
        if d and d not in path and d != os.path.dirname(str(args[0])):
            path.append(d)
    env["PATH"] = ":".join(path)
    return new


def not_kept(old: dict, new: dict) -> list:
    """Top-level keys edited by hand: these are ours to define, so they are only named."""
    ours = ("ProgramArguments", "EnvironmentVariables")
    return sorted(k for k, v in old.items() if k not in ours and new.get(k) != v
                  and not (k == "ProcessType" and v == "Background")       # the old default
                  and not (k in LIMITS and v == old.get(LIMITS[0])))


def previous(path: str) -> dict:
    saved = path + ".saved"
    if os.path.islink(saved):
        raise Stop(f"Refusing linked settings: {saved}")
    current = read_installed(path)
    retained = read_installed(saved)
    for name, settings_file in ((path, current), (saved, retained)):
        if os.path.lexists(name) and settings_file.get("Label") != "com.only-my-mem0ry.server":
            raise Stop(f"Unexpected agent label in {name}. Nothing was changed.")
    return current or retained


def check(repo: str, path: str) -> None:
    old = previous(path)
    values, source = settings(old, os.environ)
    for k, v in values.items():
        # a variable of another program may be a secret (a token): name it, do not show it
        shown = v if k.startswith("MEM0_") else "(value not shown)"
        print(f"    {k:<22} {shown}  [{source[k]}]")
    dropped = not_kept(old, render(repo, old, values))
    if dropped:
        print("    NOTE: not carried over from the installed plist: " + ", ".join(dropped)
              + "\n          (the backup keeps them; add them again by hand if you need them)")


def write(repo: str, path: str) -> str:
    old = previous(path)
    values, _ = settings(old, os.environ)
    new = render(repo, old, values)
    path = os.path.realpath(path)               # a link into a dotfiles folder stays a link
    backup = ""
    mode = 0o600
    if old and os.path.exists(path):
        mode = os.stat(path).st_mode & 0o777
        base = backup = path + time.strftime(".bak.%Y%m%d-%H%M%S")
        n = 1
        while os.path.lexists(backup):
            n += 1
            backup = f"{base}-{n}"
        shutil.copy2(path, backup)
        print(f"    previous agent definition: {backup}")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".only-my-mem0ry-")
    try:
        with os.fdopen(fd, "wb") as f:
            plistlib.dump(new, f, sort_keys=False)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    print(f"    agent definition:          {path}")
    return backup


def client(repo: str, path: str) -> None:
    env = read_installed(path)["EnvironmentVariables"]
    entry = {"command": os.path.join(repo, ".venv", "bin", "python3"),
             "args": [os.path.join(repo, "server", "mem0_proxy.py")]}
    # the proxy connects to this port and sizes its keepalive from the idle timeout
    same = {k: env[k] for k in ("MEM0_MCP_HOST", "MEM0_MCP_PORT", "MEM0_IDLE_TIMEOUT")
            if env[k] != DEFAULTS[k] and env[k] != "0.0.0.0"}
    if same.get("MEM0_MCP_HOST") == "::":       # every address: IPv6 only, so not 127.0.0.1
        same["MEM0_MCP_HOST"] = "::1"
    if same:
        entry["env"] = same
    text = json.dumps({"only-my-mem0ry": entry}, indent=2, ensure_ascii=False)
    print("\n".join(text.splitlines()[1:-1]))


if __name__ == "__main__":
    try:
        {"check": check, "write": write, "client": client}[sys.argv[1]](*sys.argv[2:4])
    except (Stop, OSError) as e:
        sys.exit(f"ERROR: {e}")
