"""Replace a source install, restoring its previous runtime on failure."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import service
from plist_settings import Stop, write


def register(plist, label):
    subprocess.run(["launchctl", "bootstrap", service.DOMAIN, str(plist)], check=True, timeout=20)
    if service.owned_status(plist) is None:
        raise Stop(f"Failed to verify registration of {label} from {plist}")


def install(repo, plist, python):
    label = plist.stem
    old = service.owned_status(plist)
    venv = repo / ".venv"
    if venv.is_symlink():
        raise Stop("Refusing to replace a linked environment")
    backup = repo / time.strftime(f".venv.bak.%Y%m%d-%H%M%S-{os.getpid()}")
    if os.path.lexists(backup):
        raise Stop(f"Backup exists: {backup}")
    target = plist.resolve()
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        snapshot = Path(tmp) / "previous"
        if target.exists():
            shutil.copy2(target, snapshot)
        service.stop(label, old)
        moved = created = written = False
        try:
            if venv.exists():
                venv.rename(backup)
                moved = True
                print(f"Previous venv moved to: {backup}")
            created = True
            subprocess.run([python, "-m", "venv", str(venv)], check=True)
            pip = [str(venv / "bin/python3"), "-m", "pip", "install", "-q"]
            subprocess.run(pip + ["-U", "pip"], check=True)
            subprocess.run(pip + ["-r", str(repo / "requirements.txt")], check=True)
            original = write(str(repo), str(plist))
            written = True
            register(plist, label)
        except BaseException:
            if written:
                try:
                    service.stop(label, service.owned_status(plist, attempts=3))
                except (Stop, OSError, subprocess.SubprocessError) as exc:
                    raise Stop(
                        f"Rollback paused: {exc}\n"
                        f"Previous plist: {original or 'none'}\n"
                        f"Previous venv: {backup if moved else 'none'}\n"
                        "Close clients. Verify the service path and program before stopping "
                        "only this agent. Confirm it is unregistered and its PID has exited. "
                        f"Then move the new files aside, restore any backups to {target} "
                        f"and {venv}, and rerun install.sh."
                    ) from exc
                if snapshot.exists():
                    snapshot.replace(target)
                else:
                    target.unlink()
            if created and venv.exists():
                shutil.rmtree(venv)
            if moved:
                backup.rename(venv)
            if old:
                register(plist, label)
                if service.pid(old):
                    subprocess.run(["launchctl", "kickstart", f"{service.DOMAIN}/{label}"],
                                   check=True, timeout=15)
            raise


if __name__ == "__main__":
    try:
        install(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
    except (Stop, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"Installation error: {exc}")
