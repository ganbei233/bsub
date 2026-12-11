"""Progressive (streaming) subtitle translation and instant style re-rendering for mpv."""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from bsub.aligner import pair_exact_1to1
from bsub.models import AlignConfig, BilingualCue, StylePreset, SubtitleCue, get_preset
from bsub.parser import parse_subtitle, parse_subtitle_file
from bsub.pipeline import VIDEO_EXTENSIONS
from bsub.probe import extract_tracks, probe_subtitles, select_tracks
from bsub.renderer import render_ass
from bsub.translator import (
    DeepSeekTranslator,
    GeminiTranslator,
    OpenAICompatibleTranslator,
    SubtitleTranslator,
    _build_chunks,
    _filter_glossary,
    _load_cache,
    _sample_script_lines,
    _translate_slice_with_retry,
    _write_cache_atomic,
)

_RELEASE_TAG_RE = re.compile(
    r"\b(?:2160p|1080p|720p|480p|4k|uhd|web[- ]?dl|webrip|bluray|bdrip|remux|hdr10?|dv|dovi|"
    r"h\.?26[45]|x26[45]|hevc|av1|aac|ac3|eac3|ddp\d[\d.]*|atmos|dts|truehd|10bit|bsub)\b.*",
    re.IGNORECASE,
)


def _infer_title_context(path: Path) -> str:
    stem = re.sub(r"\.bsub$", "", path.stem, flags=re.IGNORECASE)
    cleaned = re.sub(r"[._]+", " ", stem).strip()
    cleaned = _RELEASE_TAG_RE.sub("", cleaned).strip(" -_.")
    return cleaned or stem


def hex_rgb_to_ass_color(color: Optional[str]) -> Optional[str]:
    """Convert '#RRGGBB' (or 'RRGGBB') hex string to ASS '&H00BBGGRR' format."""
    if not color:
        return None
    s = color.strip()
    if not s:
        return None
    if s.upper().startswith("&H"):
        return s.upper()
    if s.startswith("#"):
        s = s[1:]
    if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
        rr, gg, bb = s[0:2].upper(), s[2:4].upper(), s[4:6].upper()
        return f"&H00{bb}{gg}{rr}"
    return None


def build_customized_preset(
    preset_name: str = "cinema",
    zh_font: Optional[str] = None,
    en_font: Optional[str] = None,
    zh_size: Optional[int] = None,
    en_size: Optional[int] = None,
    zh_color: Optional[str] = None,
    en_color: Optional[str] = None,
    zh_margin_v: Optional[int] = None,
    en_margin_v: Optional[int] = None,
    zh_outline: Optional[float] = None,
    en_outline: Optional[float] = None,
    margin_v: Optional[int] = None,
) -> StylePreset:
    """Return a StylePreset with independent ZH/EN font, size, color, position, and outline overrides."""
    base = get_preset(preset_name)
    zh_ass_color = hex_rgb_to_ass_color(zh_color)
    en_ass_color = hex_rgb_to_ass_color(en_color)
    eff_zh_margin = zh_margin_v if zh_margin_v is not None else margin_v
    eff_en_margin = en_margin_v if en_margin_v is not None else margin_v

    new_styles = {}
    for key, spec in base.styles.items():
        updates: Dict[str, Any] = {}
        if key in ("ZH", "TopZH"):
            if zh_font:
                updates["fontname"] = zh_font
            if zh_size is not None and zh_size > 0:
                updates["fontsize"] = int(zh_size)
            if zh_ass_color:
                updates["primary_colour"] = zh_ass_color
            if zh_outline is not None and zh_outline >= 0:
                updates["outline"] = float(zh_outline)
            if eff_zh_margin is not None and eff_zh_margin >= 0:
                updates["margin_v"] = int(eff_zh_margin) if key == "ZH" else max(12, int(eff_zh_margin))
        elif key in ("EN", "TopEN"):
            if en_font:
                updates["fontname"] = en_font
            if en_size is not None and en_size > 0:
                updates["fontsize"] = int(en_size)
            if en_ass_color:
                updates["primary_colour"] = en_ass_color
            if en_outline is not None and en_outline >= 0:
                updates["outline"] = float(en_outline)
            if eff_en_margin is not None and eff_en_margin >= 0:
                updates["margin_v"] = int(eff_en_margin) if key == "EN" else max(12, int(eff_en_margin))
        elif key == "TopSign":
            if zh_font:
                updates["fontname"] = zh_font
            if zh_size is not None and zh_size > 0:
                updates["fontsize"] = max(20, int(round(zh_size * 0.8)))
            if zh_ass_color:
                updates["primary_colour"] = zh_ass_color
            if zh_outline is not None and zh_outline >= 0:
                updates["outline"] = float(zh_outline)

        new_styles[key] = replace(spec, **updates) if updates else spec

    return StylePreset(
        name=base.name,
        description=base.description,
        play_res_x=base.play_res_x,
        play_res_y=base.play_res_y,
        styles=new_styles,
    )


