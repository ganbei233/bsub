# bsub

Zero-dependency (Python 3.10+ stdlib + `ffmpeg`/`ffprobe`) CLI tool for building clean, well-aligned bilingual Chinese-English subtitles (`.ass` and `.srt`).

## Features

- **Smart Track Selection (`inspect` / `auto`)**: Probes MKV/MP4 containers, ignores bitmap tracks (PGS/VobSub), selects Simplified or Traditional Chinese and non-SDH English automatically, and extracts both in a single `ffmpeg` pass.
- **Timeline Harmonization & Sliver Cleanup**: Snaps frame-boundary jitter on 1-to-1 cue pairs and cross-track overlaps, partitions split cues cleanly, absorbs micro-slivers (`<150ms`), and reflows short wrapped lines while preserving speaker dashes (`- `) and lyrics (`♪`).
- **Top Sign & Top Dialogue Separation**: Distinguishes top-aligned on-screen captions (`{\an8}（...）`) into an independent `TopSign` layer (`Layer=1`) while keeping top-positioned spoken dialogue paired in `TopZH`/`TopEN`.
- **Styled ASS Presets**: Includes `cinema` (default), `netflix`, `minimal`, and `large`.
- **1:1 Parallel LLM Translation (`translate` / `--force-translate`)**: Uses the English subtitle timeline as the exact 1:1 anchor and translates via DeepSeek V4 Flash (`deepseek-flash`), Gemini, or OpenAI-compatible APIs with a Two-Pass architecture (Pass 1 global synopsis + character glossary extraction, Pass 2 parallel bidirectional sliding context `+/-15` cues, pause-aware chunking, and atomic JSON resume cache).

## Installation

```bash
python3 -m pip install --no-build-isolation --no-deps -e .
```

## Quickstart

```bash
# Inspect subtitle streams in a video
bsub inspect "/path/to/video.mkv"

# Extract, align, and write .zh-en.ass and .zh-en.srt sidecars
bsub auto "/path/to/video.mkv"

# Merge two external subtitle files with optional offset (ms)
bsub merge zh.srt en.srt -o movie.zh-en --zh-offset 200

# Translate an English subtitle or MKV English track 1:1 with DeepSeek V4 Flash
DEEPSEEK_API_KEY=... bsub translate "/path/to/video.mkv" --provider deepseek --workers 12 --context-window 15 --context "Carrie (2026) S01E02"

# Or force 1:1 EN-based translation during `auto` even if an embedded Chinese track exists
DEEPSEEK_API_KEY=... bsub auto "/path/to/video.mkv" --force-translate --provider deepseek

# Validate an output subtitle file
bsub check movie.zh-en.ass
```

## Style Presets

- `cinema` (default): Crisp white `PingFang SC` (58pt) + soft cream `Helvetica Neue` (38pt), balanced outline and shadow.
- `netflix`: Pure white + light gray, bold outline, no drop shadow.
- `minimal`: Compact sizing for laptop/desktop viewing.
- `large`: Oversized typography for TV / living room viewing.

## Environment Variables (for `translate` / `--translate` / `--force-translate`)

- `DEEPSEEK_API_KEY` + optional `DEEPSEEK_BASE_URL` (default: `https://api.deepseek.com`, default model: `deepseek-flash`)
- `GEMINI_API_KEY` or `GOOGLE_API_KEY` (default model: `gemini-2.5-flash`)
- `OPENAI_API_KEY` + optional `OPENAI_BASE_URL` (default model: `gpt-4o-mini`)

## mpv Plugin (`bsub_panel.lua`)

Watch-while-translating plugin for mpv with a mouse- and keyboard-driven control panel:

- **Progressive Translation (`Ctrl+t`)**: Prioritizes the current playback position, extracts episode synopsis/glossary in parallel, and live-reloads subtitles batch-by-batch with local JSON caching.
- **Interactive Control Panel (`Ctrl+b`)**: Switch source subtitle tracks via dropdown, enter your DeepSeek API key, and customize Chinese and English subtitle tracks independently (visibility, font, size, color, percentage vertical position, outline). Settings persist automatically to `bsub_panel.conf`.

### Install into mpv

```bash
mkdir -p ~/.config/mpv/scripts ~/.config/mpv/script-opts
cp mpv/bsub_panel.lua ~/.config/mpv/scripts/
cp mpv/bsub_panel.conf ~/.config/mpv/script-opts/
```

> If `bsub` is installed inside a conda/virtualenv that is not on mpv's `PATH`, set `bsub_bin=/full/path/to/bsub` in `~/.config/mpv/script-opts/bsub_panel.conf`.

### Optional 译 button on the bottom bar

With mpv's built-in on-screen controller (OSC) and the default `bottombar` layout, click **译** above the fullscreen button to open the same panel as **Ctrl+b**. Opening the panel does not start translation.

1. Open the `script-opts` folder containing `bsub_panel.conf`. The usual location is `%APPDATA%\mpv\script-opts` on Windows or `~/.config/mpv/script-opts` on macOS and Linux.
2. Copy [mpv/osc.conf](mpv/osc.conf) into that folder. If you already have an `osc.conf`, append the two `custom_button_` lines instead of replacing the file. If button 1 is taken, use the next consecutive number in both lines.
3. Restart mpv and move the pointer to the bottom of the video.

This button requires [OSC custom button support](https://mpv.io/manual/master/#custom-buttons). **Ctrl+b** also works with older OSC versions and third-party controllers.
