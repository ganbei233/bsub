"""Media probing, subtitle track selection, extraction, and MKV muxing via ffmpeg/ffprobe."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from bsub.models import TrackInfo

_EXTRA_BIN_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")


def _resolve_binary(name: str) -> str:
    """Resolve an executable even when launched from GUI apps with minimal PATH."""
    found = shutil.which(name)
    if found:
        return found
    for d in _EXTRA_BIN_DIRS:
        candidate = Path(d) / name
        if candidate.is_file():
            return str(candidate)
    return name

TEXT_SUB_CODECS = {
    "subrip",
    "ass",
    "ssa",
    "webvtt",
    "mov_text",
    "text",
    "srt",
}

ZH_LANGS = {"chi", "zho", "zh", "cmn", "yue"}
EN_LANGS = {"eng", "en"}


def _parse_int(value: object) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(str(value))
    except (ValueError, TypeError):
        return None


def parse_ffprobe_streams(raw_json: str) -> List[TrackInfo]:
    """Parse ffprobe JSON output into TrackInfo objects."""
    payload = json.loads(raw_json)
    tracks: List[TrackInfo] = []
    for s in payload.get("streams", []):
        if s.get("codec_type") != "subtitle":
            continue
        tags = s.get("tags") or {}
        disp = s.get("disposition") or {}
        codec = str(s.get("codec_name") or "").lower()
        lang = str(tags.get("language") or "").lower()
        title = str(tags.get("title") or "")
        title_l = title.lower()
        frames = _parse_int(tags.get("NUMBER_OF_FRAMES") or s.get("nb_frames"))
        is_sdh = bool(disp.get("hearing_impaired")) or any(
            tok in title_l for tok in ("sdh", "cc", "hearing impaired", "closed caption")
        )
        tracks.append(
            TrackInfo(
                stream_index=int(s["index"]),
                codec_name=codec,
                language=lang,
                title=title,
                frames=frames,
                is_default=bool(disp.get("default")),
                is_forced=bool(disp.get("forced")) or "forced" in title_l,
                is_sdh=is_sdh,
                is_text_based=codec in TEXT_SUB_CODECS,
            )
        )
    return tracks


def probe_subtitles(video_path: Path) -> List[TrackInfo]:
    """Run ffprobe on a media file and return all subtitle streams."""
    cmd = [
        _resolve_binary("ffprobe"),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_streams",
        "-select_streams",
        "s",
        str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {video_path}: {res.stderr.strip()}")
    return parse_ffprobe_streams(res.stdout)


def _score_zh_track(track: TrackInfo, zh_variant: str) -> Optional[int]:
    if not track.is_text_based:
        return None
    title_l = track.title.lower()
    is_zh_lang = track.language in ZH_LANGS or track.language.startswith("zh-")
    is_zh_title = any(
        tok in title_l
        for tok in (
            "chinese",
            "simplified",
            "traditional",
            "chs",
            "cht",
            "hans",
            "hant",
            "mandarin",
            "cantonese",
            "中文",
            "简体",
            "繁体",
            "繁體",
            "简",
            "繁",
        )
    )
    if not (is_zh_lang or is_zh_title):
        return None

    score = 100
    is_simp = any(tok in title_l for tok in ("simplified", "chs", "hans", "简体", "简中", "简"))
    is_trad = any(tok in title_l for tok in ("traditional", "cht", "hant", "繁体", "繁體", "繁中", "繁"))

    if zh_variant == "simp":
        if is_simp:
            score += 50
        elif is_trad:
            score -= 40
    elif zh_variant == "trad":
        if is_trad:
            score += 50
        elif is_simp:
            score -= 40

    if "cantonese" in title_l or track.language == "yue":
        score -= 25
    if track.is_forced:
        score -= 60
    if track.is_sdh:
        score -= 10
    if track.is_default:
        score += 5
    if track.frames:
        score += min(track.frames // 50, 15)
    return score


def _score_en_track(track: TrackInfo, prefer_sdh: bool) -> Optional[int]:
    if not track.is_text_based:
        return None
    title_l = track.title.lower()
    is_en_lang = track.language in EN_LANGS or track.language.startswith("en-")
    is_en_title = "english" in title_l
    if not (is_en_lang or is_en_title):
        return None

    score = 100
    if track.is_forced:
        score -= 60
    if prefer_sdh:
        score += 30 if track.is_sdh else 0
    else:
        score -= 30 if track.is_sdh else 0
    if track.is_default:
        score += 5
    if not track.title:
        score += 5
    if track.frames:
        score += min(track.frames // 50, 15)
    return score


def select_tracks(
    tracks: List[TrackInfo],
    zh_variant: str = "simp",
    prefer_sdh: bool = False,
    zh_track: Optional[int] = None,
    en_track: Optional[int] = None,
) -> Tuple[Optional[TrackInfo], Optional[TrackInfo]]:
    """Select the best Chinese and English text subtitle tracks."""
    by_index = {t.stream_index: t for t in tracks}

    selected_zh: Optional[TrackInfo] = None
    if zh_track is not None:
        if zh_track not in by_index:
            raise ValueError(f"Chinese stream index #{zh_track} not found.")
        selected_zh = by_index[zh_track]
        if not selected_zh.is_text_based:
            raise ValueError(
                f"Stream #{zh_track} ({selected_zh.codec_name}) is not a text-based subtitle."
            )
    else:
        best_score = None
        for t in tracks:
            s = _score_zh_track(t, zh_variant=zh_variant)
            if s is not None and (best_score is None or s > best_score):
                best_score = s
                selected_zh = t

    selected_en: Optional[TrackInfo] = None
    if en_track is not None:
        if en_track not in by_index:
            raise ValueError(f"English stream index #{en_track} not found.")
        selected_en = by_index[en_track]
        if not selected_en.is_text_based:
            raise ValueError(
                f"Stream #{en_track} ({selected_en.codec_name}) is not a text-based subtitle."
            )
    else:
        best_score = None
        for t in tracks:
            s = _score_en_track(t, prefer_sdh=prefer_sdh)
            if s is not None and (best_score is None or s > best_score):
                best_score = s
                selected_en = t

    return selected_zh, selected_en


def extract_tracks(video_path: Path, stream_indices: Iterable[int]) -> Dict[int, str]:
    """Extract multiple subtitle streams as SRT text in a single ffmpeg pass."""
    indices = list(dict.fromkeys(stream_indices))
    if not indices:
        return {}

    with tempfile.TemporaryDirectory(prefix="bsub_extract_") as tmp_dir:
        tmp = Path(tmp_dir)
        cmd = [_resolve_binary("ffmpeg"), "-v", "error", "-y", "-i", str(video_path)]
        out_files: Dict[int, Path] = {}
        for idx in indices:
            out_path = tmp / f"stream_{idx}.srt"
            out_files[idx] = out_path
            cmd.extend(["-map", f"0:{idx}", "-c:s", "srt", "-f", "srt", str(out_path)])

        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"ffmpeg subtitle extraction failed: {res.stderr.strip()}")

        extracted: Dict[int, str] = {}
        for idx, path in out_files.items():
            extracted[idx] = path.read_text(encoding="utf-8", errors="replace")
        return extracted


def mux_subtitle(
    video_path: Path,
    sub_path: Path,
    out_video_path: Path,
    title: str = "中英双语 (Bilingual)",
    lang: str = "chi",
    set_default: bool = True,
) -> Path:
    """Mux a sidecar subtitle into a new MKV/MP4 container without re-encoding."""
    if out_video_path.resolve() == video_path.resolve():
        raise ValueError("Output video path must differ from input video path.")

    existing = probe_subtitles(video_path)
    new_sub_idx = len(existing)

    cmd = [
        _resolve_binary("ffmpeg"),
        "-v",
        "error",
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(sub_path),
        "-map",
        "0",
        "-map",
        "1:0",
        "-c",
        "copy",
        f"-metadata:s:s:{new_sub_idx}",
        f"language={lang}",
        f"-metadata:s:s:{new_sub_idx}",
        f"title={title}",
    ]
    if set_default:
        cmd.extend([f"-disposition:s:{new_sub_idx}", "default"])

    cmd.append(str(out_video_path))
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg mux failed: {res.stderr.strip()}")
    return out_video_path