def _load_style_conf(style_conf: Optional[Path]) -> Dict[str, str]:
    """Read key=value settings from bsub_panel.conf if present, ignoring errors."""
    if not style_conf:
        return {}
    try:
        text = style_conf.read_text(encoding="utf-8")
    except OSError:
        return {}
    out: Dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _parse_bool_conf(val: Optional[str], default: bool) -> bool:
    if val is None:
        return default
    low = val.strip().lower()
    if low in ("yes", "true", "1"):
        return True
    if low in ("no", "false", "0"):
        return False
    return default


def _parse_int_conf(val: Optional[str], default: Optional[int]) -> Optional[int]:
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except ValueError:
        return default


def _parse_float_conf(val: Optional[str], default: Optional[float]) -> Optional[float]:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except ValueError:
        return default


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _write_status(status_path: Optional[Path], payload: Dict[str, Any]) -> None:
    if not status_path:
        return
    try:
        _write_text_atomic(status_path, json.dumps(payload, ensure_ascii=False))
    except OSError:
        pass


def _build_partial_bilingual(
    en_cues: List[SubtitleCue],
    translated_map: Dict[int, str],
    align_config: AlignConfig,
) -> List[BilingualCue]:
    """Pair translated Chinese cues with English cues, leaving untranslated cues as English-only."""
    zh_cues: List[SubtitleCue] = []
    for i, ec in enumerate(en_cues):
        zh_text = translated_map.get(i, "").strip()
        zh_cues.append(
            SubtitleCue(
                start_ms=ec.start_ms,
                end_ms=ec.end_ms,
                text=zh_text,
                alignment=ec.alignment,
                is_sign=ec.is_sign,
            )
        )
    bilingual, _ = pair_exact_1to1(zh_cues, en_cues, config=align_config)
    return bilingual


def _order_chunks_by_playback(
    chunks: List[Tuple[int, int]],
    en_cues: List[SubtitleCue],
    start_ms: int,
) -> List[int]:
    """Return chunk indices ordered so the chunk at start_ms comes first, then forward, then wrap around."""
    if not chunks:
        return []
    if start_ms <= 0:
        return list(range(len(chunks)))

    pivot = 0
    for idx, (s, e) in enumerate(chunks):
        if en_cues[e - 1].end_ms >= start_ms:
            pivot = idx
            break
    return list(range(pivot, len(chunks))) + list(range(0, pivot))


