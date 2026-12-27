"""Verify launchd transitions independently of launchctl's exit status."""
import os
from pathlib import Path
import re
import subprocess
import time

from plist_settings import Stop, read_installed

DOMAIN = f"gui/{os.getuid()}"


def status(label):
    target = f"{DOMAIN}/{label}"
    result = subprocess.run(["launchctl", "print", target], capture_output=True, text=True,
                            timeout=10)
    if result.returncode == 113 and "Could not find service" in result.stderr:
        return None
    if result.returncode or not result.stdout.strip():
        raise Stop(f"Cannot verify {target}: {result.stderr}")
    # Nested dictionaries (e.g. coalitions) can have their own state.
    fields = {}
    for key, value in re.findall(r"^[ \t]*(path|program|pid|state) = (.+)$", result.stdout, re.M):
        fields.setdefault(key, value)
    if not fields.get("state"):
        raise Stop(f"Missing service state for {target}")
    return fields


def owned_status(plist, attempts=1):
    for attempt in range(attempts):
        try:
            info = status(plist.stem)
            break
        except (Stop, subprocess.TimeoutExpired):
            if attempt + 1 == attempts:
                raise
            time.sleep(0.25)
    if info is None:
        return None
    definition = read_installed(plist)
    args = definition.get("ProgramArguments") or []
    program = definition.get("Program") or (args[0] if args else None)
    if (definition.get("Label") != plist.stem or not program or info.get("program") != program
            or not info.get("path") or Path(info["path"]).resolve() != plist.resolve()):
        raise Stop(f"Service path or program does not match {plist}")
    return info


def pid(info):
    if "pid" not in info and info["state"] in ("not running", "exited", "waiting"):
        return None
    value = info.get("pid", "")
    if not value.isdecimal() or int(value) < 2:
        raise Stop(f"Cannot verify service pid: {info['state']}")
    return int(value)


def stop(label, info):
    if info is None:
        return
    process = pid(info)
    subprocess.run(["launchctl", "bootout", f"{DOMAIN}/{label}"], check=True, timeout=15)
    deadline = time.monotonic() + 10
    while process:
        try:
            os.kill(process, 0)
        except ProcessLookupError:
            break
        if time.monotonic() >= deadline:
            raise Stop(f"Process {process} has not exited")
        time.sleep(0.1)
    if status(label) is not None:
        raise Stop(f"Still registered: {label}")
