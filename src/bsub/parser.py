"""Parsers for SRT, WebVTT, and ASS/SSA subtitle formats."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional

from bsub.models import SubtitleCue

_SRT_TS_RE = re.compile(
    r"(\d{1,3}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,3}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_VTT_TS_RE = re.compile(
    r"(?:(\d{1,3}):)?(\d{2}):(\d{2})\.(\d{1,3})\s*-->\s*(?:(\d{1,3}):)?(\d{2}):(\d{2})\.(\d{1,3})"
)
_ASS_TS_RE = re.compile(r"(\d+):(\d{2}):(\d{2})\.(\d{1,2})")
_AN_RE = re.compile(r"\{\\an([1-9])\}")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_ASS_TAG_RE = re.compile(r"\{[^}]*\}")

_SIGN_PAIRS = (
    ("（", "）"),
    ("(", ")"),
    ("【", "】"),
    ("[", "]"),
)


def _hms_to_ms(h: int, m: int, s: int, ms: int) -> int:
    return ((h * 3600) + (m * 60) + s) * 1000 + ms


def _pad_ms(ms_str: str) -> int:
    if len(ms_str) == 1:
        return int(ms_str) * 100
    if len(ms_str) == 2:
        return int(ms_str) * 10
    return int(ms_str[:3])


def _is_top_sign(text: str, alignment: Optional[int]) -> bool:
    """Detect whether a cue is a top-positioned on-screen sign/caption."""
    if alignment not in (7, 8, 9):
        return False
    plain = _HTML_TAG_RE.sub("", text)
    plain = _ASS_TAG_RE.sub("", plain)
    plain = " ".join(line.strip() for line in plain.splitlines() if line.strip()).strip()
    if not plain:
        return False
    if plain.startswith(("-", "–", "—")):
        return False
    for left, right in _SIGN_PAIRS:
        if plain.startswith(left) and plain.endswith(right):
            # Ensure it's one enclosing caption rather than "(a) ... (b)"
            inner = plain[len(left) : -len(right)]
            if left not in inner and right not in inner:
                return True
            # Still treat as sign if all non-empty lines look bracketed or it ends right
            if plain.count(left) == plain.count(right):
                return True
    return False


def _clean_cue_text(raw_text: str) -> tuple[str, Optional[int]]:
    alignment: Optional[int] = None
    match = _AN_RE.search(raw_text)
    if match:
        alignment = int(match.group(1))
    cleaned = _AN_RE.sub("", raw_text)
    lines = [line.strip() for line in cleaned.splitlines()]
    # Trim leading/trailing blank lines while preserving intentional internal breaks
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines), alignment


def _build_cue(start_ms: int, end_ms: int, raw_text: str, offset_ms: int) -> Optional[SubtitleCue]:
    text, alignment = _clean_cue_text(raw_text)
    if not text:
        return None
    s = max(0, start_ms + offset_ms)
    e = end_ms + offset_ms
    if e <= s:
        return None
    is_sign = _is_top_sign(text, alignment)
    return SubtitleCue(start_ms=s, end_ms=e, text=text, alignment=alignment, is_sign=is_sign)


def _parse_srt(content: str, offset_ms: int) -> List[SubtitleCue]:
    cues: List[SubtitleCue] = []
    blocks = re.split(r"\n{2,}", content.strip())
    for block in blocks:
        lines = block.splitlines()
        if not lines:
            continue
        ts_idx = None
        for idx in range(min(2, len(lines))):
            if "-->" in lines[idx]:
                ts_idx = idx
                break
        if ts_idx is None:
            continue
        m = _SRT_TS_RE.search(lines[ts_idx])
        if not m:
            continue
        sh, sm, ss, sms, eh, em, es, ems = m.groups()
        start_ms = _hms_to_ms(int(sh), int(sm), int(ss), _pad_ms(sms))
        end_ms = _hms_to_ms(int(eh), int(em), int(es), _pad_ms(ems))
        raw_text = "\n".join(lines[ts_idx + 1 :])
        cue = _build_cue(start_ms, end_ms, raw_text, offset_ms)
        if cue is not None:
            cues.append(cue)
    return cues


def _parse_vtt(content: str, offset_ms: int) -> List[SubtitleCue]:
    cues: List[SubtitleCue] = []
    # Strip WEBVTT header and STYLE/NOTE blocks
    blocks = re.split(r"\n{2,}", content.strip())
    for block in blocks:
        lines = block.splitlines()
        if not lines:
            continue
        first = lines[0].strip()
        if first.startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        ts_idx = None
        for idx in range(min(2, len(lines))):
            if "-->" in lines[idx]:
                ts_idx = idx
                break
        if ts_idx is None:
            continue
        m = _VTT_TS_RE.search(lines[ts_idx])
        if not m:
            continue
        sh, sm, ss, sms, eh, em, es, ems = m.groups()
        start_ms = _hms_to_ms(int(sh or 0), int(sm), int(ss), _pad_ms(sms))
        end_ms = _hms_to_ms(int(eh or 0), int(em), int(es), _pad_ms(ems))
        raw_text = "\n".join(lines[ts_idx + 1 :])
        # Remove VTT cue voice/class tags like <v Speaker> or <c.color>
        raw_text = re.sub(r"</?(?:v|c|lang|ruby|rt)(?:\.[^>]*)?(?:\s+[^>]*)?>", "", raw_text)
        cue = _build_cue(start_ms, end_ms, raw_text, offset_ms)
        if cue is not None:
            cues.append(cue)
    return cues


def _parse_ass_ts(ts: str) -> Optional[int]:
    m = _ASS_TS_RE.match(ts.strip())
    if not m:
        return None
    h, mn, s, cs = m.groups()
    ms = int(cs) * 10 if len(cs) == 2 else int(cs) * 100
    return _hms_to_ms(int(h), int(mn), int(s), ms)


def _parse_ass(content: str, offset_ms: int) -> List[SubtitleCue]:
    cues: List[SubtitleCue] = []
    in_events = False
    format_cols: Optional[List[str]] = None

    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_events = stripped.lower() == "[events]"
            continue
        if not in_events or not stripped or stripped.startswith(";"):
            continue
        if stripped.lower().startswith("format:"):
            raw_cols = stripped.split(":", 1)[1]
            format_cols = [c.strip().lower() for c in raw_cols.split(",")]
            continue
        if stripped.lower().startswith("dialogue:"):
            if not format_cols:
                format_cols = [
                    "layer",
                    "start",
                    "end",
                    "style",
                    "name",
                    "marginl",
                    "marginr",
                    "marginv",
                    "effect",
                    "text",
                ]
            payload = stripped.split(":", 1)[1].lstrip()
            parts = payload.split(",", len(format_cols) - 1)
            if len(parts) < len(format_cols):
                continue
            row = dict(zip(format_cols, parts))
            start_ms = _parse_ass_ts(row.get("start", ""))
            end_ms = _parse_ass_ts(row.get("end", ""))
            if start_ms is None or end_ms is None:
                continue
            raw_text = row.get("text", "").replace("\\N", "\n").replace("\\n", "\n")
            style_name = row.get("style", "").lower()
            # Preserve top alignment if style is explicitly Top*
            if not _AN_RE.search(raw_text) and "top" in style_name:
                raw_text = "{\\an8}" + raw_text
            # Convert basic ASS italic/bold back to clean HTML or strip other tags
            raw_text = re.sub(r"\{\\i1\}", "<i>", raw_text)
            raw_text = re.sub(r"\{\\i0\}", "</i>", raw_text)
            raw_text = re.sub(r"\{\\b1\}", "<b>", raw_text)
            raw_text = re.sub(r"\{\\b0\}", "</b>", raw_text)
            # Keep {\anX} for _clean_cue_text, strip other ASS overrides like {\rEN}
            raw_text = re.sub(r"\{\\(?!an[1-9]\})[^}]*\}", "", raw_text)
            cue = _build_cue(start_ms, end_ms, raw_text, offset_ms)
            if cue is not None:
                cues.append(cue)
    return cues


def detect_format(content: str, fmt: Optional[str] = None) -> str:
    if fmt:
        f = fmt.lower().lstrip(".")
        if f in ("ssa", "ass"):
            return "ass"
        if f in ("vtt", "webvtt"):
            return "vtt"
        if f in ("srt", "subrip"):
            return "srt"
    head = content.lstrip("\ufeff").lstrip()[:300]
    if "[Script Info]" in head or "[Events]" in content[:2000]:
        return "ass"
    if head.startswith("WEBVTT"):
        return "vtt"
    return "srt"


def parse_subtitle(content: str, fmt: Optional[str] = None, offset_ms: int = 0) -> List[SubtitleCue]:
    """Parse subtitle text (SRT, VTT, or ASS/SSA) into normalized SubtitleCue items."""
    normalized = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    detected = detect_format(normalized, fmt)
    if detected == "ass":
        cues = _parse_ass(normalized, offset_ms)
    elif detected == "vtt":
        cues = _parse_vtt(normalized, offset_ms)
    else:
        cues = _parse_srt(normalized, offset_ms)
    cues.sort(key=lambda c: (c.start_ms, c.end_ms))
    return cues


def parse_subtitle_file(path: Path, offset_ms: int = 0) -> List[SubtitleCue]:
    """Read and parse a subtitle file from disk."""
    content = path.read_text(encoding="utf-8-sig", errors="replace")
    return parse_subtitle(content, fmt=path.suffix, offset_ms=offset_ms)
