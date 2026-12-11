"""Smart bilingual timeline alignment and micro-sliver cleanup."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import List, Optional, Tuple

from bsub.models import AlignConfig, BilingualCue, MergeStats, SubtitleCue

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SPEAKER_DASH_RE = re.compile(r"^\s*[-–—]\s+")


def _plain_len(text: str) -> int:
    return len(_HTML_TAG_RE.sub("", text))


def _reflow_text(text: str, is_zh: bool, max_len: int) -> str:
    """Join multi-line single-speaker text onto one clean line when concise."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) <= 1:
        return lines[0] if lines else ""
    if any(_SPEAKER_DASH_RE.match(ln) for ln in lines):
        return "\n".join(lines)
    if "♪" in text:
        return "\n".join(lines)
    joined = " ".join(lines)
    joined = re.sub(r"\s{2,}", " ", joined).strip()
    # Merge adjacent split HTML italic/bold tags like </i> <i> or </i><i>
    joined = re.sub(r"</([ibu])>\s*<\1>", " ", joined, flags=re.IGNORECASE)
    if _plain_len(joined) <= max_len:
        return joined
    return "\n".join(lines)


def _merge_overlapping_same_track(cues: List[SubtitleCue]) -> List[SubtitleCue]:
    """Ensure same-track dialogue cues are sorted and non-overlapping in order."""
    if not cues:
        return []
    ordered = sorted((replace(c) for c in cues), key=lambda c: (c.start_ms, c.end_ms))
    return ordered


def _build_overlap_graph(
    zh_cues: List[SubtitleCue], en_cues: List[SubtitleCue]
) -> Tuple[List[List[int]], List[List[int]]]:
    zh_to_en: List[List[int]] = [[] for _ in zh_cues]
    en_to_zh: List[List[int]] = [[] for _ in en_cues]
    j_start = 0
    for i, zc in enumerate(zh_cues):
        while j_start < len(en_cues) and en_cues[j_start].end_ms <= zc.start_ms:
            j_start += 1
        j = j_start
        while j < len(en_cues) and en_cues[j].start_ms < zc.end_ms:
            if min(zc.end_ms, en_cues[j].end_ms) > max(zc.start_ms, en_cues[j].start_ms):
                zh_to_en[i].append(j)
                en_to_zh[j].append(i)
            j += 1
    return zh_to_en, en_to_zh


def _harmonize_1to1(
    zh_cues: List[SubtitleCue],
    en_cues: List[SubtitleCue],
    max_snap_ms: int,
) -> int:
    """Snap boundaries of mutually exclusive 1-to-1 cue pairs."""
    if max_snap_ms <= 0 or not zh_cues or not en_cues:
        return 0
    zh_to_en, en_to_zh = _build_overlap_graph(zh_cues, en_cues)
    snapped = 0

    for i, en_matches in enumerate(zh_to_en):
        if len(en_matches) != 1:
            continue
        j = en_matches[0]
        if len(en_to_zh[j]) != 1:
            continue

        zc = zh_cues[i]
        ec = en_cues[j]
        prev_z_end = zh_cues[i - 1].end_ms if i > 0 else 0
        prev_e_end = en_cues[j - 1].end_ms if j > 0 else 0
        next_z_start = zh_cues[i + 1].start_ms if i + 1 < len(zh_cues) else 10**12
        next_e_start = en_cues[j + 1].start_ms if j + 1 < len(en_cues) else 10**12

        if zc.start_ms != ec.start_ms and abs(zc.start_ms - ec.start_ms) <= max_snap_ms:
            new_s = max(min(zc.start_ms, ec.start_ms), prev_z_end, prev_e_end)
            if new_s < min(zc.end_ms, ec.end_ms):
                zc.start_ms = new_s
                ec.start_ms = new_s
                snapped += 1

        if zc.end_ms != ec.end_ms and abs(zc.end_ms - ec.end_ms) <= max_snap_ms:
            new_e = min(max(zc.end_ms, ec.end_ms), next_z_start, next_e_start)
            if new_e > max(zc.start_ms, ec.start_ms):
                zc.end_ms = new_e
                ec.end_ms = new_e
                snapped += 1

    return snapped


