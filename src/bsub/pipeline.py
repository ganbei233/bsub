"""End-to-end orchestration pipelines for bsub."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from bsub.aligner import align_bilingual, pair_exact_1to1
from bsub.checker import check_cues
from bsub.models import AlignConfig, BilingualCue, MergeStats, SubtitleCue, get_preset
from bsub.parser import parse_subtitle, parse_subtitle_file
from bsub.probe import extract_tracks, mux_subtitle, probe_subtitles, select_tracks
from bsub.renderer import render_ass, render_srt
from bsub.translator import build_translator, translate_cues

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".mov", ".m4v", ".ts", ".avi", ".webm"}


@dataclass
class RunResult:
    outputs: List[Path]
    stats: MergeStats
    check_report: Dict[str, object]
    muxed_video: Optional[Path] = None


def _write_outputs(
    cues: List[BilingualCue],
    out_base: Path,
    formats: List[str],
    preset_name: str,
    order: str,
    title: str,
) -> List[Path]:
    preset = get_preset(preset_name)
    out_base.parent.mkdir(parents=True, exist_ok=True)
    written: List[Path] = []
    for fmt in formats:
        f = fmt.lower().lstrip(".")
        if f == "ass":
            out_path = Path(f"{out_base}.ass")
            out_path.write_text(render_ass(cues, preset=preset, order=order, title=title), encoding="utf-8")
            written.append(out_path)
        elif f == "srt":
            out_path = Path(f"{out_base}.srt")
            out_path.write_text(render_srt(cues, order=order), encoding="utf-8")
            written.append(out_path)
        else:
            raise ValueError(f"Unsupported output format: {fmt!r}")
    return written


def process_merge(
    zh_path: Path,
    en_path: Path,
    out_base: Path,
    formats: Optional[List[str]] = None,
    preset: str = "cinema",
    order: str = "zh-en",
    zh_offset_ms: int = 0,
    en_offset_ms: int = 0,
    align_config: Optional[AlignConfig] = None,
    title: Optional[str] = None,
) -> RunResult:
    """Align two external subtitle files and write styled bilingual outputs."""
    zh_cues = parse_subtitle_file(zh_path, offset_ms=zh_offset_ms)
    en_cues = parse_subtitle_file(en_path, offset_ms=en_offset_ms)
    cfg = align_config or AlignConfig()
    bilingual, stats = align_bilingual(zh_cues, en_cues, config=cfg)
    report = check_cues(bilingual, min_sliver_ms=cfg.min_sliver_ms)
    outputs = _write_outputs(
        bilingual,
        out_base=out_base,
        formats=formats or ["ass", "srt"],
        preset_name=preset,
        order=order,
        title=title or out_base.name,
    )
    return RunResult(outputs=outputs, stats=stats, check_report=report)


def process_video(
    video_path: Path,
    out_dir: Optional[Path] = None,
    formats: Optional[List[str]] = None,
    preset: str = "cinema",
    order: str = "zh-en",
    zh_variant: str = "simp",
    prefer_sdh: bool = False,
    zh_track: Optional[int] = None,
    en_track: Optional[int] = None,
    align_config: Optional[AlignConfig] = None,
    mux: bool = False,
    translate_missing: bool = False,
    force_translate: bool = False,
    provider: str = "auto",
    model: Optional[str] = None,
    context: str = "",
    batch_size: int = 25,
    context_window: int = 15,
    workers: int = 12,
    auto_glossary: bool = True,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> RunResult:
    """Extract ZH/EN subtitles from a video, align them, and emit bilingual files."""
    if not video_path.exists():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    tracks = probe_subtitles(video_path)
    sel_zh, sel_en = select_tracks(
        tracks,
        zh_variant=zh_variant,
        prefer_sdh=prefer_sdh,
        zh_track=zh_track,
        en_track=en_track,
    )

    if sel_en is None:
        raise RuntimeError(f"No usable text-based English subtitle stream found in {video_path.name}.")

    use_translation = force_translate or (sel_zh is None and translate_missing)
    to_extract = [sel_en.stream_index]
    if sel_zh is not None and not use_translation:
        to_extract.append(sel_zh.stream_index)
    extracted = extract_tracks(video_path, to_extract)

    en_cues = parse_subtitle(extracted[sel_en.stream_index], fmt="srt")
    zh_cues: List[SubtitleCue]

    if not use_translation and sel_zh is not None:
        zh_cues = parse_subtitle(extracted[sel_zh.stream_index], fmt="srt")
    elif use_translation:
        translator = build_translator(provider=provider, model=model)
        cache_dir = out_dir or video_path.parent
        cache_path = cache_dir / f".{video_path.stem}.bsub_translate_cache.json"
        zh_cues = translate_cues(
            en_cues,
            translator=translator,
            batch_size=batch_size,
            context_window=context_window,
            workers=workers,
            context=context,
            auto_glossary=auto_glossary,
            cache_path=cache_path,
            progress_cb=progress_cb,
        )
    else:
        raise RuntimeError(
            f"No usable text-based Chinese subtitle stream found in {video_path.name}. "
            "Pass --translate to generate Chinese subtitles with an LLM."
        )

    cfg = align_config or AlignConfig()
    if use_translation:
        bilingual, stats = pair_exact_1to1(zh_cues, en_cues, config=cfg)
    else:
        bilingual, stats = align_bilingual(zh_cues, en_cues, config=cfg)
    report = check_cues(bilingual, min_sliver_ms=cfg.min_sliver_ms)

    dest_dir = out_dir or video_path.parent
    out_base = dest_dir / f"{video_path.stem}.{order}"
    outputs = _write_outputs(
        bilingual,
        out_base=out_base,
        formats=formats or ["ass", "srt"],
        preset_name=preset,
        order=order,
        title=video_path.stem,
    )

    muxed_path: Optional[Path] = None
    if mux and outputs:
        preferred_sub = next((p for p in outputs if p.suffix == ".ass"), outputs[0])
        mux_out = dest_dir / f"{video_path.stem}.bilingual{video_path.suffix}"
        muxed_path = mux_subtitle(video_path, preferred_sub, mux_out)

    return RunResult(outputs=outputs, stats=stats, check_report=report, muxed_video=muxed_path)


def process_directory(directory: Path, **kwargs: object) -> List[tuple[Path, RunResult]]:
    """Run process_video over all video files in a directory (sorted)."""
    videos = sorted(
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS and not p.stem.endswith(".bilingual")
    )
    results: List[tuple[Path, RunResult]] = []
    for vid in videos:
        res = process_video(vid, **kwargs)  # type: ignore[arg-type]
        results.append((vid, res))
    return results


def process_translate(
    source_path: Path,
    out_base: Path,
    formats: Optional[List[str]] = None,
    preset: str = "cinema",
    order: str = "zh-en",
    provider: str = "auto",
    model: Optional[str] = None,
    context: str = "",
    glossary: Optional[Dict[str, str]] = None,
    en_track: Optional[int] = None,
    prefer_sdh: bool = False,
    align_config: Optional[AlignConfig] = None,
    batch_size: int = 25,
    context_window: int = 15,
    workers: int = 12,
    auto_glossary: bool = True,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> RunResult:
    """Translate an English SRT/VTT/ASS or video's English track into 1:1 bilingual subtitles."""
    if source_path.suffix.lower() in VIDEO_EXTENSIONS:
        tracks = probe_subtitles(source_path)
        _, sel_en = select_tracks(tracks, prefer_sdh=prefer_sdh, en_track=en_track)
        if sel_en is None:
            raise RuntimeError(f"No usable English subtitle stream found in {source_path.name}.")
        extracted = extract_tracks(source_path, [sel_en.stream_index])
        en_cues = parse_subtitle(extracted[sel_en.stream_index], fmt="srt")
    else:
        en_cues = parse_subtitle_file(source_path)

    translator = build_translator(provider=provider, model=model)
    cache_path = out_base.parent / f".{out_base.name}.bsub_translate_cache.json"
    zh_cues = translate_cues(
        en_cues,
        translator=translator,
        batch_size=batch_size,
        context_window=context_window,
        workers=workers,
        context=context,
        glossary=glossary,
        auto_glossary=auto_glossary,
        cache_path=cache_path,
        progress_cb=progress_cb,
    )
    cfg = align_config or AlignConfig()
    bilingual, stats = pair_exact_1to1(zh_cues, en_cues, config=cfg)
    report = check_cues(bilingual, min_sliver_ms=cfg.min_sliver_ms)
    outputs = _write_outputs(
        bilingual,
        out_base=out_base,
        formats=formats or ["ass", "srt"],
        preset_name=preset,
        order=order,
        title=out_base.name,
    )
    return RunResult(outputs=outputs, stats=stats, check_report=report)
