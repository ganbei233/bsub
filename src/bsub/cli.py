"""Command-line interface for bsub."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

from bsub import __version__
from bsub.checker import check_file, format_check_report
from bsub.models import AlignConfig, STYLE_PRESETS
from bsub.pipeline import process_directory, process_merge, process_translate, process_video
from bsub.probe import probe_subtitles, select_tracks
from bsub.stream import stream_translate


def _add_common_output_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--format",
        nargs="+",
        default=["ass", "srt"],
        choices=["ass", "srt"],
        help="Output subtitle formats (default: ass srt).",
    )
    parser.add_argument(
        "--preset",
        default="cinema",
        choices=sorted(STYLE_PRESETS.keys()),
        help="ASS styling preset (default: cinema).",
    )
    parser.add_argument(
        "--order",
        default="zh-en",
        choices=["zh-en", "en-zh"],
        help="Top/bottom language order (default: zh-en).",
    )
    parser.add_argument(
        "--snap-ms",
        type=int,
        default=250,
        help="Cross-track boundary snap threshold in ms (default: 250).",
    )
    parser.add_argument(
        "--max-1to1-snap-ms",
        type=int,
        default=600,
        help="Exclusive 1-to-1 pair boundary snap threshold in ms (default: 600).",
    )
    parser.add_argument(
        "--min-sliver-ms",
        type=int,
        default=150,
        help="Absorb single-language micro-slivers shorter than this ms (default: 150).",
    )
    parser.add_argument(
        "--no-reflow",
        action="store_true",
        help="Keep original line breaks inside cues instead of reflowing short lines.",
    )
    parser.add_argument(
        "--drop-en-only-lyrics",
        action="store_true",
        help="Drop untranslated English song lyrics (♪) that have no Chinese subtitle.",
    )


def _add_translation_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--provider",
        default="auto",
        choices=["auto", "deepseek", "gemini", "openai"],
        help="LLM provider (default: auto).",
    )
    parser.add_argument("--model", default=None, help="LLM model name override.")
    parser.add_argument("--context", default="", help="Show/film context hint for LLM translation.")
    parser.add_argument(
        "--workers",
        type=int,
        default=12,
        help="Parallel worker threads for LLM translation (default: 12).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=25,
        help="Target cues per translation chunk (default: 25).",
    )
    parser.add_argument(
        "--context-window",
        type=int,
        default=15,
        help="Preceding and following cues included as read-only context (default: 15).",
    )
    parser.add_argument(
        "--no-auto-glossary",
        action="store_true",
        help="Skip Pass 1 global synopsis & glossary extraction.",
    )


def _align_config_from_args(args: argparse.Namespace) -> AlignConfig:
    return AlignConfig(
        snap_ms=args.snap_ms,
        max_1to1_snap_ms=args.max_1to1_snap_ms,
        min_sliver_ms=args.min_sliver_ms,
        reflow=not args.no_reflow,
        drop_en_only_lyrics=args.drop_en_only_lyrics,
    )


def _print_result(res) -> None:
    s = res.stats
    print(
        f"Aligned: {s.zh_input_cues} ZH + {s.en_input_cues} EN -> {s.output_cues} events "
        f"({s.bilingual_cues} bilingual / {s.bilingual_coverage_pct:.1f}%, "
        f"{s.top_dialogue_cues} top-dlg, {s.top_sign_cues} top-sign)"
    )
    print(
        f"Cleanup: snapped {s.snapped_1to1_boundaries} 1:1 edges, "
        f"{s.snapped_cross_boundaries} cross edges, absorbed {s.slivers_cleaned} slivers"
    )
    print(format_check_report(res.check_report))
    for path in res.outputs:
        print(f"Wrote: {path}")
    if res.muxed_video:
        print(f"Muxed: {res.muxed_video}")


def _cmd_inspect(args: argparse.Namespace) -> int:
    video = Path(args.video)
    tracks = probe_subtitles(video)
    sel_zh, sel_en = select_tracks(
        tracks,
        zh_variant=args.zh_variant,
        prefer_sdh=args.prefer_sdh,
    )
    print(f"File: {video}")
    print(f"Found {len(tracks)} subtitle stream(s):")
    for t in tracks:
        markers = []
        if sel_zh and t.stream_index == sel_zh.stream_index:
            markers.append("AUTO:ZH")
        if sel_en and t.stream_index == sel_en.stream_index:
            markers.append("AUTO:EN")
        tag = f"  <-- {', '.join(markers)}" if markers else ""
        print(f"  {t.label}{tag}")
    return 0


def _cmd_auto(args: argparse.Namespace) -> int:
    target = Path(args.target)
    out_dir = Path(args.out_dir) if args.out_dir else None
    cfg = _align_config_from_args(args)

    if target.is_dir():
        results = process_directory(
            target,
            out_dir=out_dir,
            formats=args.format,
            preset=args.preset,
            order=args.order,
            zh_variant=args.zh_variant,
            prefer_sdh=args.prefer_sdh,
            zh_track=args.zh_track,
            en_track=args.en_track,
            align_config=cfg,
            mux=args.mux,
            translate_missing=args.translate,
            force_translate=args.force_translate,
            provider=args.provider,
            model=args.model,
            context=args.context,
            batch_size=args.batch_size,
            context_window=args.context_window,
            workers=args.workers,
            auto_glossary=not args.no_auto_glossary,
            progress_cb=lambda msg: print(msg, flush=True),
        )
        print(f"Processed {len(results)} video(s) in {target}:")
        for vid, res in results:
            print(f"\n=== {vid.name} ===")
            _print_result(res)
        return 0

    res = process_video(
        target,
        out_dir=out_dir,
        formats=args.format,
        preset=args.preset,
        order=args.order,
        zh_variant=args.zh_variant,
        prefer_sdh=args.prefer_sdh,
        zh_track=args.zh_track,
        en_track=args.en_track,
        align_config=cfg,
        mux=args.mux,
        translate_missing=args.translate,
        force_translate=args.force_translate,
        provider=args.provider,
        model=args.model,
        context=args.context,
        batch_size=args.batch_size,
        context_window=args.context_window,
        workers=args.workers,
        auto_glossary=not args.no_auto_glossary,
        progress_cb=lambda msg: print(msg, flush=True),
    )
    _print_result(res)
    return 0 if res.check_report["ok"] else 1


def _cmd_merge(args: argparse.Namespace) -> int:
    zh_path = Path(args.zh_sub)
    en_path = Path(args.en_sub)
    out_base = Path(args.out) if args.out else zh_path.with_name(f"{zh_path.stem}.{args.order}")
    cfg = _align_config_from_args(args)
    res = process_merge(
        zh_path=zh_path,
        en_path=en_path,
        out_base=out_base,
        formats=args.format,
        preset=args.preset,
        order=args.order,
        zh_offset_ms=args.zh_offset,
        en_offset_ms=args.en_offset,
        align_config=cfg,
    )
    _print_result(res)
    return 0 if res.check_report["ok"] else 1


def _cmd_translate(args: argparse.Namespace) -> int:
    src = Path(args.source)
    out_base = Path(args.out) if args.out else src.with_name(f"{src.stem}.{args.order}")
    glossary: Optional[Dict[str, str]] = None
    if args.glossary:
        glossary = json.loads(Path(args.glossary).read_text(encoding="utf-8"))
    cfg = _align_config_from_args(args)
    res = process_translate(
        source_path=src,
        out_base=out_base,
        formats=args.format,
        preset=args.preset,
        order=args.order,
        provider=args.provider,
        model=args.model,
        context=args.context,
        glossary=glossary,
        en_track=args.en_track,
        prefer_sdh=args.prefer_sdh,
        align_config=cfg,
        batch_size=args.batch_size,
        context_window=args.context_window,
        workers=args.workers,
        auto_glossary=not args.no_auto_glossary,
        progress_cb=lambda msg: print(msg, flush=True),
    )
    _print_result(res)
    return 0 if res.check_report["ok"] else 1


def _cmd_check(args: argparse.Namespace) -> int:
    report = check_file(Path(args.sub_file), min_sliver_ms=args.min_sliver_ms)
    print(f"File: {report['path']}")
    print(format_check_report(report))
    return 0 if report["ok"] else 1


def _cmd_stream(args: argparse.Namespace) -> int:
    src = Path(args.source)
    out_ass = Path(args.out) if args.out else src.with_name(f"{src.stem}.{args.order}.ass")
    cache_path = Path(args.cache_file) if args.cache_file else None
    status_path = Path(args.status_file) if args.status_file else None
    style_conf = Path(args.style_conf) if args.style_conf else None
    stream_translate(
        source_path=src,
        out_ass=out_ass,
        en_track=args.en_track,
        prefer_sdh=args.prefer_sdh,
        start_ms=args.start_ms,
        preset=args.preset,
        order=args.order,
        zh_font=args.zh_font,
        en_font=args.en_font,
        zh_size=args.zh_size,
        en_size=args.en_size,
        zh_color=args.zh_color,
        en_color=args.en_color,
        zh_margin_v=args.zh_margin_v,
        en_margin_v=args.en_margin_v,
        zh_outline=args.zh_outline,
        en_outline=args.en_outline,
        show_zh=not args.hide_zh,
        show_en=not args.hide_en,
        margin_v=args.margin_v,
        provider=args.provider,
        model=args.model,
        api_key=args.api_key,
        base_url=args.base_url,
        context=args.context,
        batch_size=args.batch_size,
        context_window=args.context_window,
        workers=args.workers,
        auto_glossary=not args.no_auto_glossary,
        cache_path=cache_path,
        status_path=status_path,
        style_conf=style_conf,
        render_only=args.render_only,
        progress_cb=lambda msg: print(msg, flush=True),
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bsub",
        description="Bilingual Chinese-English subtitle extraction, alignment, styling, and translation tool.",
    )
    parser.add_argument("--version", action="version", version=f"bsub {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="List subtitle tracks in a video and show auto-selection.")
    p_inspect.add_argument("video", help="Path to MKV/MP4 video file.")
    p_inspect.add_argument("--zh-variant", default="simp", choices=["simp", "trad"])
    p_inspect.add_argument("--prefer-sdh", action="store_true")
    p_inspect.set_defaults(func=_cmd_inspect)

    p_auto = sub.add_parser("auto", help="Extract, align, and style bilingual subtitles from a video or directory.")
    p_auto.add_argument("target", help="Path to a video file or directory of videos.")
    p_auto.add_argument("--out-dir", default=None, help="Output directory (defaults to video's directory).")
    p_auto.add_argument("--zh-variant", default="simp", choices=["simp", "trad"], help="Preferred Chinese variant.")
    p_auto.add_argument("--prefer-sdh", action="store_true", help="Prefer English SDH track.")
    p_auto.add_argument("--zh-track", type=int, default=None, help="Explicit Chinese stream index.")
    p_auto.add_argument("--en-track", type=int, default=None, help="Explicit English stream index.")
    p_auto.add_argument("--mux", action="store_true", help="Mux generated subtitle into a new .bilingual MKV/MP4.")
    p_auto.add_argument("--translate", action="store_true", help="Translate English track via LLM if Chinese is missing.")
    p_auto.add_argument("--force-translate", action="store_true", help="Ignore embedded Chinese track and translate 1:1 from English.")
    _add_translation_args(p_auto)
    _add_common_output_args(p_auto)
    p_auto.set_defaults(func=_cmd_auto)

    p_merge = sub.add_parser("merge", help="Align two external Chinese and English subtitle files.")
    p_merge.add_argument("zh_sub", help="Chinese subtitle file (.srt/.vtt/.ass).")
    p_merge.add_argument("en_sub", help="English subtitle file (.srt/.vtt/.ass).")
    p_merge.add_argument("-o", "--out", default=None, help="Output base path (without extension).")
    p_merge.add_argument("--zh-offset", type=int, default=0, help="Chinese time offset in ms.")
    p_merge.add_argument("--en-offset", type=int, default=0, help="English time offset in ms.")
    _add_common_output_args(p_merge)
    p_merge.set_defaults(func=_cmd_merge)

    p_tr = sub.add_parser("translate", help="Translate an English subtitle or video track 1:1 to bilingual subtitles.")
    p_tr.add_argument("source", help="English subtitle file or video file.")
    p_tr.add_argument("-o", "--out", default=None, help="Output base path (without extension).")
    p_tr.add_argument("--glossary", default=None, help="Path to JSON dict of {english: chinese} terms.")
    p_tr.add_argument("--en-track", type=int, default=None)
    p_tr.add_argument("--prefer-sdh", action="store_true")
    _add_translation_args(p_tr)
    _add_common_output_args(p_tr)
    p_tr.set_defaults(func=_cmd_translate)

    p_chk = sub.add_parser("check", help="Validate an existing bilingual .ass or .srt subtitle file.")
    p_chk.add_argument("sub_file", help="Path to .ass or .srt file.")
    p_chk.add_argument("--min-sliver-ms", type=int, default=150)
    p_chk.set_defaults(func=_cmd_check)

    p_st = sub.add_parser("stream", help="Progressive watch-while-translating mode for mpv.")
    p_st.add_argument("source", help="Subtitle file or video file.")
    p_st.add_argument("-o", "--out", default=None, help="Output .ass file path.")
    p_st.add_argument("--en-track", type=int, default=None, help="FFmpeg subtitle stream index.")
    p_st.add_argument("--prefer-sdh", action="store_true")
    p_st.add_argument("--start-ms", type=int, default=0, help="Current playback position in ms (prioritized first).")
    p_st.add_argument("--preset", default="cinema", choices=sorted(STYLE_PRESETS.keys()))
    p_st.add_argument("--order", default="zh-en", choices=["zh-en", "en-zh"])
    p_st.add_argument("--zh-font", default=None)
    p_st.add_argument("--en-font", default=None)
    p_st.add_argument("--zh-size", type=int, default=None)
    p_st.add_argument("--en-size", type=int, default=None)
    p_st.add_argument("--zh-color", default=None, help="Chinese primary color in #RRGGBB format.")
    p_st.add_argument("--en-color", default=None, help="English/source primary color in #RRGGBB format.")
    p_st.add_argument("--zh-margin-v", type=int, default=None, help="Chinese vertical margin (bottom distance).")
    p_st.add_argument("--en-margin-v", type=int, default=None, help="English/source vertical margin (bottom distance).")
    p_st.add_argument("--zh-outline", type=float, default=None, help="Chinese outline thickness.")
    p_st.add_argument("--en-outline", type=float, default=None, help="English/source outline thickness.")
    p_st.add_argument("--hide-zh", action="store_true", help="Hide Chinese subtitle track.")
    p_st.add_argument("--hide-en", action="store_true", help="Hide English/source subtitle track.")
    p_st.add_argument("--margin-v", type=int, default=None)
    p_st.add_argument("--provider", default="deepseek", choices=["deepseek", "openai", "gemini"])
    p_st.add_argument("--model", default=None)
    p_st.add_argument("--api-key", default=None)
    p_st.add_argument("--base-url", default=None)
    p_st.add_argument("--context", default="")
    p_st.add_argument("--batch-size", type=int, default=20)
    p_st.add_argument("--context-window", type=int, default=20)
    p_st.add_argument("--workers", type=int, default=6)
    p_st.add_argument("--no-auto-glossary", action="store_true")
    p_st.add_argument("--cache-file", default=None)
    p_st.add_argument("--status-file", default=None)
    p_st.add_argument("--style-conf", default=None, help="Path to bsub_panel.conf to reload live style settings on each batch.")
    p_st.add_argument("--render-only", action="store_true", help="Re-render .ass from cache without calling API.")
    p_st.set_defaults(func=_cmd_stream)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
