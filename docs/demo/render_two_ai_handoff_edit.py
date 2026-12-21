#!/usr/bin/env python3
"""Render an enlarged public edit from the validated two-client handoff evidence.

This is deliberately offline editorial tooling: it reads the completed evidence
manifest and never calls an AI client, model API or memory server. Excerpts in
the video come verbatim from that evidence; editing is limited to excerpting,
layout and removal of model waiting time.
"""
import argparse
import hashlib
import json
import math
import subprocess
import textwrap
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError as e:
    raise SystemExit("the editorial renderer requires pillow in a disposable Python environment") from e

WIDTH = 1920
HEIGHT = 1080
FPS = 12
TRANSITION_SECONDS = 0.45
SCENE_DURATIONS = {
    "title": 5.0,
    "control": 8.0,
    "write": 10.0,
    "recall": 9.0,
    "application": 8.0,
    "provenance": 5.0,
}
SCENE_ORDER = ["title", "control", "write", "recall", "application", "provenance"]

BG = (5, 9, 16)
PANEL = (15, 23, 35)
PANEL_2 = (20, 31, 47)
STROKE = (66, 84, 108)
TEXT = (229, 236, 244)
MUTED = (150, 166, 186)
FAINT = (100, 116, 138)
CYAN = (91, 214, 255)
GREEN = (91, 224, 150)
YELLOW = (255, 213, 106)
ORANGE = (255, 169, 105)
MAGENTA = (218, 166, 255)
RED = (255, 107, 112)
MONO_TEXT = (211, 222, 235)

EMOJI_CHARS = set("🧠🔍✅")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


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
    return ch in EMOJI_CHARS or 0x1F000 <= ord(ch) <= 0x1FAFF


class Typewriter:
    def __init__(self) -> None:
        self.cache: dict[tuple[str, int, int], ImageFont.FreeTypeFont] = {}
        self.paths = {
            "body": "/System/Library/Fonts/HelveticaNeue.ttc",
            "mono": "/System/Library/Fonts/Menlo.ttc",
            "korean": "/System/Library/Fonts/AppleSDGothicNeo.ttc",
            "emoji": "/System/Library/Fonts/Apple Color Emoji.ttc",
        }

    @staticmethod
    def emoji_size(size: int) -> int:
        if size <= 20:
            return 20
        if size <= 27:
            return 26
        if size <= 34:
            return 32
        if size <= 42:
            return 40
        if size <= 52:
            return 48
        if size <= 80:
            return 64
        return 160

    def font(self, ch: str, family: str, weight: str, size: int) -> ImageFont.FreeTypeFont:
        if is_emoji(ch):
            strike = self.emoji_size(size)
            key = ("emoji", strike, 0)
            path, index = self.paths["emoji"], 0
            size = strike
        elif is_cjk(ch) or (ord(ch) > 127 and ch not in "←→↑↓✓✗…·—–«»×"):
            key = ("korean", size, 6 if weight == "bold" else 0)
            path, index = self.paths["korean"], key[2]
        elif family == "mono":
            key = ("mono", size, 1 if weight == "bold" else 0)
            path, index = self.paths["mono"], key[2]
        else:
            key = ("body", size, 1 if weight == "bold" else 0)
            path, index = self.paths["body"], key[2]
        if key not in self.cache:
            self.cache[key] = ImageFont.truetype(path, size, index=index)
        return self.cache[key]

    def measure(self, text: str, size: int, family: str = "body", weight: str = "regular") -> float:
        probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        total = 0.0
        for ch in text:
            total += probe.textlength(ch, font=self.font(ch, family, weight, size))
        return total

    def draw(self, d: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, size: int,
             fill=TEXT, family: str = "body", weight: str = "regular") -> float:
        x, y = xy
        start = x
        for ch in text:
            font = self.font(ch, family, weight, size)
            if is_emoji(ch):
                d.text((x, y - 2), ch, font=font, embedded_color=True)
            else:
                d.text((x, y), ch, font=font, fill=fill)
            x += d.textlength(ch, font=font)
        return x - start

    def wrap(self, text: str, size: int, max_width: float, family: str = "body",
             weight: str = "regular") -> list[str]:
        lines: list[str] = []
        for paragraph in text.splitlines() or [""]:
            words = paragraph.split(" ")
            current = ""
            for word in words:
                candidate = word if not current else current + " " + word
                if self.measure(candidate, size, family, weight) <= max_width:
                    current = candidate
                    continue
                if current:
                    lines.append(current)
                    current = ""
                while self.measure(word, size, family, weight) > max_width and len(word) > 1:
                    cut = 1
                    for i in range(1, len(word) + 1):
                        if self.measure(word[:i], size, family, weight) <= max_width:
                            cut = i
                        else:
                            break
                    lines.append(word[:cut])
                    word = word[cut:]
                current = word
            lines.append(current)
        return lines

    def draw_wrapped(self, d: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, size: int,
                     max_width: float, fill=TEXT, family: str = "body", weight: str = "regular",
                     line_height: int | None = None, max_lines: int | None = None) -> int:
        x, y = xy
        line_height = line_height or round(size * 1.38)
        lines = self.wrap(text, size, max_width, family, weight)
        if max_lines is not None and len(lines) > max_lines:
            lines = lines[:max_lines]
            if lines:
                lines[-1] = lines[-1].rstrip(" .") + " …"
        for line in lines:
            self.draw(d, (x, y), line, size, fill, family, weight)
            y += line_height
        return len(lines) * line_height


