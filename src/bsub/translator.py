"""Two-pass parallel LLM subtitle translator (DeepSeek, OpenAI-compatible & Gemini)."""

from __future__ import annotations

import concurrent.futures
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple

from bsub.models import SubtitleCue

_HTML_TAG_RE = re.compile(r"<[^>]+>")


class SubtitleTranslator(Protocol):
    def extract_episode_guide(
        self,
        script_lines: List[str],
        user_context: str = "",
    ) -> Dict[str, Any]:
        ...

    def translate_batch(
        self,
        items: List[Dict[str, object]],
        context_before: List[str],
        context_after: List[str],
        show_context: str,
        glossary: Optional[Dict[str, str]],
        style_notes: str = "",
    ) -> Dict[int, str]:
        ...


def _strip_code_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _extract_json_object(raw: str) -> Dict[str, Any]:
    cleaned = _strip_code_fences(raw)
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{[\s\S]*\}", cleaned)
    if match:
        data = json.loads(match.group(0))
        if isinstance(data, dict):
            return data
    raise ValueError(f"Could not parse JSON object from model response: {raw[:200]!r}")


def _extract_json_array(raw: str) -> List[Dict[str, object]]:
    cleaned = _strip_code_fences(raw)
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            for key in ("items", "translations", "subtitles", "lines", "data"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
            else:
                for val in data.values():
                    if isinstance(val, list):
                        data = val
                        break
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r"\[[\s\S]*\]", cleaned)
    if match:
        data = json.loads(match.group(0))
        if isinstance(data, list):
            return data
    raise ValueError(f"Could not parse JSON array from model response: {raw[:200]!r}")


def _build_guide_prompt(script_lines: List[str], user_context: str = "") -> str:
    parts = [
        "Analyze the following film/TV subtitle transcript and produce a compact localization guide in JSON for a Chinese subtitle translation team.",
        "Return a single JSON object with EXACT keys:",
        '  "synopsis": string (3-4 sentences in Simplified Chinese summarizing the plot, genre, emotional tone, and setting),',
        '  "glossary": object mapping important character names, nicknames, places, organizations, and recurring terms to natural, consistent Simplified Chinese translations,',
        '  "style_notes": string (concise Simplified Chinese notes on character relationships, who uses 你 vs 您, formality/slang/profanity level, humor/sarcasm, and dialogue cadence).',
    ]
    if user_context:
        parts.append(f"Show / Film Context: {user_context}")
    parts.append("Transcript:")
    parts.extend(script_lines)
    return "\n".join(parts)


def _build_translation_prompt(
    items: List[Dict[str, object]],
    context_before: List[str],
    context_after: List[str],
    show_context: str,
    glossary: Optional[Dict[str, str]],
    style_notes: str = "",
) -> str:
    parts = [
        "You are a seasoned Chinese film/TV subtitle translator (资深影视字幕译者). Translate each cue in ACTIVE_CHUNK from the source language into natural, idiomatic, spoken Simplified Chinese.",
        "",
        "CRITICAL RULES:",
        '1. STRICT 1:1 ID MATCH: Return ONLY a JSON object {"items": [{"id": <int>, "zh": "<str>"}, ...]} containing the EXACT same integer IDs as ACTIVE_CHUNK. Never merge, skip, split, or reorder IDs.',
        "2. NATURAL SPOKEN CHINESE (去翻译腔): Write how real Chinese speakers actually talk in this scene—vivid, concise, emotionally accurate, and matching each speaker's personality and relationship (intimate, sarcastic, tense, formal, street slang, etc.). Avoid stiff word-for-word literal translations (e.g., avoid awkward '哦天哪', '我发誓', '这是一个好主意', '你没事吧' when more natural spoken phrasing fits). Reorder English clauses naturally where helpful.",
        "3. FULL CONTEXT & SPLIT SENTENCES: Study SHOW_CONTEXT, STYLE_NOTES, CONTEXT_BEFORE, and CONTEXT_AFTER carefully to infer speaker identity, tone, hidden meaning, sarcasm, and sentences split across cues. For a sentence split across consecutive cues, translate ONLY the part matching that cue's words so consecutive cues read seamlessly together.",
        "4. SUBTITLE BREVITY: Keep lines punchy and easy to read on screen (aim for <= 20 Chinese characters per line). Omit trailing periods '。' and unnecessary commas. Preserve '<i>...</i>' tags only when appropriate for inner thoughts/narration/emphasis.",
        "5. DUAL-SPEAKER CUES: If a cue has multiple speaker lines starting with '- ', preserve the exact multi-line '- ' structure separated by '\\n'.",
        "6. LYRICS & MUSIC: If a cue contains '♪' with lyrics, translate naturally/poetically while keeping '♪'. If a cue is purely music symbols like '♪ ♪' with no words, return '♪ ♪'.",
    ]
    if show_context:
        parts.append(f"\nSHOW_CONTEXT:\n{show_context}")
    if style_notes:
        parts.append(f"\nSTYLE_NOTES:\n{style_notes}")
    if glossary:
        gloss_json = json.dumps(glossary, ensure_ascii=False)
        parts.append(f"\nGLOSSARY (adhere strictly):\n{gloss_json}")
    if context_before:
        parts.append("\nCONTEXT_BEFORE (read-only preceding cues, DO NOT translate or include in output):")
        for line in context_before:
            parts.append(f"  {line}")
    parts.append("\nACTIVE_CHUNK (translate EVERY item 1:1):")
    parts.append(json.dumps(items, ensure_ascii=False))
    if context_after:
        parts.append("\nCONTEXT_AFTER (read-only upcoming cues, DO NOT translate or include in output):")
        for line in context_after:
            parts.append(f"  {line}")
    return "\n".join(parts)