def _snap_cross_boundaries(
    zh_cues: List[SubtitleCue],
    en_cues: List[SubtitleCue],
    snap_ms: int,
    min_duration_ms: int,
) -> int:
    """Snap remaining Chinese cue edges to nearby English edges within snap_ms."""
    if snap_ms <= 0 or not zh_cues or not en_cues:
        return 0
    en_bounds = sorted({c.start_ms for c in en_cues} | {c.end_ms for c in en_cues})
    snapped = 0

    for i, zc in enumerate(zh_cues):
        prev_end = zh_cues[i - 1].end_ms if i > 0 else 0
        next_start = zh_cues[i + 1].start_ms if i + 1 < len(zh_cues) else 10**12

        best_s = None
        best_s_dist = snap_ms + 1
        for b in en_bounds:
            dist = abs(zc.start_ms - b)
            if dist == 0:
                best_s = None
                break
            if dist <= snap_ms and dist < best_s_dist:
                if b >= prev_end and zc.end_ms - b >= min_duration_ms:
                    best_s = b
                    best_s_dist = dist
        if best_s is not None:
            zc.start_ms = best_s
            snapped += 1

        best_e = None
        best_e_dist = snap_ms + 1
        for b in en_bounds:
            dist = abs(zc.end_ms - b)
            if dist == 0:
                best_e = None
                break
            if dist <= snap_ms and dist < best_e_dist:
                if b <= next_start and b - zc.start_ms >= min_duration_ms:
                    best_e = b
                    best_e_dist = dist
        if best_e is not None:
            zc.end_ms = best_e
            snapped += 1

    return snapped


def _partition_timeline(
    zh_cues: List[SubtitleCue],
    en_cues: List[SubtitleCue],
    drop_en_only_lyrics: bool,
) -> List[BilingualCue]:
    """Partition dialogue cues onto atomic timeline intervals."""
    bounds = sorted(
        {c.start_ms for c in zh_cues}
        | {c.end_ms for c in zh_cues}
        | {c.start_ms for c in en_cues}
        | {c.end_ms for c in en_cues}
    )
    if len(bounds) < 2:
        return []

    raw_cues: List[BilingualCue] = []
    for t0, t1 in zip(bounds, bounds[1:]):
        if t1 <= t0:
            continue
        mid = (t0 + t1) / 2.0
        active_zh = [c for c in zh_cues if c.start_ms <= mid < c.end_ms]
        active_en = [c for c in en_cues if c.start_ms <= mid < c.end_ms]
        if not active_zh and not active_en:
            continue
        if drop_en_only_lyrics and not active_zh and all("♪" in c.text for c in active_en):
            continue

        zh_text = "\n".join(c.text for c in active_zh)
        en_text = "\n".join(c.text for c in active_en)
        is_top = any(c.alignment in (7, 8, 9) for c in active_zh) or any(
            c.alignment in (7, 8, 9) for c in active_en
        )
        layer = "top_dialogue" if is_top else "dialogue"
        raw_cues.append(
            BilingualCue(start_ms=t0, end_ms=t1, zh=zh_text, en=en_text, layer=layer)
        )
    return raw_cues


def _dedup_adjacent(cues: List[BilingualCue], max_gap_ms: int = 50) -> List[BilingualCue]:
    if not cues:
        return []
    merged: List[BilingualCue] = [replace(cues[0])]
    for cur in cues[1:]:
        prev = merged[-1]
        if (
            cur.zh == prev.zh
            and cur.en == prev.en
            and cur.layer == prev.layer
            and cur.start_ms - prev.end_ms <= max_gap_ms
        ):
            prev.end_ms = max(prev.end_ms, cur.end_ms)
        else:
            merged.append(replace(cur))
    return merged