def _load_source_cues(
    source_path: Path,
    en_track: Optional[int] = None,
    prefer_sdh: bool = False,
) -> List[SubtitleCue]:
    if source_path.suffix.lower() in VIDEO_EXTENSIONS:
        if en_track is not None:
            extracted = extract_tracks(source_path, [en_track])
            return parse_subtitle(extracted[en_track], fmt="srt")
        tracks = probe_subtitles(source_path)
        _, sel_en = select_tracks(tracks, prefer_sdh=prefer_sdh)
        if sel_en is None:
            raise RuntimeError(f"No usable text-based subtitle stream found in {source_path.name}.")
        extracted = extract_tracks(source_path, [sel_en.stream_index])
        return parse_subtitle(extracted[sel_en.stream_index], fmt="srt")
    return parse_subtitle_file(source_path)


def _make_stream_translator(
    provider: str,
    model: Optional[str],
    api_key: Optional[str],
    base_url: Optional[str],
) -> SubtitleTranslator:
    p = provider.lower()
    if p == "deepseek":
        return DeepSeekTranslator(
            api_key=api_key or None,
            base_url=base_url or None,
            model=model or "deepseek-chat",
        )
    if p == "gemini":
        return GeminiTranslator(
            api_key=api_key or None,
            model=model or "gemini-2.5-flash",
        )
    if p in ("openai", "openai-compatible"):
        return OpenAICompatibleTranslator(
            api_key=api_key or None,
            base_url=base_url or None,
            model=model or "gpt-4o-mini",
        )
    raise ValueError(f"Unsupported provider: {provider!r}")


