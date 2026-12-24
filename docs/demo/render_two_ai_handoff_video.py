#!/usr/bin/env python3
"""Render the recorded terminal cast to an MP4, poster and descriptive captions.

The renderer uses pyte for faithful terminal semantics and Pillow for text
rasterization. Long silent model waits are compressed, never reordered; the
video, captions and metadata disclose that timing adjustment.
"""
import argparse
import json
import math
import subprocess
import textwrap
from pathlib import Path

try:
    import pyte
    from PIL import Image, ImageDraw, ImageFont
except ImportError as e:
    raise SystemExit(
        "rendering requires pillow and pyte; create a disposable venv and install them first"
    ) from e

WIDTH = 1920
HEIGHT = 1080
CELL_W = 16
CELL_H = 32
FONT_SIZE = 26
TITLE_H = 48
PAD_X = 28
PAD_TOP = 18
PAD_BOTTOM = 26
FPS = 12

COLORS = {
    "black": (61, 68, 81),
    "red": (255, 107, 112),
    "green": (86, 224, 145),
    "yellow": (255, 213, 106),
    "blue": (105, 174, 255),
    "magenta": (218, 166, 255),
    "cyan": (105, 216, 255),
    "white": (230, 237, 243),
    "default": (210, 218, 228),
}
DIM_COLORS = {
    "black": (40, 45, 54),
    "red": (190, 78, 84),
    "green": (65, 166, 108),
    "yellow": (190, 158, 82),
    "blue": (80, 129, 190),
    "magenta": (160, 124, 190),
    "cyan": (78, 158, 185),
    "white": (170, 178, 188),
}
MENLO_SYMBOLS = set("←→↑↓✓✗…·—–«»×")
EMOJI_CHARS = set("🧠🔍✅")


