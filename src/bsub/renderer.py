"""Renderers for styled ASS and clean bilingual SRT subtitle files."""

from __future__ import annotations

import re
from typing import List

from bsub.models import BilingualCue, StylePreset

_ITALIC_OPEN_RE = re.compile(r"<\s*i\s*>", re.IGNORECASE)
_ITALIC_CLOSE_RE = re.compile(r"<\s*/\s*i\s*>", re.IGNORECASE)
_BOLD_OPEN_RE = re.compile(r"<\s*b\s*>", re.IGNORECASE)
_BOLD_CLOSE_RE = re.compile(r"<\s*/\s*b\s*>", re.IGNORECASE)
_UNDER_OPEN_RE = re.compile(r"<\s*u\s*>", re.IGNORECASE)
_UNDER_CLOSE_RE = re.compile(r"<\s*/\s*u\s*>", re.IGNORECASE)
_ANY_HTML_RE = re.compile(r"<[^>]+>")


def format_ass_time(ms: int) -> str:
    """Format milliseconds as ASS H:MM:SS.cc, rounding centiseconds cleanly."""
    total_cs = max(0, round(ms / 10))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def format_srt_time(ms: int) -> str:
    """Format milliseconds as SRT HH:MM:SS,mmm."""
    clamped = max(0, int(ms))
    rem_ms = clamped % 1000
    total_s = clamped // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{rem_ms:03d}"


def _html_to_ass(text: str) -> str:
    out = _ITALIC_OPEN_RE.sub(r"{\\i1}", text)
    out = _ITALIC_CLOSE_RE.sub(r"{\\i0}", out)
    out = _BOLD_OPEN_RE.sub(r"{\\b1}", out)
    out = _BOLD_CLOSE_RE.sub(r"{\\b0}", out)
    out = _UNDER_OPEN_RE.sub(r"{\\u1}", out)
    out = _UNDER_CLOSE_RE.sub(r"{\\u0}", out)
    out = _ANY_HTML_RE.sub("", out)
    return out.replace("\n", r"\N")


def _strip_all_tags(text: str) -> str:
    return _ANY_HTML_RE.sub("", text)


def render_ass(
    cues: List[BilingualCue],
    preset: StylePreset,
    order: str = "zh-en",
    title: str = "Bilingual Subtitles",
    separate_tracks: bool = False,
    show_zh: bool = True,
    show_en: bool = True,
) -> str:
    """Render bilingual cues to a styled ASS document."""
    if order not in ("zh-en", "en-zh"):
        raise ValueError(f"Invalid order {order!r}. Expected 'zh-en' or 'en-zh'.")

    header = [
        "[Script Info]",
        f"Title: {title}",
        "ScriptType: v4.00+",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        f"PlayResX: {preset.play_res_x}",
        f"PlayResY: {preset.play_res_y}",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
    ]
    for style_key in ("ZH", "EN", "TopZH", "TopEN", "TopSign"):
        spec = preset.styles.get(style_key)
        if spec is not None:
            header.append(spec.to_ass_line())

    header.extend(
        [
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )

    events: List[str] = []
    for cue in cues:
        start = format_ass_time(cue.start_ms)
        end = format_ass_time(cue.end_ms)
        zh_ass = _html_to_ass(cue.zh) if (cue.zh and show_zh) else ""
        en_ass = _html_to_ass(cue.en) if (cue.en and show_en) else ""

        if separate_tracks:
            if cue.layer == "top_sign":
                if zh_ass:
                    events.append(f"Dialogue: 1,{start},{end},TopSign,,0,0,0,,{zh_ass}")
                if en_ass:
                    events.append(f"Dialogue: 1,{start},{end},TopEN,,0,0,0,,{en_ass}")
            else:
                is_top = cue.layer == "top_dialogue"
                zh_style = "TopZH" if is_top else "ZH"
                en_style = "TopEN" if is_top else "EN"
                if en_ass:
                    events.append(f"Dialogue: 0,{start},{end},{en_style},,0,0,0,,{en_ass}")
                if zh_ass:
                    events.append(f"Dialogue: 0,{start},{end},{zh_style},,0,0,0,,{zh_ass}")
            continue

        if cue.layer == "top_sign":
            layer_num = 1
            style = "TopSign"
            if zh_ass and en_ass:
                body = f"{zh_ass}\\N{en_ass}" if order == "zh-en" else f"{en_ass}\\N{zh_ass}"
            else:
                body = zh_ass or en_ass
        else:
            layer_num = 0
            is_top = cue.layer == "top_dialogue"
            zh_style = "TopZH" if is_top else "ZH"
            en_style = "TopEN" if is_top else "EN"

            if zh_ass and en_ass:
                if order == "zh-en":
                    style = zh_style
                    body = f"{zh_ass}\\N{{\\r{en_style}}}{en_ass}"
                else:
                    style = en_style
                    body = f"{en_ass}\\N{{\\r{zh_style}}}{zh_ass}"
            elif zh_ass:
                style = zh_style
                body = zh_ass
            else:
                style = en_style
                body = en_ass

        if not body:
            continue
        events.append(f"Dialogue: {layer_num},{start},{end},{style},,0,0,0,,{body}")

    return "\n".join(header + events) + "\n"


def render_srt(
    cues: List[BilingualCue],
    order: str = "zh-en",
    strip_tags: bool = False,
) -> str:
    """Render bilingual cues to standard SRT format."""
    if order not in ("zh-en", "en-zh"):
        raise ValueError(f"Invalid order {order!r}. Expected 'zh-en' or 'en-zh'.")

    blocks: List[str] = []
    seq = 1
    for cue in cues:
        zh = _strip_all_tags(cue.zh) if strip_tags else cue.zh
        en = _strip_all_tags(cue.en) if strip_tags else cue.en
        if zh and en:
            text = f"{zh}\n{en}" if order == "zh-en" else f"{en}\n{zh}"
        else:
            text = zh or en
        if not text:
            continue
        if cue.layer in ("top_sign", "top_dialogue"):
            text = "{\\an8}" + text
        start = format_srt_time(cue.start_ms)
        end = format_srt_time(cue.end_ms)
        blocks.append(f"{seq}\n{start} --> {end}\n{text}")
        seq += 1
    return "\n\n".join(blocks) + ("\n" if blocks else "")
