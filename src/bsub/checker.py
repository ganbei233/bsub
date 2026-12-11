"""Quality verification and diagnostics for generated bilingual subtitles."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List

from bsub.models import BilingualCue
from bsub.parser import _parse_ass_ts, parse_subtitle_file

_ASS_TAG_RE = re.compile(r"\{[^}]*\}")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_tags(text: str) -> str:
    s = _ASS_TAG_RE.sub("", text)
    s = _HTML_TAG_RE.sub("", s)
    return s


def check_cues(cues: List[BilingualCue], min_sliver_ms: int = 150) -> Dict[str, Any]:
    """Run integrity, overlap, sliver, and line-length checks on BilingualCue items."""
    invalid_durations = []
    same_layer_overlaps = []
    micro_slivers = []
    max_zh_line = 0
    max_en_line = 0

    bilingual_count = 0
    zh_only_count = 0
    en_only_count = 0
    top_sign_count = 0
    top_dialogue_count = 0

    by_layer: Dict[str, List[BilingualCue]] = {}
    for c in cues:
        if c.end_ms <= c.start_ms:
            invalid_durations.append((c.start_ms, c.end_ms, c.layer))
        if c.layer != "top_sign" and c.duration_ms < min_sliver_ms:
            micro_slivers.append((c.start_ms, c.end_ms, c.duration_ms, c.zh, c.en))

        if c.layer == "top_sign":
            top_sign_count += 1
        else:
            if c.layer == "top_dialogue":
                top_dialogue_count += 1
            if c.zh and c.en:
                bilingual_count += 1
            elif c.zh:
                zh_only_count += 1
            elif c.en:
                en_only_count += 1

        for ln in _strip_tags(c.zh).splitlines():
            max_zh_line = max(max_zh_line, len(ln.strip()))
        for ln in _strip_tags(c.en).splitlines():
            max_en_line = max(max_en_line, len(ln.strip()))

        by_layer.setdefault(c.layer, []).append(c)

    for layer, layer_cues in by_layer.items():
        if layer == "top_sign":
            # Multiple independent signs can appear simultaneously
            continue
        ordered = sorted(layer_cues, key=lambda x: (x.start_ms, x.end_ms))
        for prev, cur in zip(ordered, ordered[1:]):
            if prev.end_ms > cur.start_ms:
                same_layer_overlaps.append(
                    (layer, prev.start_ms, prev.end_ms, cur.start_ms, cur.end_ms)
                )

    dlg_total = bilingual_count + zh_only_count + en_only_count
    coverage = (bilingual_count / dlg_total * 100.0) if dlg_total else 0.0
    span_end_ms = max((c.end_ms for c in cues), default=0)

    return {
        "total_cues": len(cues),
        "bilingual_cues": bilingual_count,
        "zh_only_cues": zh_only_count,
        "en_only_cues": en_only_count,
        "top_dialogue_cues": top_dialogue_count,
        "top_sign_cues": top_sign_count,
        "bilingual_coverage_pct": round(coverage, 1),
        "span_end_ms": span_end_ms,
        "invalid_durations": invalid_durations,
        "same_layer_overlaps": same_layer_overlaps,
        "micro_slivers": micro_slivers,
        "max_zh_line_len": max_zh_line,
        "max_en_line_len": max_en_line,
        "ok": not invalid_durations and not same_layer_overlaps,
    }


def _cues_from_ass_file(path: Path) -> List[BilingualCue]:
    content = path.read_text(encoding="utf-8-sig", errors="replace")
    in_events = False
    cols: List[str] = []
    cues: List[BilingualCue] = []

    for line in content.splitlines():
        st = line.strip()
        if st.startswith("["):
            in_events = st.lower() == "[events]"
            continue
        if not in_events or not st:
            continue
        if st.lower().startswith("format:"):
            cols = [c.strip().lower() for c in st.split(":", 1)[1].split(",")]
            continue
        if st.lower().startswith("dialogue:"):
            if not cols:
                cols = [
                    "layer", "start", "end", "style", "name",
                    "marginl", "marginr", "marginv", "effect", "text",
                ]
            parts = st.split(":", 1)[1].lstrip().split(",", len(cols) - 1)
            if len(parts) < len(cols):
                continue
            row = dict(zip(cols, parts))
            s_ms = _parse_ass_ts(row.get("start", ""))
            e_ms = _parse_ass_ts(row.get("end", ""))
            if s_ms is None or e_ms is None:
                continue
            style = row.get("style", "")
            raw_text = row.get("text", "")
            if style == "TopSign":
                layer = "top_sign"
            elif style.startswith("Top"):
                layer = "top_dialogue"
            else:
                layer = "dialogue"

            # Split zh/en around {\rEN} or {\rZH} or {\rTopEN} or {\rTopZH}
            m = re.split(r"\\N\{\\r(?:Top)?(?:EN|ZH)\}", raw_text, maxsplit=1)
            if len(m) == 2:
                first, second = m[0].replace("\\N", "\n"), m[1].replace("\\N", "\n")
                if "EN" in style:
                    en, zh = first, second
                else:
                    zh, en = first, second
            else:
                plain = raw_text.replace("\\N", "\n")
                if "EN" in style:
                    zh, en = "", plain
                else:
                    zh, en = plain, ""

            cues.append(BilingualCue(start_ms=s_ms, end_ms=e_ms, zh=zh, en=en, layer=layer))
    return cues


def _cues_from_srt_file(path: Path) -> List[BilingualCue]:
    parsed = parse_subtitle_file(path)
    cues: List[BilingualCue] = []
    for c in parsed:
        lines = [ln for ln in c.text.splitlines() if ln.strip()]
        if c.is_sign:
            cues.append(BilingualCue(start_ms=c.start_ms, end_ms=c.end_ms, zh=c.text, layer="top_sign"))
            continue
        layer = "top_dialogue" if c.alignment in (7, 8, 9) else "dialogue"
        zh_lines = [ln for ln in lines if re.search(r"[\u4e00-\u9fff]", ln)]
        en_lines = [ln for ln in lines if not re.search(r"[\u4e00-\u9fff]", ln)]
        cues.append(
            BilingualCue(
                start_ms=c.start_ms,
                end_ms=c.end_ms,
                zh="\n".join(zh_lines),
                en="\n".join(en_lines),
                layer=layer,
            )
        )
    return cues


def check_file(path: Path, min_sliver_ms: int = 150) -> Dict[str, Any]:
    """Load an .ass or .srt subtitle file and run quality checks."""
    if path.suffix.lower() in (".ass", ".ssa"):
        cues = _cues_from_ass_file(path)
    else:
        cues = _cues_from_srt_file(path)
    report = check_cues(cues, min_sliver_ms=min_sliver_ms)
    report["path"] = str(path)
    return report


def format_check_report(report: Dict[str, Any]) -> str:
    """Format a check_cues/check_file result dict into a concise summary."""
    span_s = report["span_end_ms"] / 1000.0
    mins, secs = divmod(int(span_s), 60)
    hrs, mins = divmod(mins, 60)
    status = "PASS" if report["ok"] else "FAIL"
    lines = [
        f"Status: {status} | Events: {report['total_cues']} | Span: {hrs:02d}:{mins:02d}:{secs:02d}",
        (
            f"Dialogue: {report['bilingual_cues']} bilingual ({report['bilingual_coverage_pct']}%), "
            f"{report['zh_only_cues']} zh-only, {report['en_only_cues']} en-only"
        ),
        f"Top layer: {report['top_dialogue_cues']} top_dialogue, {report['top_sign_cues']} top_sign",
        f"Max line len: ZH={report['max_zh_line_len']} chars, EN={report['max_en_line_len']} chars",
        (
            f"Issues: {len(report['invalid_durations'])} invalid durations, "
            f"{len(report['same_layer_overlaps'])} same-layer overlaps, "
            f"{len(report['micro_slivers'])} micro-slivers (<150ms)"
        ),
    ]
    return "\n".join(lines)