class Painter:
    def __init__(self) -> None:
        self.tw = Typewriter()

    def base(self) -> Image.Image:
        img = Image.new("RGB", (WIDTH, HEIGHT), BG)
        px = img.load()
        for y in range(HEIGHT):
            frac = y / (HEIGHT - 1)
            for x in range(WIDTH):
                glow = max(0.0, 1.0 - abs(x - WIDTH * 0.72) / WIDTH) * 7
                px[x, y] = (
                    round(5 + 5 * frac + glow * 0.2),
                    round(9 + 9 * frac + glow * 0.6),
                    round(16 + 15 * frac + glow),
                )
        return img

    def panel(self, d: ImageDraw.ImageDraw, box: tuple[int, int, int, int], fill=PANEL,
              outline=STROKE, radius=24, width=2) -> None:
        x1, y1, x2, y2 = box
        d.rounded_rectangle((x1 + 7, y1 + 10, x2 + 7, y2 + 10), radius, fill=(0, 0, 0))
        d.rounded_rectangle(box, radius, fill=fill, outline=outline, width=width)

    def chip(self, d: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, color=CYAN,
             size: int = 25, family: str = "body") -> int:
        x, y = xy
        pad_x, pad_y = 18, 9
        width = round(self.tw.measure(text, size, family, "bold")) + pad_x * 2
        height = size + pad_y * 2
        d.rounded_rectangle((x, y, x + width, y + height), height // 2, fill=(12, 28, 38), outline=color, width=2)
        self.tw.draw(d, (x + pad_x, y + pad_y - 1), text, size, color, family, "bold")
        return width

    def header(self, d: ImageDraw.ImageDraw, scene_label: str) -> None:
        self.tw.draw(d, (70, 32), "ONLY-MY-MEM0RY V2 · PUBLIC EDIT", 21, CYAN, "mono", "bold")
        right = scene_label + "  ·  original run, waits removed"
        w = self.tw.measure(right, 19, "mono")
        self.tw.draw(d, (WIDTH - 70 - w, 34), right, 19, FAINT, "mono")
        d.line((70, 74, WIDTH - 70, 74), fill=(35, 48, 66), width=2)

    def footer(self, d: ImageDraw.ImageDraw) -> None:
        text = "verbatim MCP/client excerpts  ·  no canned answers  ·  full evidence in the bilingual transcript"
        w = self.tw.measure(text, 19, "mono")
        self.tw.draw(d, ((WIDTH - w) / 2, HEIGHT - 39), text, 19, FAINT, "mono")

    def flow(self, d: ImageDraw.ImageDraw, x: int, y: int, scale: float = 1.0) -> None:
        size = round(31 * scale)
        box_h = round(62 * scale)
        gap = round(34 * scale)
        labels = [("Codex CLI", CYAN), ("only-my-mem0ry", MAGENTA), ("Gemini CLI", GREEN)]
        cur = x
        for i, (label, color) in enumerate(labels):
            pad = round(24 * scale)
            w = round(self.tw.measure(label, size, "body", "bold")) + pad * 2
            d.rounded_rectangle((cur, y, cur + w, y + box_h), round(17 * scale), fill=(13, 23, 35), outline=color, width=max(2, round(2 * scale)))
            self.tw.draw(d, (cur + pad, y + round(13 * scale)), label, size, color, "body", "bold")
            cur += w
            if i < len(labels) - 1:
                arrow_y = y + box_h // 2
                ax = cur + round(6 * scale)
                tip = cur + gap - round(7 * scale)
                head_len = round(14 * scale)
                head_half = round(9 * scale)
                d.line((ax, arrow_y, tip - head_len + 3, arrow_y), fill=TEXT, width=max(3, round(4 * scale)))
                d.polygon([(tip - head_len, arrow_y - head_half), (tip - head_len, arrow_y + head_half), (tip, arrow_y)], fill=TEXT)
                cur += gap

    def scene_shell(self, label: str) -> tuple[Image.Image, ImageDraw.ImageDraw]:
        img = self.base()
        d = ImageDraw.Draw(img)
        self.header(d, label)
        self.footer(d)
        return img, d


def get_tool(evidence: dict, phase: str, tool: str) -> dict:
    for ev in evidence["phases"][phase]["mcp_events"]:
        if ev.get("tool") == tool:
            return ev
    raise KeyError((phase, tool))


def decision_with_metadata(evidence: dict) -> str:
    return evidence["decision"]


def title_scene(p: Painter, evidence: dict) -> Image.Image:
    img, d = p.scene_shell("opening")
    p.tw.draw(d, (96, 116), "only-my-mem0ry v2", 34, CYAN, "mono", "bold")
    p.tw.draw(d, (96, 176), "A real cross-client memory handoff", 64, TEXT, "body", "bold")
    p.flow(d, 96, 292, 1.18)
    x = 96
    for text, color in [
        ("empty isolated store", GREEN),
        ("fresh Gemini session", CYAN),
        (evidence["flag"], ORANGE),
    ]:
        x += p.chip(d, (x, 420), text, color, 27) + 18
    p.panel(d, (96, 535, 1824, 795), fill=(13, 21, 33))
    p.tw.draw(d, (136, 574), "What you are seeing", 27, YELLOW, "mono", "bold")
    body = (
        "An edited public highlight cut of the original v2 run. The empty-store control, "
        "Codex memory write and independent Gemini recall are shown one step per screen, "
        "using verbatim excerpts from the hashed MCP and client event streams."
    )
    p.tw.draw_wrapped(d, (136, 624), body, 34, 1610, TEXT, "body", "regular", 47)
    p.tw.draw(d, (136, 764), "model waiting removed · event order unchanged · no new AI/API calls for this edit", 25, MUTED, "mono")
    return img


def control_scene(p: Painter, evidence: dict) -> Image.Image:
    img, d = p.scene_shell("step 1/4 · control")
    p.tw.draw(d, (90, 112), "1 · Empty-store control", 51, TEXT, "body", "bold")
    p.tw.draw(d, (90, 178), "fresh Gemini CLI session  ·  no stored answer to copy", 29, MUTED)
    p.panel(d, (90, 246, 1830, 780), fill=PANEL)
    recall = get_tool(evidence, "control", "recall_context")
    search = get_tool(evidence, "control", "search_memories")
    x, y = 135, 286
    p.tw.draw(d, (x, y), "MCP recall_context", 28, CYAN, "mono", "bold")
    y += 44
    inp = 'query="deployment decisions"  project="Project Kitebird"'
    if recall.get("input"):
        q = recall["input"].get("query", "deployment decisions")
        proj = recall["input"].get("project", "Project Kitebird")
        inp = f'query="{q}"  project="{proj}"'
    p.tw.draw(d, (x + 28, y), inp, 28, MONO_TEXT, "mono")
    y += 48
    y += p.tw.draw_wrapped(d, (x + 28, y), "→ " + recall["output"], 28, 1580, TEXT, "mono", "regular", 39, 3)
    y += 27
    p.tw.draw(d, (x, y), "MCP search_memories", 28, CYAN, "mono", "bold")
    y += 44
    q = search["input"].get("query", "deployment")
    proj = search["input"].get("project", "Project Kitebird")
    p.tw.draw(d, (x + 28, y), f'query="{q}"  project="{proj}"', 28, MONO_TEXT, "mono")
    y += 48
    p.tw.draw_wrapped(d, (x + 28, y), "→ " + search["output"], 28, 1580, TEXT, "mono", "regular", 39, 2)
    p.panel(d, (90, 822, 1830, 980), fill=(13, 30, 28), outline=GREEN)
    p.tw.draw(d, (135, 855), "Gemini final", 24, GREEN, "mono", "bold")
    p.tw.draw(d, (135, 895), evidence["phases"]["control"]["final_text"], 39, TEXT, "body", "bold")
    badge = "EMPTY STORE · NO GUESS"
    bw = p.tw.measure(badge, 27, "mono", "bold") + 40
    d.rounded_rectangle((1830 - bw - 48, 875, 1830 - 48, 932), 28, outline=GREEN, width=3)
    p.tw.draw(d, (1830 - bw - 28, 889), badge, 27, GREEN, "mono", "bold")
    return img


def write_scene(p: Painter, evidence: dict) -> Image.Image:
    img, d = p.scene_shell("step 2/4 · write")
    p.tw.draw(d, (90, 108), "2 · Codex CLI stores the decision", 49, TEXT, "body", "bold")
    p.tw.draw(d, (90, 171), "Client A · gpt-6.3-astra · one explicit decision memory", 28, MUTED)
    p.panel(d, (90, 232, 1830, 586), fill=PANEL)
    p.tw.draw(d, (135, 265), "verbatim decision text passed to add_memory", 24, YELLOW, "mono", "bold")
    decision = decision_with_metadata(evidence)
    p.tw.draw_wrapped(d, (135, 314), decision, 31, 1615, TEXT, "mono", "regular", 43, 5)
    cx = 135
    cy = 510
    cx += p.chip(d, (cx, cy), evidence["token"], ORANGE, 25, "mono") + 16
    cx += p.chip(d, (cx, cy), evidence["flag"], CYAN, 25, "mono") + 16
    p.chip(d, (cx, cy), "mem_type=decision", MAGENTA, 24, "mono")
    add = get_tool(evidence, "write", "add_memory")
    memory_id = evidence["memory_id"]
    p.panel(d, (90, 626, 1830, 817), fill=(17, 30, 27), outline=GREEN)
    p.tw.draw(d, (135, 659), "actual MCP add_memory result · verbatim prefix", 24, GREEN, "mono", "bold")
    output_prefix = str(add.get("output") or "").split(": Project Kitebird", 1)[0]
    p.tw.draw_wrapped(d, (135, 704), output_prefix, 25, 1610, GREEN, "mono", "bold", 34, 2)
    p.tw.draw(d, (135, 774), "memory id  " + memory_id, 25, MONO_TEXT, "mono")
    p.panel(d, (90, 855, 1830, 974), fill=PANEL_2)
    p.tw.draw(d, (135, 881), "Codex final", 23, CYAN, "mono", "bold")
    final = evidence["phases"]["write"]["final_text"].split("\n")[-1]
    p.tw.draw(d, (135, 922), final, 31, TEXT, "body", "bold")
    return img


def recall_scene(p: Painter, evidence: dict) -> Image.Image:
    img, d = p.scene_shell("step 3/4 · recall")
    p.tw.draw(d, (90, 108), "3 · A fresh Gemini CLI session recalls it", 48, TEXT, "body", "bold")
    x = 90
    for text, color in [("new session", CYAN), ("no transcript", MAGENTA), ("no shared prompt", YELLOW)]:
        x += p.chip(d, (x, 174), text, color, 24) + 14
    recall = get_tool(evidence, "read", "recall_context")
    p.panel(d, (90, 250, 1830, 827), fill=PANEL)
    p.tw.draw(d, (135, 283), "MCP recall_context", 27, CYAN, "mono", "bold")
    q = recall["input"].get("query", "deployment decisions")
    proj = recall["input"].get("project", "Project Kitebird")
    p.tw.draw(d, (163, 326), f'query="{q}"  project="{proj}"', 27, MONO_TEXT, "mono")
    p.tw.draw(d, (135, 382), "actual recall output", 24, GREEN, "mono", "bold")
    output = recall["output"]
    p.tw.draw_wrapped(d, (163, 428), output, 27, 1575, TEXT, "mono", "regular", 37, 10)
    labels = [
        ("same memory id", GREEN),
        ("same flag  " + evidence["flag"], CYAN),
        ("same token  " + evidence["token"], ORANGE),
    ]
    x = 90
    for text, color in labels:
        x += p.chip(d, (x, 870), text, color, 25, "mono") + 18
    return img


def application_scene(p: Painter, evidence: dict) -> Image.Image:
    img, d = p.scene_shell("step 4/4 · application")
    p.tw.draw(d, (90, 108), "4 · Gemini applies the memory in Korean", 49, TEXT, "body", "bold")
    p.tw.draw(d, (90, 171), "the exact final answer from the independent reader session", 28, MUTED)
    p.panel(d, (90, 232, 1830, 625), fill=(18, 27, 42), outline=CYAN)
    p.tw.draw(d, (135, 267), "Gemini final · Korean original", 24, CYAN, "mono", "bold")
    final = evidence["phases"]["read"]["final_text"]
    p.tw.draw_wrapped(d, (135, 326), final, 39, 1600, TEXT, "body", "bold", 55, 5)
    y = 682
    card_w = 548
    cards = [
        ("exact feature flag", evidence["flag"], CYAN),
        ("exact rollout token", evidence["token"], ORANGE),
        ("exact memory id", evidence["memory_id"], GREEN),
    ]
    for i, (label, value, color) in enumerate(cards):
        x = 90 + i * (card_w + 48)
        p.panel(d, (x, y, x + card_w, y + 210), fill=PANEL_2, outline=color, radius=22)
        p.tw.draw(d, (x + 28, y + 28), "✓ " + label, 25, color, "mono", "bold")
        size = 25 if len(value) > 30 else 29
        display_value = value
        if label == "exact memory id":
            display_value = value[:20] + "\n" + value[20:]
        p.tw.draw_wrapped(d, (x + 28, y + 83), display_value, size, card_w - 56, TEXT, "mono", "bold", 35, 3)
    p.tw.draw(d, (90, 940), "The answer was not guessed: the empty-store control found nothing before Codex wrote the memory.", 28, MUTED)
    return img


def provenance_scene(p: Painter, evidence: dict) -> Image.Image:
    img, d = p.scene_shell("provenance")
    p.tw.draw(d, (90, 108), "Real events. Edited timing.", 52, TEXT, "body", "bold")
    p.tw.draw(d, (90, 174), "what changed — and what did not", 28, MUTED)
    cards = [
        ("USED VERBATIM", GREEN, ["MCP inputs and outputs", "client final answers", "memory id, token and flag", "empty-store control result"]),
        ("EDITED", CYAN, ["model waiting removed", "excerpts arranged by step", "one step per screen", "no event reordering"]),
        ("NOT USED", RED, ["no canned answers", "no fake app screen", "no new AI/API calls", "no private session ids"]),
    ]
    card_w, card_h = 548, 430
    for i, (title, color, bullets) in enumerate(cards):
        x = 90 + i * (card_w + 48)
        p.panel(d, (x, 245, x + card_w, 245 + card_h), fill=PANEL, outline=color, radius=24)
        p.tw.draw(d, (x + 30, 282), title, 25, color, "mono", "bold")
        yy = 348
        for bullet in bullets:
            p.tw.draw(d, (x + 30, yy), "•", 28, color, "body", "bold")
            yy += p.tw.draw_wrapped(d, (x + 66, yy), bullet, 27, card_w - 100, TEXT, "body", "regular", 38, 2) + 20
    p.panel(d, (90, 724, 1830, 962), fill=PANEL_2)
    p.tw.draw(d, (135, 758), "version distinction", 24, YELLOW, "mono", "bold")
    lines = [
        "original terminal v2 cut:  only-my-mem0ry-v2-two-ai-handoff.mp4  ·  23.25 s",
        f"this public highlight edit:  only-my-mem0ry-v2-two-ai-handoff-edit.mp4  ·  {sum(SCENE_DURATIONS.values()):.2f} s",
        "full MCP inputs, outputs, client answers and SHA-256 evidence: bilingual transcript files",
    ]
    yy = 808
    for line in lines:
        p.tw.draw(d, (135, yy), line, 26, MONO_TEXT, "mono")
        yy += 43
    return img


def render_scenes(evidence: dict) -> dict[str, Image.Image]:
    p = Painter()
    return {
        "title": title_scene(p, evidence),
        "control": control_scene(p, evidence),
        "write": write_scene(p, evidence),
        "recall": recall_scene(p, evidence),
        "application": application_scene(p, evidence),
        "provenance": provenance_scene(p, evidence),
    }


def poster_image(evidence: dict) -> Image.Image:
    p = Painter()
    img = p.base()
    d = ImageDraw.Draw(img)
    p.tw.draw(d, (92, 68), "ONLY-MY-MEM0RY V2 · REAL MCP MEMORY HANDOFF", 28, CYAN, "mono", "bold")
    p.flow(d, 92, 160, 1.42)
    p.tw.draw(d, (92, 360), "same fictional feature flag", 30, MUTED)
    p.tw.draw(d, (92, 416), evidence["flag"], 74, ORANGE, "mono", "bold")
    steps = [("1", "empty store"), ("2", "Codex stores"), ("3", "fresh Gemini recalls")]
    x = 92
    for num, label in steps:
        w = 500
        d.rounded_rectangle((x, 585, x + w, 720), 24, fill=(14, 23, 35), outline=(57, 75, 98), width=2)
        d.ellipse((x + 28, 625, x + 82, 679), fill=(22, 47, 61), outline=CYAN, width=2)
        p.tw.draw(d, (x + 47, 635), num, 28, CYAN, "body", "bold")
        p.tw.draw_wrapped(d, (x + 108, 624), label, 31, w - 136, TEXT, "body", "bold", 40, 2)
        x += w + 46
    p.tw.draw(d, (92, 790), "edited real-event highlight · no new AI calls · full evidence in transcript", 29, MUTED, "mono")
    p.tw.draw(d, (92, 858), "empty-store control  →  write  →  independent Korean application", 34, TEXT, "mono", "bold")
    return img


def vtt_time(seconds: float) -> str:
    ms = round(seconds * 1000)
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def scene_bounds() -> list[tuple[str, float, float]]:
    out = []
    t = 0.0
    for scene in SCENE_ORDER:
        duration = SCENE_DURATIONS[scene]
        out.append((scene, t, t + duration))
        t += duration
    return out


def write_vtt(path: Path, cues: list[tuple[float, float, str]]) -> None:
    lines = ["WEBVTT", ""]
    for start, end, text in cues:
        wrapped = []
        for part in text.splitlines():
            wrapped.extend(textwrap.wrap(part, width=56, break_long_words=False, break_on_hyphens=False) or [""])
        lines += [f"{vtt_time(start)} --> {vtt_time(end)}", *wrapped, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_captions(stem: Path) -> None:
    en = {
        "title": "Edited public highlight cut of the original v2 run. Waiting time is removed; every excerpt comes from real MCP and client events.",
        "control": "Control: a fresh Gemini CLI session queries the empty isolated memory store through MCP and correctly says no Project Kitebird decision is stored.",
        "write": "Write: Codex CLI stores the fictional decision with rollout token heron-harbor-4579 and feature flag KITE-HERON-4579 as one explicit memory.",
        "recall": "Recall: a separate fresh Gemini CLI session retrieves the same memory through MCP, with the same memory id, rollout token and feature flag.",
        "application": "Application: Gemini uses the recalled memory in its exact Korean answer. The memory id, token and feature flag match the write.",
        "provenance": "Provenance: no canned answer, fake app screen or new AI call. Full inputs, outputs, hashes and reproducibility notes are in the transcript.",
    }
    ko = {
        "title": "실제 실행 기록에서 대기 시간을 뺐습니다.",
        "control": "Gemini가 빈 저장소를 확인하고\n저장된 결정이 없다고 답합니다.",
        "write": "Codex가 가상 프로젝트의 배포 조건을\n영어로 저장합니다.",
        "recall": "대화 내역이 없는 새 Gemini 세션이\n같은 결정을 찾아냅니다.",
        "application": "Gemini가 저장된 설정값을 한국어 배포 체크리스트에 쓰고,\n기록 ID도 일치합니다.",
        "provenance": "전체 도구 입력·출력과 재현 방법은\n대화록과 재현 문서에서 확인할 수 있습니다.",
    }
    bounds = scene_bounds()
    for suffix, texts in (("en", en), ("ko", ko)):
        cues = [(start + 0.08, end - 0.08, texts[scene]) for scene, start, end in bounds]
        write_vtt(stem.with_suffix(f".{suffix}.vtt"), cues)


def event_markdown(ev: dict, ko: bool = False) -> list[str]:
    return [
        f"#### MCP `{ev['tool']}`",
        "",
        "입력" if ko else "Input",
        "",
        "```json",
        json.dumps(ev.get("input") or {}, ensure_ascii=False, indent=2),
        "```",
        "",
        "출력" if ko else "Output",
        "",
        "```text",
        str(ev.get("error") or ev.get("output") or "").rstrip(),
        "```",
        "",
    ]


def write_transcripts(evidence: dict, stem: Path, mp4_name: str, mp4_sha: str,
                      duration: float, files_note: str) -> None:
    scenes = scene_bounds()
    for lang in ("en", "ko"):
        ko = lang == "ko"
        lines = []
        if ko:
            lines += [
                "# only-my-mem0ry v2 — 공개용 편집본 대화록",
                "",
                "이 문서는 `only-my-mem0ry-v2-two-ai-handoff-edit.mp4`의 접근성 대화록입니다. 영상은 원래 v2 실행을 공개용으로 편집한 것이며, AI나 외부 API를 다시 호출하지 않고 검증이 끝난 실행 기록만 사용해 만들었습니다. 모델 대기 시간은 제거했고, 실제 기록에서 발췌한 내용만 한 단계씩 크게 배치했습니다.",
                "",
                "## 원본과 편집본 구분",
                "",
                "- 원래 터미널 v2 버전: `only-my-mem0ry-v2-two-ai-handoff.mp4` (23.25초)",
                f"- 이 공개용 편집본: `{mp4_name}` ({duration:.2f}초), SHA-256 `{mp4_sha}`",
                "- 원본 클라이언트 기록에는 일회용 세션과 스레드 식별자가 들어 있을 수 있어 배포하지 않고, 배포용 자료는 식별자를 뺀 사본입니다.",
                "",
            ]
        else:
            lines += [
                "# only-my-mem0ry v2 — public edit transcript",
                "",
                "This is the accessibility transcript for `only-my-mem0ry-v2-two-ai-handoff-edit.mp4`. The video is a public highlight edit of the original v2 run, produced offline from the validated evidence manifest without calling an AI or external API again. Model waiting time is removed; excerpts are only rearranged one step per screen.",
                "",
                "## Original versus edit",
                "",
                "- Original terminal v2 cut: `only-my-mem0ry-v2-two-ai-handoff.mp4` (23.25 seconds)",
                f"- This public edit: `{mp4_name}` ({duration:.2f} seconds), SHA-256 `{mp4_sha}`",
                "- Raw client streams can contain disposable session/thread ids, so they are not distribution assets; the distributable evidence copy is redacted.",
                "",
            ]
        lines += [
            "## Run-specific fictional decision" if not ko else "## 이 실행에서 사용한 가상 결정",
            "",
            "```text",
            evidence["decision"],
            "```",
            "",
            (f"- rollout token: `{evidence['token']}`" if not ko else f"- 롤아웃 토큰: `{evidence['token']}`"),
            (f"- feature flag: `{evidence['flag']}`" if not ko else f"- 피처 플래그: `{evidence['flag']}`"),
            (f"- memory id: `{evidence['memory_id']}`" if not ko else f"- 기록 ID: `{evidence['memory_id']}`"),
            "",
            "## Scene timing" if not ko else "## 장면 타이밍",
            "",
        ]
        scene_names = {
            "title": ("Opening and version disclosure", "시작 화면과 버전 안내"),
            "control": ("Empty-store control", "빈 저장소 확인"),
            "write": ("Codex writes", "Codex가 배포 조건을 저장"),
            "recall": ("Fresh Gemini recalls", "새 Gemini가 결정을 찾아냄"),
            "application": ("Korean application", "한국어 체크리스트에 적용"),
            "provenance": ("Provenance", "근거와 편집 안내"),
        }
        for scene, start, end in scenes:
            lines.append(f"- `{vtt_time(start)}–{vtt_time(end)}` — {scene_names[scene][1 if ko else 0]}")
        lines += ["", "## Exact event excerpts" if not ko else "## 실제 실행 기록 발췌", ""]
        labels = {
            "control": ("1. Empty-store control", "1. 빈 저장소 확인"),
            "write": ("2. Codex writes the decision", "2. Codex가 배포 조건을 저장"),
            "read": ("3. Fresh Gemini recalls and applies it", "3. 새 Gemini 세션의 확인과 적용"),
        }
        for phase in ("control", "write", "read"):
            item = evidence["phases"][phase]
            lines += [f"### {labels[phase][1 if ko else 0]}", ""]
            lines += [
                ("클라이언트" if ko else "Client") + f" `{item['client']}`, " + ("모델" if ko else "model") + f" `{item['model']}`, " + ("종료 코드" if ko else "exit code") + f" `{item['returncode']}`, " + ("소요" if ko else "elapsed") + f" `{item['elapsed_seconds']}`" + ("초" if ko else " seconds"),
                "",
            ]
            for ev in item["mcp_events"]:
                lines += event_markdown(ev, ko=ko)
            lines += ["최종 응답" if ko else "Final response", "", "```text", item["final_text"], "```", ""]
        lines += ["## Raw stream hashes" if not ko else "## 원본 기록 파일 해시", ""]
        for name, meta in sorted(evidence.get("files", {}).items()):
            lines.append(f"- `{name}` — SHA-256 `{meta['sha256']}`, {meta['bytes']} bytes")
        lines += [
            "",
            "These hashes identify the unredacted private review streams. Distribution files use the redacted evidence manifest and omit client session/thread identifiers." if not ko else "이 해시는 비공개 검토용 원본 기록을 식별합니다. 배포 파일에는 식별자를 뺀 검증 자료 사본을 사용했고, 클라이언트 세션과 스레드 식별자는 넣지 않았습니다.",
            "",
            files_note if not ko else "생성 파일의 해시는 편집본 정보 파일과 SHA256SUMS 파일에 함께 기록했습니다.",
            "",
        ]
        Path(str(stem) + f"-transcript.{lang}.md").write_text("\n".join(lines), encoding="utf-8")


def write_video(scenes: dict[str, Image.Image], mp4_path: Path, codec: str, crf: int,
                ffmpeg: str) -> float:
    durations = [SCENE_DURATIONS[s] for s in SCENE_ORDER]
    duration = sum(durations)
    frame_count = math.ceil(duration * FPS)
    starts = []
    t = 0.0
    for d in durations:
        starts.append(t)
        t += d
    cmd = [
        ffmpeg, "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{WIDTH}x{HEIGHT}",
        "-framerate", str(FPS), "-i", "-", "-an", "-c:v", codec,
    ]
    if codec == "libx264":
        cmd += ["-preset", "veryfast", "-crf", str(crf)]
    cmd += [
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-metadata", "title=only-my-mem0ry v2 edited two-client memory handoff",
        "-metadata", "comment=Edited highlight cut of the original v2 run; waits removed; verbatim real MCP/client excerpts.",
        str(mp4_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert proc.stdin is not None
    transition_frames = max(1, round(TRANSITION_SECONDS * FPS))
    try:
        for frame in range(frame_count):
            time_pos = frame / FPS
            scene_index = 0
            for i, start in enumerate(starts):
                if time_pos >= start:
                    scene_index = i
            scene_name = SCENE_ORDER[scene_index]
            current = scenes[scene_name]
            local_frame = round((time_pos - starts[scene_index]) * FPS)
            if scene_index > 0 and local_frame < transition_frames:
                previous = scenes[SCENE_ORDER[scene_index - 1]]
                alpha = min(1.0, max(0.0, local_frame / transition_frames))
                current = Image.blend(previous, current, alpha)
            proc.stdin.write(current.tobytes())
        proc.stdin.close()
    except BrokenPipeError as e:
        raise RuntimeError("ffmpeg exited while frames were being written") from e
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg exited with {rc}")
    return frame_count / FPS


def contact_sheet(scene_files: list[Path], out: Path) -> None:
    images = [Image.open(p).convert("RGB") for p in scene_files]
    thumb_w, thumb_h = 640, 360
    sheet = Image.new("RGB", (thumb_w * 2, thumb_h * 2), (20, 24, 31))
    for i, img in enumerate(images[:4]):
        sheet.paste(img.resize((thumb_w, thumb_h), Image.Resampling.LANCZOS), ((i % 2) * thumb_w, (i // 2) * thumb_h))
    sheet.save(out, optimize=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--basename", default="only-my-mem0ry-v2-two-ai-handoff-edit")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--codec", default="libx264", choices=["libx264", "h264_videotoolbox"])
    parser.add_argument("--crf", type=int, default=18)
    parser.add_argument("--original-mp4", type=Path, default=None)
    args = parser.parse_args()

    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    args.out_dir.mkdir(parents=True, exist_ok=True)
    stem = args.out_dir / args.basename
    mp4_path = stem.with_suffix(".mp4")

    scenes = render_scenes(evidence)
    duration = write_video(scenes, mp4_path, args.codec, args.crf, args.ffmpeg)

    poster = poster_image(evidence)
    poster_path = args.out_dir / f"{args.basename}-poster.png"
    small_poster_path = args.out_dir / f"{args.basename}-poster-small.png"
    poster.resize((1280, 720), Image.Resampling.LANCZOS).save(poster_path, optimize=True)
    poster.resize((640, 360), Image.Resampling.LANCZOS).save(small_poster_path, optimize=True)

    scene_specs = [
        ("control", "scene-1-control"),
        ("write", "scene-2-write"),
        ("recall", "scene-3-recall"),
        ("application", "scene-4-korean-application"),
    ]
    scene_files = []
    for key, suffix in scene_specs:
        path = args.out_dir / f"{args.basename}-{suffix}.png"
        scenes[key].resize((1280, 720), Image.Resampling.LANCZOS).save(path, optimize=True)
        scene_files.append(path)
    contact_path = args.out_dir / f"{args.basename}-scenes-contact.png"
    contact_sheet(scene_files, contact_path)

    write_captions(stem)
    mp4_sha = sha256_file(mp4_path)
    files_note = "Generated file hashes are synchronized in the edit manifest and SHA256SUMS file."
    write_transcripts(evidence, stem, mp4_path.name, mp4_sha, duration, files_note)

    outputs = [
        mp4_path,
        poster_path,
        small_poster_path,
        contact_path,
        *scene_files,
        stem.with_suffix(".en.vtt"),
        stem.with_suffix(".ko.vtt"),
        Path(str(stem) + "-transcript.en.md"),
        Path(str(stem) + "-transcript.ko.md"),
    ]
    files_meta = {}
    for path in outputs:
        files_meta[path.name] = {"sha256": sha256_file(path), "bytes": path.stat().st_size}
    original = {"name": "only-my-mem0ry-v2-two-ai-handoff.mp4"}
    if args.original_mp4 and args.original_mp4.exists():
        original.update({"sha256": sha256_file(args.original_mp4), "bytes": args.original_mp4.stat().st_size})
    meta = {
        "schema": 1,
        "kind": "offline_public_edit",
        "duration_seconds": round(duration, 3),
        "fps": FPS,
        "width": WIDTH,
        "height": HEIGHT,
        "scene_durations": SCENE_DURATIONS,
        "transition_seconds": TRANSITION_SECONDS,
        "timing_disclosure": "edited highlight cut; model waiting time removed; excerpts rearranged one step per screen without changing event meaning or order within each phase",
        "no_new_ai_or_api_calls": True,
        "evidence_source": {"file": args.evidence.name, "sha256": sha256_file(args.evidence)},
        "original_terminal_cut": original,
        "files": files_meta,
    }
    meta_path = args.out_dir / f"{args.basename}.render-meta.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sums = args.out_dir / "SHA256SUMS.txt"
    with sums.open("w", encoding="utf-8") as f:
        for path in outputs + [meta_path]:
            f.write(f"{sha256_file(path)}  {path.name}\n")
    print(json.dumps({"mp4": str(mp4_path), "duration": duration, "sha256": mp4_sha, "files": len(outputs)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