def _cleanup_slivers(cues: List[BilingualCue], min_sliver_ms: int) -> Tuple[List[BilingualCue], int]:
    """Absorb single-language micro-slivers into adjacent bilingual cues or drop tiny echoes."""
    if min_sliver_ms <= 0 or not cues:
        return cues, 0

    cleaned = 0
    working = _dedup_adjacent(cues)

    changed = True
    while changed:
        changed = False
        i = 0
        while i < len(working):
            cur = working[i]
            if cur.duration_ms >= min_sliver_ms:
                i += 1
                continue

            is_zh_only = bool(cur.zh) and not cur.en
            is_en_only = bool(cur.en) and not cur.zh
            if not (is_zh_only or is_en_only):
                i += 1
                continue

            prev_cue = working[i - 1] if i > 0 else None
            next_cue = working[i + 1] if i + 1 < len(working) else None

            absorbed = False
            # Try absorbing into immediately adjacent bilingual neighbor sharing the same line
            if prev_cue is not None and cur.start_ms - prev_cue.end_ms <= 50 and prev_cue.layer == cur.layer:
                if (is_en_only and prev_cue.en == cur.en and prev_cue.zh) or (
                    is_zh_only and prev_cue.zh == cur.zh and prev_cue.en
                ):
                    prev_cue.end_ms = max(prev_cue.end_ms, cur.end_ms)
                    working.pop(i)
                    cleaned += 1
                    changed = True
                    absorbed = True
            if not absorbed and next_cue is not None and next_cue.start_ms - cur.end_ms <= 50 and next_cue.layer == cur.layer:
                if (is_en_only and next_cue.en == cur.en and next_cue.zh) or (
                    is_zh_only and next_cue.zh == cur.zh and next_cue.en
                ):
                    next_cue.start_ms = min(next_cue.start_ms, cur.start_ms)
                    working.pop(i)
                    cleaned += 1
                    changed = True
                    absorbed = True

            # Tiny (<80ms) overhang matching a neighbor with a slight gap
            if not absorbed and cur.duration_ms < 80:
                matches_prev = prev_cue is not None and (
                    (is_en_only and prev_cue.en == cur.en) or (is_zh_only and prev_cue.zh == cur.zh)
                )
                matches_next = next_cue is not None and (
                    (is_en_only and next_cue.en == cur.en) or (is_zh_only and next_cue.zh == cur.zh)
                )
                if matches_prev or matches_next:
                    working.pop(i)
                    cleaned += 1
                    changed = True
                    absorbed = True

            if not absorbed:
                i += 1

        if changed:
            working = _dedup_adjacent(working)

    return working, cleaned