class OpenAICompatibleTranslator:
    """Translator using any OpenAI-compatible /chat/completions endpoint."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: str = "gpt-4o-mini",
        timeout_sec: int = 90,
        use_json_mode: bool = True,
    ) -> None:
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        if not self.api_key:
            raise RuntimeError("Missing OPENAI_API_KEY environment variable.")
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.model = model
        self.timeout_sec = timeout_sec
        self.use_json_mode = use_json_mode
        self._json_mode_lock = threading.Lock()

    def _chat(self, system_prompt: str, user_prompt: str) -> str:
        with self._json_mode_lock:
            json_mode = self.use_json_mode

        payload_dict: Dict[str, Any] = {
            "model": self.model,
            "temperature": 0.35,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload_dict["response_format"] = {"type": "json_object"}

        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload_dict).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            if exc.code == 400 and json_mode and "response_format" in err_body.lower():
                with self._json_mode_lock:
                    self.use_json_mode = False
                payload_dict.pop("response_format", None)
                retry_req = urllib.request.Request(
                    f"{self.base_url}/chat/completions",
                    data=json.dumps(payload_dict).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {self.api_key}",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(retry_req, timeout=self.timeout_sec) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            else:
                raise urllib.error.HTTPError(
                    exc.url, exc.code, f"{exc.reason}: {err_body[:300]}", exc.headers, None
                ) from exc

        return str(body["choices"][0]["message"]["content"])

    def extract_episode_guide(
        self,
        script_lines: List[str],
        user_context: str = "",
    ) -> Dict[str, Any]:
        prompt = _build_guide_prompt(script_lines, user_context=user_context)
        raw = self._chat(
            "You are an audiovisual localization director. Output valid JSON only.",
            prompt,
        )
        obj = _extract_json_object(raw)
        raw_glossary = obj.get("glossary")
        glossary: Dict[str, str] = {}
        if isinstance(raw_glossary, dict):
            glossary = {str(k).strip(): str(v).strip() for k, v in raw_glossary.items() if str(k).strip() and str(v).strip()}
        return {
            "synopsis": str(obj.get("synopsis", "")).strip(),
            "glossary": glossary,
            "style_notes": str(obj.get("style_notes", "")).strip(),
        }

    def translate_batch(
        self,
        items: List[Dict[str, object]],
        context_before: List[str],
        context_after: List[str],
        show_context: str,
        glossary: Optional[Dict[str, str]],
        style_notes: str = "",
    ) -> Dict[int, str]:
        prompt = _build_translation_prompt(
            items=items,
            context_before=context_before,
            context_after=context_after,
            show_context=show_context,
            glossary=glossary,
            style_notes=style_notes,
        )
        raw = self._chat(
            "You are a professional film/TV subtitle translator. Output valid JSON only.",
            prompt,
        )
        parsed = _extract_json_array(raw)
        return {
            int(obj["id"]): str(obj["zh"]).strip()
            for obj in parsed
            if isinstance(obj, dict) and "id" in obj and "zh" in obj
        }


class DeepSeekTranslator(OpenAICompatibleTranslator):
    """Translator using DeepSeek API (default: DeepSeek V4 Flash / deepseek-flash)."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: str = "deepseek-flash",
        timeout_sec: int = 90,
        use_json_mode: bool = True,
    ) -> None:
        resolved_key = api_key or os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("OPENAI_API_KEY", "")
        if not resolved_key:
            raise RuntimeError("Missing DEEPSEEK_API_KEY environment variable.")
        resolved_url = (base_url or os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")).rstrip("/")
        super().__init__(
            api_key=resolved_key,
            base_url=resolved_url,
            model=model,
            timeout_sec=timeout_sec,
            use_json_mode=use_json_mode,
        )


class GeminiTranslator:
    """Translator using the Gemini REST API."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "gemini-2.5-flash",
        timeout_sec: int = 90,
    ) -> None:
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
        if not self.api_key:
            raise RuntimeError("Missing GEMINI_API_KEY or GOOGLE_API_KEY environment variable.")
        self.model = model
        self.timeout_sec = timeout_sec

    def _generate_json(self, prompt: str) -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={self.api_key}"
        payload = json.dumps(
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return str(body["candidates"][0]["content"]["parts"][0]["text"])

    def extract_episode_guide(
        self,
        script_lines: List[str],
        user_context: str = "",
    ) -> Dict[str, Any]:
        raw = self._generate_json(_build_guide_prompt(script_lines, user_context=user_context))
        obj = _extract_json_object(raw)
        raw_glossary = obj.get("glossary")
        glossary: Dict[str, str] = {}
        if isinstance(raw_glossary, dict):
            glossary = {str(k).strip(): str(v).strip() for k, v in raw_glossary.items() if str(k).strip() and str(v).strip()}
        return {
            "synopsis": str(obj.get("synopsis", "")).strip(),
            "glossary": glossary,
            "style_notes": str(obj.get("style_notes", "")).strip(),
        }

    def translate_batch(
        self,
        items: List[Dict[str, object]],
        context_before: List[str],
        context_after: List[str],
        show_context: str,
        glossary: Optional[Dict[str, str]],
        style_notes: str = "",
    ) -> Dict[int, str]:
        prompt = _build_translation_prompt(
            items=items,
            context_before=context_before,
            context_after=context_after,
            show_context=show_context,
            glossary=glossary,
            style_notes=style_notes,
        )
        raw = self._generate_json(prompt)
        parsed = _extract_json_array(raw)
        return {
            int(obj["id"]): str(obj["zh"]).strip()
            for obj in parsed
            if isinstance(obj, dict) and "id" in obj and "zh" in obj
        }


def build_translator(provider: str = "auto", model: Optional[str] = None) -> SubtitleTranslator:
    """Instantiate a SubtitleTranslator from provider name or environment variables."""
    p = provider.lower()
    if p == "auto":
        if os.environ.get("DEEPSEEK_API_KEY"):
            p = "deepseek"
        elif os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
            p = "gemini"
        elif os.environ.get("OPENAI_API_KEY"):
            p = "openai"
        else:
            raise RuntimeError(
                "No LLM API key found. Set DEEPSEEK_API_KEY, GEMINI_API_KEY/GOOGLE_API_KEY, or OPENAI_API_KEY."
            )
    if p == "deepseek":
        return DeepSeekTranslator(model=model or "deepseek-flash")
    if p == "gemini":
        return GeminiTranslator(model=model or "gemini-2.5-flash")
    if p in ("openai", "openai-compatible"):
        return OpenAICompatibleTranslator(model=model or "gpt-4o-mini")
    raise ValueError(f"Unsupported translation provider: {provider!r}")


def _build_chunks(en_cues: List[SubtitleCue], batch_size: int = 25) -> List[Tuple[int, int]]:
    """Split cues into chunks near batch_size, preferring natural pause & sentence boundaries."""
    n = len(en_cues)
    if n == 0:
        return []
    bsize = max(1, batch_size)
    if n <= bsize:
        return [(0, n)]

    chunks: List[Tuple[int, int]] = []
    start = 0
    while start < n:
        remaining = n - start
        if remaining <= bsize + 4:
            chunks.append((start, n))
            break

        min_end = min(n, start + max(8, bsize - 5))
        max_end = min(n, start + bsize + 5)
        best_end = min(n, start + bsize)
        best_score = -10**9

        for k in range(min_end, max_end + 1):
            if k == n:
                score = 10000.0
            else:
                gap_ms = max(0, en_cues[k].start_ms - en_cues[k - 1].end_ms)
                score = float(min(gap_ms, 5000))
                prev_plain = _HTML_TAG_RE.sub("", en_cues[k - 1].text).strip()
                if prev_plain.endswith((".", "?", "!", '"', "”", "♪", ")")):
                    score += 800.0
                elif prev_plain.endswith((",", ";", "—", "-", "...")):
                    score -= 700.0
                score -= abs(k - (start + bsize)) * 35.0
            if score > best_score:
                best_score = score
                best_end = k

        chunks.append((start, best_end))
        start = best_end

    return chunks


def _filter_glossary(glossary: Optional[Dict[str, str]], combined_text: str) -> Optional[Dict[str, str]]:
    """Keep full glossary if compact (<=40 entries), else filter to terms appearing in chunk+context."""
    if not glossary:
        return None
    if len(glossary) <= 40:
        return glossary
    haystack = combined_text.lower()
    matched = {k: v for k, v in glossary.items() if k.lower() in haystack}
    if matched:
        return matched
    return dict(list(glossary.items())[:40])


def _sample_script_lines(en_cues: List[SubtitleCue], limit: int = 900) -> List[str]:
    lines = [" / ".join(ln.strip() for ln in c.text.splitlines() if ln.strip()) for c in en_cues]
    if len(lines) <= limit:
        return lines
    step = len(lines) / float(limit)
    return [lines[int(i * step)] for i in range(limit)]


def _translate_slice_with_retry(
    translator: SubtitleTranslator,
    items: List[Dict[str, object]],
    context_before: List[str],
    context_after: List[str],
    show_context: str,
    glossary: Optional[Dict[str, str]],
    style_notes: str = "",
    max_retries: int = 4,
) -> Dict[int, str]:
    expected_ids = {int(it["id"]) for it in items}
    last_err: Optional[Exception] = None

    for attempt in range(max_retries):
        try:
            result = translator.translate_batch(
                items=items,
                context_before=context_before,
                context_after=context_after,
                show_context=show_context,
                glossary=glossary,
                style_notes=style_notes,
            )
            missing = sorted(id_ for id_ in expected_ids if not result.get(id_, "").strip())
            if not missing:
                return {idx: result[idx].strip() for idx in expected_ids}
            raise ValueError(f"Missing or empty translated IDs: {missing}")
        except (urllib.error.URLError, ValueError, KeyError, TypeError, json.JSONDecodeError, TimeoutError) as exc:
            last_err = exc
            if attempt + 1 < max_retries:
                backoff = (1.5 * (2**attempt)) + random.uniform(0.0, 0.5)
                time.sleep(backoff)

    if len(items) > 1:
        mid = len(items) // 2
        left_items = items[:mid]
        right_items = items[mid:]

        left_after = [str(it["en"]) for it in right_items] + context_after
        if context_before or len(context_before) > 0:
            after_limit = max(len(context_after), len(context_before))
        else:
            after_limit = max(len(context_after), 15)
        left = _translate_slice_with_retry(
            translator,
            left_items,
            context_before,
            left_after[:after_limit] if len(context_after) > 0 or len(right_items) > 0 else [],
            show_context,
            glossary,
            style_notes,
            max_retries,
        )

        before_limit = max(len(context_before), len(context_after), 15)
        right_before = context_before + [str(it["en"]) for it in left_items]
        right = _translate_slice_with_retry(
            translator,
            right_items,
            right_before[-before_limit:] if (context_before or left_items) else [],
            context_after,
            show_context,
            glossary,
            style_notes,
            max_retries,
        )
        left.update(right)
        return left

    raise RuntimeError(f"Translation failed for cue {items[0]['id']}: {last_err}")


def _load_cache(cache_path: Optional[Path]) -> Tuple[Optional[Dict[str, Any]], Dict[int, str]]:
    if not cache_path or not cache_path.exists():
        return None, {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None, {}
    if not isinstance(raw, dict):
        return None, {}
    if "translations" in raw and isinstance(raw["translations"], dict):
        guide = raw.get("guide") if isinstance(raw.get("guide"), dict) else None
        trans = {int(k): str(v) for k, v in raw["translations"].items()}
        return guide, trans
    # Backward-compatible flat {"0": "..."} cache format
    trans = {}
    for k, v in raw.items():
        if str(k).isdigit():
            trans[int(k)] = str(v)
    return None, trans


def _write_cache_atomic(
    cache_path: Path,
    guide: Optional[Dict[str, Any]],
    translations: Dict[int, str],
) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "guide": guide,
        "translations": {str(k): v for k, v in sorted(translations.items())},
    }
    tmp_path = cache_path.with_name(f"{cache_path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, cache_path)


def translate_cues(
    en_cues: List[SubtitleCue],
    translator: SubtitleTranslator,
    batch_size: int = 25,
    context_window: int = 15,
    workers: int = 12,
    context: str = "",
    glossary: Optional[Dict[str, str]] = None,
    auto_glossary: bool = True,
    cache_path: Optional[Path] = None,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> List[SubtitleCue]:
    """Translate English SubtitleCues 1:1 into Chinese SubtitleCues via two-pass parallel LLM calls."""
    if not en_cues:
        return []

    guide, translated_map = _load_cache(cache_path)
    total = len(en_cues)

    # Pass 0: Global episode guide & glossary extraction
    if auto_glossary and guide is None and len(translated_map) < total:
        t_g0 = time.monotonic()
        if progress_cb:
            progress_cb(f"Pass 1/2: Extracting global synopsis & glossary from {total} cues...")
        try:
            script_lines = _sample_script_lines(en_cues)
            guide = translator.extract_episode_guide(script_lines, user_context=context)
            if cache_path:
                _write_cache_atomic(cache_path, guide, translated_map)
            if progress_cb:
                g_count = len(guide.get("glossary", {}))
                progress_cb(
                    f"Pass 1/2 done in {time.monotonic() - t_g0:.1f}s "
                    f"(extracted {g_count} glossary terms)"
                )
        except Exception as exc:
            guide = {"synopsis": "", "glossary": {}, "style_notes": ""}
            if progress_cb:
                progress_cb(f"Pass 1/2 skipped ({exc}); continuing with translation...")

    merged_glossary: Dict[str, str] = {}
    if isinstance(guide, dict) and isinstance(guide.get("glossary"), dict):
        merged_glossary.update({str(k): str(v) for k, v in guide["glossary"].items()})
    if glossary:
        merged_glossary.update(glossary)

    synopsis = str(guide.get("synopsis", "")).strip() if isinstance(guide, dict) else ""
    style_notes = str(guide.get("style_notes", "")).strip() if isinstance(guide, dict) else ""
    combined_context = " | ".join(part for part in (context.strip(), synopsis) if part)

    chunks = _build_chunks(en_cues, batch_size=batch_size)
    pending_jobs: List[Tuple[int, int, int, List[Dict[str, object]]]] = []
    for chunk_idx, (start, end) in enumerate(chunks):
        items = [
            {"id": i, "en": en_cues[i].text}
            for i in range(start, end)
            if i not in translated_map
        ]
        if items:
            pending_jobs.append((chunk_idx, start, end, items))

    if pending_jobs:
        t_p1 = time.monotonic()
        total_batches = len(pending_jobs)
        completed_batches = 0
        lock = threading.Lock()
        if progress_cb:
            progress_cb(
                f"Pass 2/2: Translating {sum(len(j[3]) for j in pending_jobs)} cues "
                f"across {total_batches} chunks with {max(1, workers)} parallel workers "
                f"(context +/-{context_window} cues)..."
            )

        def _run_job(job: Tuple[int, int, int, List[Dict[str, object]]]) -> Dict[int, str]:
            _, start, end, items = job
            ctx_before = (
                [en_cues[k].text for k in range(max(0, start - context_window), start)]
                if context_window > 0
                else []
            )
            ctx_after = (
                [en_cues[k].text for k in range(end, min(total, end + context_window))]
                if context_window > 0
                else []
            )
            chunk_text = "\n".join(ctx_before + [str(it["en"]) for it in items] + ctx_after)
            scoped_glossary = _filter_glossary(merged_glossary, chunk_text)
            res = _translate_slice_with_retry(
                translator=translator,
                items=items,
                context_before=ctx_before,
                context_after=ctx_after,
                show_context=combined_context,
                glossary=scoped_glossary,
                style_notes=style_notes,
            )
            with lock:
                nonlocal completed_batches
                translated_map.update(res)
                completed_batches += 1
                if cache_path:
                    _write_cache_atomic(cache_path, guide, translated_map)
                if progress_cb:
                    progress_cb(
                        f"  [{completed_batches}/{total_batches}] "
                        f"{len(translated_map)}/{total} cues translated ({time.monotonic() - t_p1:.1f}s)"
                    )
            return res

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
            futures = [executor.submit(_run_job, job) for job in pending_jobs]
            for fut in concurrent.futures.as_completed(futures):
                fut.result()

        if progress_cb:
            progress_cb(f"Pass 2/2 completed in {time.monotonic() - t_p1:.1f}s.")
    elif progress_cb:
        progress_cb(f"Loaded all {total}/{total} cues from translation cache.")

    zh_cues: List[SubtitleCue] = []
    for i, ec in enumerate(en_cues):
        zh_text = translated_map.get(i, "").strip()
        if not zh_text:
            raise RuntimeError(f"Missing translation for cue index {i} ({ec.text!r}).")
        zh_cues.append(
            SubtitleCue(
                start_ms=ec.start_ms,
                end_ms=ec.end_ms,
                text=zh_text,
                alignment=ec.alignment,
                is_sign=ec.is_sign,
            )
        )
    return zh_cues
