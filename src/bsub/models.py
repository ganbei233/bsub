"""Core data models and ASS styling presets for bsub."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional


@dataclass
class SubtitleCue:
    """A single parsed subtitle cue."""

    start_ms: int
    end_ms: int
    text: str
    alignment: Optional[int] = None
    is_sign: bool = False

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


@dataclass
class TrackInfo:
    """Metadata for a subtitle stream discovered via ffprobe."""

    stream_index: int
    codec_name: str
    language: str
    title: str
    frames: Optional[int]
    is_default: bool
    is_forced: bool
    is_sdh: bool
    is_text_based: bool

    @property
    def label(self) -> str:
        flags = []
        if self.is_default:
            flags.append("default")
        if self.is_forced:
            flags.append("forced")
        if self.is_sdh:
            flags.append("SDH")
        if not self.is_text_based:
            flags.append("bitmap")
        flag_str = f" [{', '.join(flags)}]" if flags else ""
        title_str = f" {self.title!r}" if self.title else ""
        frames_str = f" ({self.frames} cues)" if self.frames is not None else ""
        return f"#{self.stream_index} {self.codec_name} lang={self.language or '?'}{title_str}{frames_str}{flag_str}"


@dataclass
class BilingualCue:
    """An aligned bilingual subtitle event."""

    start_ms: int
    end_ms: int
    zh: str = ""
    en: str = ""
    layer: str = "dialogue"  # "dialogue" | "top_dialogue" | "top_sign"

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


@dataclass
class AlignConfig:
    """Configuration parameters for bilingual timeline alignment."""

    snap_ms: int = 250
    max_1to1_snap_ms: int = 600
    min_sliver_ms: int = 150
    min_duration_ms: int = 200
    reflow: bool = True
    max_en_line_len: int = 68
    max_zh_line_len: int = 28
    drop_en_only_lyrics: bool = False


@dataclass
class MergeStats:
    """Statistics produced during bilingual alignment."""

    zh_input_cues: int = 0
    en_input_cues: int = 0
    output_cues: int = 0
    bilingual_cues: int = 0
    zh_only_cues: int = 0
    en_only_cues: int = 0
    top_sign_cues: int = 0
    top_dialogue_cues: int = 0
    snapped_1to1_boundaries: int = 0
    snapped_cross_boundaries: int = 0
    slivers_cleaned: int = 0

    @property
    def bilingual_coverage_pct(self) -> float:
        dlg_total = self.bilingual_cues + self.zh_only_cues + self.en_only_cues
        if dlg_total == 0:
            return 0.0
        return (self.bilingual_cues / dlg_total) * 100.0


@dataclass(frozen=True)
class AssStyleSpec:
    """ASS V4+ Style definition (colors use &HAABBGGRR format)."""

    name: str
    fontname: str
    fontsize: int
    primary_colour: str
    secondary_colour: str = "&H000000FF"
    outline_colour: str = "&H00000000"
    back_colour: str = "&H80000000"
    bold: int = 0
    italic: int = 0
    underline: int = 0
    strikeout: int = 0
    scale_x: int = 100
    scale_y: int = 100
    spacing: float = 0.0
    angle: float = 0.0
    border_style: int = 1
    outline: float = 2.0
    shadow: float = 1.0
    alignment: int = 2
    margin_l: int = 60
    margin_r: int = 60
    margin_v: int = 30
    encoding: int = 1

    def to_ass_line(self) -> str:
        fields = [
            self.name,
            self.fontname,
            str(self.fontsize),
            self.primary_colour,
            self.secondary_colour,
            self.outline_colour,
            self.back_colour,
            str(self.bold),
            str(self.italic),
            str(self.underline),
            str(self.strikeout),
            str(self.scale_x),
            str(self.scale_y),
            f"{self.spacing:g}",
            f"{self.angle:g}",
            str(self.border_style),
            f"{self.outline:g}",
            f"{self.shadow:g}",
            str(self.alignment),
            str(self.margin_l),
            str(self.margin_r),
            str(self.margin_v),
            str(self.encoding),
        ]
        return "Style: " + ",".join(fields)


@dataclass(frozen=True)
class StylePreset:
    """Collection of ASS styles for a complete bilingual subtitle layout."""

    name: str
    description: str
    play_res_x: int = 1920
    play_res_y: int = 1080
    styles: Dict[str, AssStyleSpec] = field(default_factory=dict)


def _build_presets() -> Dict[str, StylePreset]:
    cinema = StylePreset(
        name="cinema",
        description="Warm cinema look: crisp white Chinese + soft cream English with balanced outline and shadow.",
        styles={
            "ZH": AssStyleSpec(
                name="ZH",
                fontname="PingFang SC",
                fontsize=58,
                primary_colour="&H00FFFFFF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.2,
                shadow=1.2,
                alignment=2,
                margin_l=60,
                margin_r=60,
                margin_v=30,
            ),
            "EN": AssStyleSpec(
                name="EN",
                fontname="Helvetica Neue",
                fontsize=38,
                primary_colour="&H00CCF2FF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.0,
                shadow=1.0,
                alignment=2,
                margin_l=60,
                margin_r=60,
                margin_v=30,
            ),
            "TopZH": AssStyleSpec(
                name="TopZH",
                fontname="PingFang SC",
                fontsize=58,
                primary_colour="&H00FFFFFF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.2,
                shadow=1.2,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=28,
            ),
            "TopEN": AssStyleSpec(
                name="TopEN",
                fontname="Helvetica Neue",
                fontsize=38,
                primary_colour="&H00CCF2FF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.0,
                shadow=1.0,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=28,
            ),
            "TopSign": AssStyleSpec(
                name="TopSign",
                fontname="PingFang SC",
                fontsize=46,
                primary_colour="&H00D8F0FF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.0,
                shadow=1.0,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=24,
            ),
        },
    )

    netflix = StylePreset(
        name="netflix",
        description="Clean streaming style: pure white Chinese + light gray English, bold outline, no drop shadow.",
        styles={
            "ZH": AssStyleSpec(
                name="ZH",
                fontname="PingFang SC",
                fontsize=56,
                primary_colour="&H00FFFFFF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.5,
                shadow=0.0,
                alignment=2,
                margin_l=60,
                margin_r=60,
                margin_v=32,
            ),
            "EN": AssStyleSpec(
                name="EN",
                fontname="Helvetica Neue",
                fontsize=36,
                primary_colour="&H00E4E4E4",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.5,
                shadow=0.0,
                alignment=2,
                margin_l=60,
                margin_r=60,
                margin_v=32,
            ),
            "TopZH": AssStyleSpec(
                name="TopZH",
                fontname="PingFang SC",
                fontsize=56,
                primary_colour="&H00FFFFFF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.5,
                shadow=0.0,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=28,
            ),
            "TopEN": AssStyleSpec(
                name="TopEN",
                fontname="Helvetica Neue",
                fontsize=36,
                primary_colour="&H00E4E4E4",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.5,
                shadow=0.0,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=28,
            ),
            "TopSign": AssStyleSpec(
                name="TopSign",
                fontname="PingFang SC",
                fontsize=44,
                primary_colour="&H00F0F0F0",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.4,
                shadow=0.0,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=24,
            ),
        },
    )

    minimal = StylePreset(
        name="minimal",
        description="Compact understated typography for laptops and desktop monitors.",
        styles={
            "ZH": AssStyleSpec(
                name="ZH",
                fontname="PingFang SC",
                fontsize=50,
                primary_colour="&H00FFFFFF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=1.8,
                shadow=0.8,
                alignment=2,
                margin_l=60,
                margin_r=60,
                margin_v=26,
            ),
            "EN": AssStyleSpec(
                name="EN",
                fontname="Helvetica Neue",
                fontsize=34,
                primary_colour="&H00EAE4E0",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=1.8,
                shadow=0.8,
                alignment=2,
                margin_l=60,
                margin_r=60,
                margin_v=26,
            ),
            "TopZH": AssStyleSpec(
                name="TopZH",
                fontname="PingFang SC",
                fontsize=50,
                primary_colour="&H00FFFFFF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=1.8,
                shadow=0.8,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=24,
            ),
            "TopEN": AssStyleSpec(
                name="TopEN",
                fontname="Helvetica Neue",
                fontsize=34,
                primary_colour="&H00EAE4E0",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=1.8,
                shadow=0.8,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=24,
            ),
            "TopSign": AssStyleSpec(
                name="TopSign",
                fontname="PingFang SC",
                fontsize=40,
                primary_colour="&H00EAE4E0",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=1.8,
                shadow=0.8,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=20,
            ),
        },
    )

    large = StylePreset(
        name="large",
        description="High-legibility large typography for TV and living room viewing.",
        styles={
            "ZH": AssStyleSpec(
                name="ZH",
                fontname="PingFang SC",
                fontsize=68,
                primary_colour="&H00FFFFFF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.6,
                shadow=1.4,
                alignment=2,
                margin_l=60,
                margin_r=60,
                margin_v=36,
            ),
            "EN": AssStyleSpec(
                name="EN",
                fontname="Helvetica Neue",
                fontsize=44,
                primary_colour="&H00CCF2FF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.4,
                shadow=1.2,
                alignment=2,
                margin_l=60,
                margin_r=60,
                margin_v=36,
            ),
            "TopZH": AssStyleSpec(
                name="TopZH",
                fontname="PingFang SC",
                fontsize=68,
                primary_colour="&H00FFFFFF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.6,
                shadow=1.4,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=32,
            ),
            "TopEN": AssStyleSpec(
                name="TopEN",
                fontname="Helvetica Neue",
                fontsize=44,
                primary_colour="&H00CCF2FF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.4,
                shadow=1.2,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=32,
            ),
            "TopSign": AssStyleSpec(
                name="TopSign",
                fontname="PingFang SC",
                fontsize=52,
                primary_colour="&H00D8F0FF",
                outline_colour="&H00000000",
                back_colour="&H80000000",
                outline=2.4,
                shadow=1.2,
                alignment=8,
                margin_l=60,
                margin_r=60,
                margin_v=28,
            ),
        },
    )

    return {p.name: p for p in (cinema, netflix, minimal, large)}


STYLE_PRESETS: Dict[str, StylePreset] = _build_presets()


def get_preset(name: str) -> StylePreset:
    """Return a StylePreset by name, raising ValueError if unknown."""
    key = name.lower()
    if key not in STYLE_PRESETS:
        valid = ", ".join(sorted(STYLE_PRESETS))
        raise ValueError(f"Unknown preset {name!r}. Available presets: {valid}")
    return STYLE_PRESETS[key]