def align_bilingual(
    zh_cues: List[SubtitleCue],
    en_cues: List[SubtitleCue],
    config: Optional[AlignConfig] = None,
) -> Tuple[List[BilingualCue], MergeStats]:
    """Align Chinese and English subtitle cues into synchronized bilingual events."""
    cfg = config or AlignConfig()
    stats = MergeStats(zh_input_cues=len(zh_cues), en_input_cues=len(en_cues))

    zh_dlg: List[SubtitleCue] = []
    en_dlg: List[SubtitleCue] = []
    top_signs: List[BilingualCue] = []

    for c in zh_cues:
        txt = _reflow_text(c.text, is_zh=True, max_len=cfg.max_zh_line_len) if cfg.reflow else c.text
        if not txt:
            continue
        if c.is_sign:
            top_signs.append(BilingualCue(start_ms=c.start_ms, end_ms=c.end_ms, zh=txt, en="", layer="top_sign"))
        else:
            zh_dlg.append(replace(c, text=txt))

    for c in en_cues:
        txt = _reflow_text(c.text, is_zh=False, max_len=cfg.max_en_line_len) if cfg.reflow else c.text
        if not txt:
            continue
        if c.is_sign:
            top_signs.append(BilingualCue(start_ms=c.start_ms, end_ms=c.end_ms, zh="", en=txt, layer="top_sign"))
        else:
            en_dlg.append(replace(c, text=txt))

    zh_dlg = _merge_overlapping_same_track(zh_dlg)
    en_dlg = _merge_overlapping_same_track(en_dlg)

    stats.snapped_1to1_boundaries = _harmonize_1to1(zh_dlg, en_dlg, cfg.max_1to1_snap_ms)
    stats.snapped_cross_boundaries = _snap_cross_boundaries(
        zh_dlg, en_dlg, cfg.snap_ms, cfg.min_duration_ms
    )

    partitioned = _partition_timeline(zh_dlg, en_dlg, cfg.drop_en_only_lyrics)
    cleaned_dlg, stats.slivers_cleaned = _cleanup_slivers(partitioned, cfg.min_sliver_ms)

    all_cues = cleaned_dlg + top_signs
    layer_order = {"dialogue": 0, "top_dialogue": 1, "top_sign": 2}
    all_cues.sort(key=lambda c: (c.start_ms, c.end_ms, layer_order.get(c.layer, 9)))

    stats.output_cues = len(all_cues)
    for c in all_cues:
        if c.layer == "top_sign":
            stats.top_sign_cues += 1
            continue
        if c.layer == "top_dialogue":
            stats.top_dialogue_cues += 1
        if c.zh and c.en:
            stats.bilingual_cues += 1
        elif c.zh:
            stats.zh_only_cues += 1
        elif c.en:
            stats.en_only_cues += 1

    return all_cues, stats


def _is_pure_music_marker(text: str) -> bool:
    plain = _HTML_TAG_RE.sub("", text).strip()
    if not plain:
        return False
    return all(ch in "♪♫ \t\r\n-–—" for ch in plain) and ("♪" in plain or "♫" in plain)


def pair_exact_1to1(
    zh_cues: List[SubtitleCue],
    en_cues: List[SubtitleCue],
    config: Optional[AlignConfig] = None,
) -> Tuple[List[BilingualCue], MergeStats]:
    """Pair 1:1 translated Chinese cues with source English cues without altering timestamps."""
    if len(zh_cues) != len(en_cues):
        raise ValueError(
            f"1:1 pairing requires equal cue counts, got {len(zh_cues)} ZH vs {len(en_cues)} EN."
        )
    cfg = config or AlignConfig()
    stats = MergeStats(zh_input_cues=len(zh_cues), en_input_cues=len(en_cues))
    paired: List[BilingualCue] = []

    for zc, ec in zip(zh_cues, en_cues):
        en_txt = _reflow_text(ec.text, is_zh=False, max_len=cfg.max_en_line_len) if cfg.reflow else ec.text
        zh_txt = _reflow_text(zc.text, is_zh=True, max_len=cfg.max_zh_line_len) if cfg.reflow else zc.text

        if _is_pure_music_marker(en_txt) and (_is_pure_music_marker(zh_txt) or zh_txt == en_txt):
            zh_txt = ""

        if ec.is_sign:
            layer = "top_sign"
        elif ec.alignment in (7, 8, 9) or zc.alignment in (7, 8, 9):
            layer = "top_dialogue"
        else:
            layer = "dialogue"

        cue = BilingualCue(
            start_ms=ec.start_ms,
            end_ms=ec.end_ms,
            zh=zh_txt,
            en=en_txt,
            layer=layer,
        )
        paired.append(cue)

        if layer == "top_sign":
            stats.top_sign_cues += 1
            continue
        if layer == "top_dialogue":
            stats.top_dialogue_cues += 1
        if zh_txt and en_txt:
            stats.bilingual_cues += 1
        elif zh_txt:
            stats.zh_only_cues += 1
        elif en_txt:
            stats.en_only_cues += 1

    stats.output_cues = len(paired)
    return paired, stats
