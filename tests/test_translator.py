"""Tests for two-pass parallel LLM translator, chunking, glossary, and cache."""

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from bsub.models import SubtitleCue
from bsub.translator import (
    DeepSeekTranslator,
    _build_chunks,
    _filter_glossary,
    build_translator,
    translate_cues,
)


class _FakeParallelTranslator:
    def __init__(self, fail_first_batch_once: bool = False) -> None:
        self.lock = threading.Lock()
        self.guide_calls = 0
        self.batch_calls = 0
        self.seen_contexts = []
        self.seen_glossaries = []
        self.fail_first_batch_once = fail_first_batch_once
        self._failed_once = False

    def extract_episode_guide(self, script_lines, user_context=""):
        with self.lock:
            self.guide_calls += 1
        return {
            "synopsis": "嘉莉转入新高中后面对霸凌与超能力觉醒。",
            "glossary": {"Carrie": "嘉莉", "Sue": "苏", "Morton": "莫顿"},
            "style_notes": "自然口语化，同学间用你我称呼。",
        }

    def translate_batch(
        self,
        items,
        context_before,
        context_after,
        show_context,
        glossary,
        style_notes="",
    ):
        with self.lock:
            self.batch_calls += 1
            self.seen_contexts.append((list(context_before), list(context_after), show_context))
            self.seen_glossaries.append(dict(glossary or {}))
            should_fail = self.fail_first_batch_once and not self._failed_once and len(items) > 1
            if should_fail:
                self._failed_once = True
        if should_fail:
            # Simulate missing one ID on first attempt to verify retry/split recovery
            return {int(it["id"]): f"译_{it['id']}" for it in items[:-1]}
        return {int(it["id"]): f"译_{it['id']}_{it['en']}" for it in items}


class TranslatorTests(unittest.TestCase):
    def test_build_translator_deepseek(self) -> None:
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test-dummy"}, clear=True):
            tr = build_translator("auto")
            self.assertIsInstance(tr, DeepSeekTranslator)
            self.assertEqual(tr.base_url, "https://api.deepseek.com")
            self.assertEqual(tr.model, "deepseek-flash")

    def test_pause_aware_chunking(self) -> None:
        cues = []
        t = 0
        for i in range(40):
            gap = 3000 if i == 22 else 80
            if i > 0:
                t += gap
            text = "Done." if i == 21 else "Continuing,"
            cues.append(SubtitleCue(t, t + 1000, text))
            t += 1000
        chunks = _build_chunks(cues, batch_size=25)
        self.assertEqual(chunks[0], (0, 22))
        self.assertEqual(chunks[1], (22, 40))

    def test_filter_glossary_threshold(self) -> None:
        small = {f"Term{i}": f"词{i}" for i in range(10)}
        self.assertEqual(_filter_glossary(small, "unrelated"), small)

        large = {f"Term{i}": f"词{i}" for i in range(50)}
        large["Carrie White"] = "嘉莉·怀特"
        filtered = _filter_glossary(large, "Hello Carrie White!")
        self.assertEqual(filtered, {"Carrie White": "嘉莉·怀特"})

    def test_two_pass_parallel_bidirectional_context_and_cache(self) -> None:
        cues = [
            SubtitleCue(i * 2000, i * 2000 + 1500, f"Line {i} Carrie")
            for i in range(30)
        ]
        fake = _FakeParallelTranslator(fail_first_batch_once=True)
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            zh = translate_cues(
                cues,
                translator=fake,
                batch_size=10,
                context_window=15,
                workers=4,
                context="Carrie S01E02",
                glossary={"Carrie": "卡丽"},  # User glossary should override Pass 0
                cache_path=cache_path,
            )
            self.assertEqual(len(zh), 30)
            self.assertEqual(fake.guide_calls, 1)
            self.assertGreaterEqual(fake.batch_calls, 3)

            # Verify user glossary override reached workers
            for g in fake.seen_glossaries:
                self.assertEqual(g.get("Carrie"), "卡丽")
                self.assertEqual(g.get("Sue"), "苏")

            # Verify bidirectional context windows were passed
            has_before = any(len(b) > 0 for b, _, _ in fake.seen_contexts)
            has_after = any(len(a) > 0 for _, a, _ in fake.seen_contexts)
            self.assertTrue(has_before)
            self.assertTrue(has_after)
            self.assertTrue(all("Carrie S01E02" in sc for _, _, sc in fake.seen_contexts))

            # Second run with same cache must make 0 API calls
            prev_guide = fake.guide_calls
            prev_batch = fake.batch_calls
            zh2 = translate_cues(
                cues,
                translator=fake,
                batch_size=10,
                context_window=15,
                workers=4,
                cache_path=cache_path,
            )
            self.assertEqual(len(zh2), 30)
            self.assertEqual(fake.guide_calls, prev_guide)
            self.assertEqual(fake.batch_calls, prev_batch)


if __name__ == "__main__":
    unittest.main()