def load_cast(path: Path) -> tuple[dict, list[tuple[float, str]]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError("empty cast")
    header = json.loads(lines[0])
    if header.get("version") != 2:
        raise ValueError("only asciinema cast v2 is supported")
    events: list[tuple[float, str]] = []
    for line in lines[1:]:
        if not line.strip():
            continue
        item = json.loads(line)
        if isinstance(item, list) and len(item) >= 3 and item[1] == "o":
            events.append((float(item[0]), str(item[2])))
    if not events:
        raise ValueError("cast has no output events")
    return header, events


def compress_events(events: list[tuple[float, str]], max_gap: float) -> list[tuple[float, str]]:
    adjusted: list[tuple[float, str]] = []
    shift = max(0.0, events[0][0] - 0.25)
    previous = events[0][0]
    for t, text in events:
        gap = t - previous
        if adjusted and gap > max_gap:
            shift += gap - max_gap
        adjusted.append((t - shift, text))
        previous = t
    return adjusted


def vtt_time(seconds: float) -> str:
    ms = round(seconds * 1000)
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def write_vtt(path: Path, cues: list[tuple[float, float, str]]) -> None:
    lines = ["WEBVTT", ""]
    for start, end, text in cues:
        wrapped = textwrap.wrap(text, width=54, break_long_words=False, break_on_hyphens=False)
        lines += [f"{vtt_time(start)} --> {vtt_time(end)}", *wrapped, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def heading_markers(events: list[tuple[float, str]], duration: float) -> dict[str, float]:
    needles = {
        "control": "\x1b[1;36m[1/3]",
        "write": "\x1b[1;36m[2/3]",
        "read": "\x1b[1;36m[3/3]",
        "result": "\x1b[1;36mresult",
    }
    found: dict[str, float] = {}
    for t, text in events:
        for key, needle in needles.items():
            if key not in found and needle in text:
                found[key] = t
    if "control" not in found:
        found["control"] = min(2.0, duration * 0.1)
    if "write" not in found:
        found["write"] = duration * 0.35
    if "read" not in found:
        found["read"] = duration * 0.7
    if "result" not in found:
        found["result"] = max(found["read"] + 2.0, duration - 3.0)
    return found


def write_captions(stem: Path, events: list[tuple[float, str]], duration: float) -> None:
    marks = heading_markers(events, duration)
    bounds = [0.0, marks["control"], marks["write"], marks["read"], marks["result"], duration]
    en_text = [
        "Silent terminal capture of the real clients. Long model waits are compressed; event order is unchanged.",
        "Control: a fresh Gemini CLI session queries the empty isolated memory store through MCP and does not guess.",
        "Write: Codex CLI stores the fictional Project Kitebird decision as one memory through the same MCP server.",
        "Recall: a fresh Gemini CLI session independently retrieves the memory and applies it in Korean.",
        "Result: the memory id, rollout token and feature flag match exactly; the raw event streams are hashed as evidence.",
    ]
    ko_text = [
        "무음 터미널 캡처입니다. 모델 대기 시간만 압축했고 사건 순서는 바꾸지 않았습니다.",
        "대조군: 새 Gemini CLI 세션이 비어 있는 격리 메모리 저장소를 MCP로 조회하고 추측하지 않습니다.",
        "쓰기: Codex CLI가 가상의 Project Kitebird 결정을 같은 MCP 서버에 하나의 메모리로 저장합니다.",
        "회상: 새 Gemini CLI 세션이 독립적으로 메모리를 찾아 한국어로 적용합니다.",
        "결과: 메모리 id, rollout token, feature flag가 정확히 일치하며 원본 이벤트 스트림은 해시로 남습니다.",
    ]
    for suffix, texts in (("en", en_text), ("ko", ko_text)):
        cues = []
        for i, text in enumerate(texts):
            start = bounds[i] + (0.15 if i else 0.0)
            end = max(start + 1.0, bounds[i + 1] - 0.05)
            cues.append((start, end, text))
        write_vtt(stem.with_suffix(f".{suffix}.vtt"), cues)


def font_paths() -> tuple[str, str, str]:
    return (
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        "/System/Library/Fonts/Apple Color Emoji.ttc",
    )


def is_cjk(ch: str) -> bool:
    code = ord(ch)
    return (
        0x1100 <= code <= 0x11FF
        or 0x2E80 <= code <= 0x9FFF
        or 0xAC00 <= code <= 0xD7AF
        or 0xF900 <= code <= 0xFAFF
        or 0xFF00 <= code <= 0xFFEF
    )


def is_emoji(ch: str) -> bool:
    code = ord(ch)
    return ch in EMOJI_CHARS or 0x1F000 <= code <= 0x1FAFF


class TerminalRenderer:
    def __init__(self, cols: int, rows: int):
        self.cols = cols
        self.rows = rows
        menlo_path, korean_path, emoji_path = font_paths()
        self.menlo = ImageFont.truetype(menlo_path, FONT_SIZE)
        self.korean = ImageFont.truetype(korean_path, FONT_SIZE - 1)
        self.emoji = ImageFont.truetype(emoji_path, FONT_SIZE)
        self.title_font = ImageFont.truetype(menlo_path, 15)
        self.small_font = ImageFont.truetype(menlo_path, 13)
        self.win_w = cols * CELL_W + PAD_X * 2
        self.win_h = TITLE_H + PAD_TOP + rows * CELL_H + PAD_BOTTOM
        self.win_x = (WIDTH - self.win_w) // 2
        self.win_y = (HEIGHT - self.win_h) // 2
        self.content_x = self.win_x + PAD_X
        self.content_y = self.win_y + TITLE_H + PAD_TOP
        self.base = self.make_base()

    def make_base(self) -> Image.Image:
        img = Image.new("RGB", (WIDTH, HEIGHT), (5, 8, 14))
        px = img.load()
        for y in range(HEIGHT):
            frac = y / max(1, HEIGHT - 1)
            r = round(4 + 7 * frac)
            g = round(7 + 10 * frac)
            b = round(13 + 17 * frac)
            for x in range(WIDTH):
                px[x, y] = (r, g, b)
        overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        x, y, w, h = self.win_x, self.win_y, self.win_w, self.win_h
        od.rounded_rectangle((x + 8, y + 12, x + w + 8, y + h + 12), 18, fill=(0, 0, 0, 100))
        od.rounded_rectangle((x, y, x + w, y + h), 18, fill=(12, 18, 27, 255), outline=(55, 68, 88, 255), width=2)
        od.rectangle((x + 1, y + 28, x + w - 1, y + TITLE_H), fill=(20, 28, 40, 255))
        for i, color in enumerate(((255, 95, 86), (255, 189, 46), (39, 201, 63))):
            cx = x + 25 + i * 22
            cy = y + 16
            od.ellipse((cx - 6, cy - 6, cx + 6, cy + 6), fill=color + (255,))
        img = Image.alpha_composite(img.convert("RGBA"), overlay)
        d = ImageDraw.Draw(img)
        title = "only-my-mem0ry · live two-client MCP memory handoff"
        right = "control → write → independent recall"
        d.text((x + 86, y + 9), title, font=self.title_font, fill=(202, 210, 222))
        rw = d.textlength(right, font=self.small_font)
        d.text((x + w - rw - 22, y + 11), right, font=self.small_font, fill=(116, 132, 152))
        return img.convert("RGB")

    def font_for(self, ch: str) -> ImageFont.FreeTypeFont:
        if is_emoji(ch):
            return self.emoji
        if is_cjk(ch) or (ord(ch) > 127 and ch not in MENLO_SYMBOLS):
            return self.korean
        return self.menlo

    @staticmethod
    def color_for(cell) -> tuple[int, int, int]:
        fg = str(cell.fg or "default")
        table = COLORS if cell.bold else DIM_COLORS
        color = table.get(fg, COLORS["default"] if cell.bold else (210, 218, 228))
        if cell.reverse:
            return (12, 18, 27)
        return color

    def render(self, screen) -> Image.Image:
        img = self.base.copy()
        d = ImageDraw.Draw(img)
        for row in range(self.rows):
            line = screen.buffer.get(row, {})
            y = self.content_y + row * CELL_H
            for col in range(self.cols):
                cell = line.get(col)
                if cell is None or not cell.data or cell.data == " ":
                    continue
                ch = cell.data[0]
                x = self.content_x + col * CELL_W
                font = self.font_for(ch)
                if font is self.emoji:
                    d.text((x + 1, y - 1), ch, font=font, embedded_color=True)
                else:
                    dy = 2 if font is self.menlo else 3
                    d.text((x, y + dy), ch, font=font, fill=self.color_for(cell))
                if cell.underscore:
                    d.line((x, y + CELL_H - 4, x + CELL_W - 1, y + CELL_H - 4), fill=self.color_for(cell))
        return img


def render_video(args: argparse.Namespace) -> None:
    header, original_events = load_cast(args.cast)
    cols = int(header.get("width") or args.cols)
    rows = int(header.get("height") or args.rows)
    if (cols, rows) != (args.cols, args.rows):
        raise ValueError(f"cast geometry {cols}x{rows} does not match requested {args.cols}x{args.rows}")
    events = compress_events(original_events, args.max_gap)
    duration = events[-1][0] + args.end_hold
    frame_count = max(1, math.ceil(duration * FPS))
    duration = frame_count / FPS

    args.mp4.parent.mkdir(parents=True, exist_ok=True)
    args.poster.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_log = args.mp4.with_suffix(".ffmpeg.log")
    cmd = [
        args.ffmpeg,
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{WIDTH}x{HEIGHT}",
        "-framerate",
        str(FPS),
        "-i",
        "-",
        "-an",
        "-c:v",
        args.codec,
        "-preset",
        "veryfast",
        "-crf",
        str(args.crf),
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-metadata",
        "title=only-my-mem0ry live two-client MCP memory handoff",
        "-metadata",
        "comment=Real normalized client events; long model waits compressed, order unchanged.",
        str(args.mp4),
    ]
    if args.codec == "h264_videotoolbox":
        cmd = [part for part in cmd if part not in ("-preset", "veryfast", "-crf", str(args.crf))]
    with ffmpeg_log.open("wb") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=log, stderr=log)
        assert proc.stdin is not None
        screen = pyte.Screen(cols, rows)
        stream = pyte.Stream(screen)
        renderer = TerminalRenderer(cols, rows)
        event_index = 0
        poster_frame = frame_count - max(1, int(FPS * 0.7))
        poster_image = None
        try:
            for frame_index in range(frame_count):
                t = frame_index / FPS
                while event_index < len(events) and events[event_index][0] <= t:
                    stream.feed(events[event_index][1])
                    event_index += 1
                img = renderer.render(screen)
                if frame_index == poster_frame:
                    poster_image = img.copy()
                proc.stdin.write(img.tobytes())
            while event_index < len(events):
                stream.feed(events[event_index][1])
                event_index += 1
            proc.stdin.close()
        except BrokenPipeError as e:
            raise RuntimeError(f"ffmpeg exited while frames were being written; see {ffmpeg_log}") from e
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg exited with {rc}; see {ffmpeg_log}")
    if poster_image is None:
        poster_image = renderer.render(screen)
    poster_image.resize((1280, 720), Image.Resampling.LANCZOS).save(args.poster, optimize=True)
    write_captions(args.caption_stem, events, duration)
    metadata = {
        "duration_seconds": round(duration, 3),
        "fps": FPS,
        "width": WIDTH,
        "height": HEIGHT,
        "max_silent_gap_seconds": args.max_gap,
        "timing_disclosure": "silent gaps longer than max_silent_gap_seconds were compressed; output order and content were not changed",
    }
    args.render_meta.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cast", type=Path, required=True)
    parser.add_argument("--mp4", type=Path, required=True)
    parser.add_argument("--poster", type=Path, required=True)
    parser.add_argument("--caption-stem", type=Path, required=True)
    parser.add_argument("--render-meta", type=Path, required=True)
    parser.add_argument("--cols", type=int, default=104)
    parser.add_argument("--rows", type=int, default=28)
    parser.add_argument("--max-gap", type=float, default=1.4)
    parser.add_argument("--end-hold", type=float, default=2.4)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--codec", default="libx264", choices=["libx264", "h264_videotoolbox"])
    parser.add_argument("--crf", type=int, default=18)
    args = parser.parse_args()
    render_video(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
