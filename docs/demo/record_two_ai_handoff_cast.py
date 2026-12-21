#!/usr/bin/env python3
"""Record the live handoff runner in an asciinema cast v2 file.

This uses only the Python standard library. The pseudo-terminal makes the
runner's normal terminal output visible exactly as a terminal receives it,
including ANSI styling, while the parent records timestamped output events.
"""
import argparse
import codecs
import errno
import fcntl
import json
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path


def write_jsonl(f, obj: dict | list) -> None:
    f.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    f.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner", type=Path, default=Path(__file__).resolve().parent / "run_two_ai_handoff.py")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cast", type=Path, required=True)
    parser.add_argument("--server-python", required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--cols", type=int, default=104)
    parser.add_argument("--rows", type=int, default=28)
    parser.add_argument("--codex-model", default="gpt-6.3-astra")
    parser.add_argument("--gemini-model", default="gemini-3-flash-preview")
    args = parser.parse_args()

    args.output_dir = Path(os.path.abspath(args.output_dir))
    args.cast = Path(os.path.abspath(args.cast))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    args.cast.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        str(args.runner),
        "--output-dir",
        str(args.output_dir),
        "--server-python",
        args.server_python,
        "--seed",
        str(args.seed),
        "--codex-model",
        args.codex_model,
        "--gemini-model",
        args.gemini_model,
    ]
    env_keys = (
        "PATH", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "SHELL", "HOME", "USER", "LOGNAME",
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "CODEX_HOME",
    )
    env = {key: os.environ[key] for key in env_keys if os.environ.get(key)}
    env["TERM"] = "xterm-256color"

    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", args.rows, args.cols, 0, 0))
    proc = subprocess.Popen(
        cmd,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        close_fds=True,
        start_new_session=True,
    )
    os.close(slave)

    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    start = time.monotonic()
    exit_status = 1
    try:
        with args.cast.open("w", encoding="utf-8") as cast:
            write_jsonl(cast, {
                "version": 2,
                "width": args.cols,
                "height": args.rows,
                "timestamp": int(time.time()),
                "env": {"TERM": "xterm-256color"},
                "title": "only-my-mem0ry live two-client MCP memory handoff",
            })
            eof = False
            while not eof or proc.poll() is None:
                ready, _, _ = select.select([master], [], [], 0.1)
                if ready:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError as e:
                        if e.errno == errno.EIO:
                            chunk = b""
                        else:
                            raise
                    if chunk:
                        text = decoder.decode(chunk)
                        if text:
                            write_jsonl(cast, [round(time.monotonic() - start, 6), "o", text])
                    else:
                        eof = True
                if proc.poll() is not None and not ready:
                    eof = True
            tail = decoder.decode(b"", final=True)
            if tail:
                write_jsonl(cast, [round(time.monotonic() - start, 6), "o", tail])
        exit_status = proc.wait()
    except KeyboardInterrupt:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        finally:
            exit_status = 130
    finally:
        try:
            os.close(master)
        except OSError:
            pass
    return exit_status


if __name__ == "__main__":
    raise SystemExit(main())