def stream_translate(
    source_path: Path,
    out_ass: Path,
    *,
    en_track: Optional[int] = None,
    prefer_sdh: bool = False,
    start_ms: int = 0,
    preset: str = "cinema",
    order: str = "zh-en",
    zh_font: Optional[str] = None,
    en_font: Optional[str] = None,
    zh_size: Optional[int] = None,
    en_size: Optional[int] = None,
    zh_color: Optional[str] = None,
    en_color: Optional[str] = None,
    zh_margin_v: Optional[int] = None,
    en_margin_v: Optional[int] = None,
    zh_outline: Optional[float] = None,
    en_outline: Optional[float] = None,
    show_zh: bool = True,
    show_en: bool = True,
    margin_v: Optional[int] = None,
    provider: str = "deepseek",
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    context: str = "",
    batch_size: int = 20,
    context_window: int = 20,
    workers: int = 6,
    auto_glossary: bool = True,
    cache_path: Optional[Path] = None,
    status_path: Optional[Path] = None,
    style_conf: Optional[Path] = None,
    render_only: bool = False,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Translate subtitles progressively from start_ms, rewriting out_ass after each batch."""
    if cache_path is None:
        cache_path = out_ass.parent / f".{out_ass.stem}.bsub_cache.json"

    _write_status(status_path, {
        "state": "extracting",
        "translated": 0,
        "total": 0,
        "out": str(out_ass),
        "updated_at": time.time(),
    })

    en_cues = _load_source_cues(source_path, en_track=en_track, prefer_sdh=prefer_sdh)
    total = len(en_cues)
    if total == 0:
        raise RuntimeError(f"No subtitle cues found in {source_path.name}.")

    guide, translated_map = _load_cache(cache_path)
    align_cfg = AlignConfig()
    title = out_ass.stem

    def _emit_ass() -> None:
        cur_preset = preset
        cur_zh_font = zh_font
        cur_en_font = en_font
        cur_zh_size = zh_size
        cur_en_size = en_size
        cur_zh_color = zh_color
        cur_en_color = en_color
        cur_zh_margin_v = zh_margin_v
        cur_en_margin_v = en_margin_v
        cur_zh_outline = zh_outline
        cur_en_outline = en_outline
        cur_show_zh = show_zh
        cur_show_en = show_en

        conf = _load_style_conf(style_conf)
        if conf:
            if conf.get("preset"):
                cur_preset = conf["preset"]
            if conf.get("zh_font"):
                cur_zh_font = conf["zh_font"]
            if conf.get("en_font"):
                cur_en_font = conf["en_font"]
            cur_zh_size = _parse_int_conf(conf.get("zh_size"), cur_zh_size)
            cur_en_size = _parse_int_conf(conf.get("en_size"), cur_en_size)
            if conf.get("zh_color"):
                cur_zh_color = conf["zh_color"]
            if conf.get("en_color"):
                cur_en_color = conf["en_color"]
            zh_pct = _parse_float_conf(conf.get("zh_pos_pct"), None)
            if zh_pct is not None:
                clamped = max(0.0, min(95.0, zh_pct))
                cur_zh_margin_v = round(1080 * clamped / 100.0)
            en_pct = _parse_float_conf(conf.get("en_pos_pct"), None)
            if en_pct is not None:
                clamped = max(0.0, min(95.0, en_pct))
                cur_en_margin_v = round(1080 * clamped / 100.0)
            cur_zh_outline = _parse_float_conf(conf.get("zh_outline"), cur_zh_outline)
            cur_en_outline = _parse_float_conf(conf.get("en_outline"), cur_en_outline)
            cur_show_zh = _parse_bool_conf(conf.get("zh_show"), cur_show_zh)
            cur_show_en = _parse_bool_conf(conf.get("en_show"), cur_show_en)

        style_preset = build_customized_preset(
            preset_name=cur_preset,
            zh_font=cur_zh_font,
            en_font=cur_en_font,
            zh_size=cur_zh_size,
            en_size=cur_en_size,
            zh_color=cur_zh_color,
            en_color=cur_en_color,
            zh_margin_v=cur_zh_margin_v,
            en_margin_v=cur_en_margin_v,
            zh_outline=cur_zh_outline,
            en_outline=cur_en_outline,
            margin_v=margin_v,
        )
        bilingual = _build_partial_bilingual(en_cues, translated_map, align_cfg)
        ass_text = render_ass(
            bilingual,
            preset=style_preset,
            order=order,
            title=title,
            separate_tracks=True,
            show_zh=cur_show_zh,
            show_en=cur_show_en,
        )
        _write_text_atomic(out_ass, ass_text)

    # Always write initial ASS immediately (from cache + EN fallback)
    _emit_ass()
    translated_count = sum(1 for i in range(total) if i in translated_map)

    if render_only or translated_count >= total:
        state = "done" if translated_count >= total else "rendered"
        res_info = {
            "state": state,
            "translated": translated_count,
            "total": total,
            "out": str(out_ass),
            "updated_at": time.time(),
        }
        _write_status(status_path, res_info)
        if progress_cb:
            progress_cb(f"{state}: {translated_count}/{total} cues -> {out_ass}")
        return res_info

    translator = _make_stream_translator(
        provider=provider,
        model=model,
        api_key=api_key,
        base_url=base_url,
    )

    chunks = _build_chunks(en_cues, batch_size=batch_size)
    ordered_indices = _order_chunks_by_playback(chunks, en_cues, start_ms=start_ms)

    pending_jobs: List[Tuple[int, int, int, List[Dict[str, object]]]] = []
    for chunk_idx in ordered_indices:
        s, e = chunks[chunk_idx]
        items = [{"id": i, "en": en_cues[i].text} for i in range(s, e) if i not in translated_map]
        if items:
            pending_jobs.append((chunk_idx, s, e, items))

    _write_status(status_path, {
        "state": "translating",
        "translated": translated_count,
        "total": total,
        "batches_done": 0,
        "batches_total": len(pending_jobs),
        "out": str(out_ass),
        "updated_at": time.time(),
    })

    lock = threading.Lock()
    completed_batches = 0
    total_batches = len(pending_jobs)
    t0 = time.monotonic()

    base_context = context.strip() or _infer_title_context(out_ass if out_ass.stem != source_path.stem else source_path)

    def _guide_context_parts() -> Tuple[str, Dict[str, str], str]:
        with lock:
            g = guide
        merged_gloss: Dict[str, str] = {}
        synopsis = ""
        style_notes = ""
        if isinstance(g, dict):
            if isinstance(g.get("glossary"), dict):
                merged_gloss = {str(k): str(v) for k, v in g["glossary"].items()}
            synopsis = str(g.get("synopsis", "")).strip()
            style_notes = str(g.get("style_notes", "")).strip()
        combined = " | ".join(p for p in (base_context, synopsis) if p)
        return combined, merged_gloss, style_notes

    def _extract_guide_task() -> None:
        nonlocal guide
        try:
            script_lines = _sample_script_lines(en_cues, limit=500)
            extracted_guide = translator.extract_episode_guide(script_lines, user_context=base_context)
            with lock:
                guide = extracted_guide
                _write_cache_atomic(cache_path, guide, translated_map)
        except Exception:
            with lock:
                if guide is None:
                    guide = {"synopsis": "", "glossary": {}, "style_notes": ""}

    def _run_job(job: Tuple[int, int, int, List[Dict[str, object]]]) -> None:
        nonlocal completed_batches
        _, s, e, items = job
        ctx_before = (
            [en_cues[k].text for k in range(max(0, s - context_window), s)]
            if context_window > 0
            else []
        )
        ctx_after = (
            [en_cues[k].text for k in range(e, min(total, e + context_window))]
            if context_window > 0
            else []
        )
        combined_ctx, merged_gloss, style_notes = _guide_context_parts()
        chunk_text = "\n".join(ctx_before + [str(it["en"]) for it in items] + ctx_after)
        scoped_gloss = _filter_glossary(merged_gloss, chunk_text)
        res = _translate_slice_with_retry(
            translator=translator,
            items=items,
            context_before=ctx_before,
            context_after=ctx_after,
            show_context=combined_ctx,
            glossary=scoped_gloss,
            style_notes=style_notes,
        )
        with lock:
            translated_map.update(res)
            completed_batches += 1
            _write_cache_atomic(cache_path, guide, translated_map)
            _emit_ass()
            done_cues = sum(1 for i in range(total) if i in translated_map)
            _write_status(status_path, {
                "state": "translating",
                "translated": done_cues,
                "total": total,
                "batches_done": completed_batches,
                "batches_total": total_batches,
                "out": str(out_ass),
                "updated_at": time.time(),
            })
            if progress_cb:
                progress_cb(
                    f"[{completed_batches}/{total_batches}] {done_cues}/{total} cues ({time.monotonic() - t0:.1f}s)"
                )

    try:
        need_guide = auto_glossary and guide is None and len(pending_jobs) > 1
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(2, workers)) as executor:
            if need_guide:
                # Fast-start: translate immediate playback chunk AND extract full episode guide in parallel!
                first_job = pending_jobs[0]
                rest_jobs = pending_jobs[1:]
                f_first = executor.submit(_run_job, first_job)
                f_guide = executor.submit(_extract_guide_task)
                f_guide.result()
                # Once episode guide (synopsis + character glossary + tone) is ready, run all remaining chunks with full context
                futures = [f_first] + [executor.submit(_run_job, job) for job in rest_jobs]
                for fut in concurrent.futures.as_completed(futures):
                    fut.result()
            else:
                futures = [executor.submit(_run_job, job) for job in pending_jobs]
                for fut in concurrent.futures.as_completed(futures):
                    fut.result()
    except Exception as exc:
        done_cues = sum(1 for i in range(total) if i in translated_map)
        _write_status(status_path, {
            "state": "error",
            "error": str(exc),
            "translated": done_cues,
            "total": total,
            "out": str(out_ass),
            "updated_at": time.time(),
        })
        raise

    final_info = {
        "state": "done",
        "translated": total,
        "total": total,
        "batches_done": total_batches,
        "batches_total": total_batches,
        "out": str(out_ass),
        "updated_at": time.time(),
    }
    _write_status(status_path, final_info)
    return final_info
