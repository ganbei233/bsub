"""Tests for bilingual alignment, jitter snapping, reflow, and sliver cleanup."""

import unittest

from bsub.aligner import align_bilingual, pair_exact_1to1
from bsub.models import AlignConfig, SubtitleCue


class AlignerTests(unittest.TestCase):
    def test_1to1_jitter_snapping(self) -> None:
        zh = [
            SubtitleCue(2208, 4833, "嘿 我们不会伤害你们"),
            SubtitleCue(5458, 6749, "你叫什么名字？"),
        ]
        en = [
            SubtitleCue(2166, 4915, "Hey, we're not gonna hurt you."),
            SubtitleCue(4916, 6708, "What's your name?"),
        ]
        cues, stats = align_bilingual(zh, en)
        self.assertEqual(len(cues), 2)
        self.assertEqual(stats.bilingual_cues, 2)
        self.assertEqual(stats.zh_only_cues, 0)
        self.assertEqual(stats.en_only_cues, 0)
        # Cue 1 spans 2166..4915; Cue 2 starts at 4916 (respecting Cue 1 end) and ends at 6749
        self.assertEqual((cues[0].start_ms, cues[0].end_ms), (2166, 4915))
        self.assertEqual((cues[1].start_ms, cues[1].end_ms), (4916, 6749))

    def test_1to2_and_2to2_staggered_cues(self) -> None:
        zh = [
            SubtitleCue(13333, 14332, "我是在家上学的"),
            SubtitleCue(14333, 15249, "我是说在今天之前"),
            SubtitleCue(15250, 17082, "我们为你爸爸的事感到非常遗憾"),
            SubtitleCue(17083, 18375, "嘿 当心！"),
        ]
        en = [
            SubtitleCue(13333, 15249, "I was schooled at home.\nTill today, I mean."),
            SubtitleCue(15250, 16207, "We're all just so sorry"),
            SubtitleCue(16208, 18582, "<i>- about your dad.</i>\n- Hey, watch out!"),
        ]
        cues, _ = align_bilingual(zh, en)
        # Every interval should have both zh and en (100% bilingual for these lines)
        self.assertTrue(all(c.zh and c.en for c in cues))
        # First EN line is reflowed onto 1 line
        self.assertNotIn("\n", cues[0].en)
        # Dual-speaker cue preserves newline and dashes
        self.assertIn("\n", cues[-1].en)

    def test_top_sign_vs_top_dialogue(self) -> None:
        zh = [
            SubtitleCue(61833, 66041, "（佐治亚州 1982年）", alignment=8, is_sign=True),
            SubtitleCue(1582291, 1583915, "莫顿先生？", alignment=8, is_sign=False),
        ]
        en = [
            SubtitleCue(1581916, 1583915, "Mr. Morton?"),
        ]
        cues, stats = align_bilingual(zh, en)
        self.assertEqual(stats.top_sign_cues, 1)
        self.assertEqual(stats.top_dialogue_cues, 1)
        sign = next(c for c in cues if c.layer == "top_sign")
        dlg = next(c for c in cues if c.layer == "top_dialogue")
        self.assertEqual(sign.zh, "（佐治亚州 1982年）")
        self.assertEqual(dlg.zh, "莫顿先生？")
        self.assertEqual(dlg.en, "Mr. Morton?")

    def test_sliver_absorption(self) -> None:
        # 100ms tail overhang on EN beyond 1to1 snap window
        zh = [SubtitleCue(1000, 3000, "你好")]
        en = [SubtitleCue(1000, 3100, "Hello")]
        cfg = AlignConfig(max_1to1_snap_ms=0, snap_ms=0, min_sliver_ms=150)
        cues, stats = align_bilingual(zh, en, config=cfg)
        self.assertEqual(len(cues), 1)
        self.assertEqual((cues[0].start_ms, cues[0].end_ms), (1000, 3100))
        self.assertEqual(stats.slivers_cleaned, 1)

    def test_pair_exact_1to1(self) -> None:
        en = [
            SubtitleCue(1000, 3200, "I was schooled at home.\nTill today, I mean."),
            SubtitleCue(3500, 5000, "- Be nice.\n- Why wouldn't I?"),
            SubtitleCue(6000, 8000, "♪ ♪"),
            SubtitleCue(9000, 10500, "Mr. Morton?", alignment=8),
        ]
        zh = [
            SubtitleCue(1000, 3200, "我之前一直在家上学\n直到今天"),
            SubtitleCue(3500, 5000, "- 对她好点\n- 我会的"),
            SubtitleCue(6000, 8000, "♪ ♪"),
            SubtitleCue(9000, 10500, "莫顿先生？", alignment=8),
        ]
        cues, stats = pair_exact_1to1(zh, en)
        self.assertEqual(len(cues), 4)
        self.assertEqual(stats.output_cues, 4)
        self.assertEqual(stats.bilingual_cues, 3)
        self.assertEqual(stats.en_only_cues, 1)
        self.assertEqual(stats.top_dialogue_cues, 1)
        self.assertEqual((cues[0].start_ms, cues[0].end_ms), (1000, 3200))
        self.assertNotIn("\n", cues[0].en)
        self.assertIn("\n", cues[1].zh)
        self.assertIn("\n", cues[1].en)
        self.assertEqual(cues[2].zh, "")
        self.assertEqual(cues[2].en, "♪ ♪")
        self.assertEqual(cues[3].layer, "top_dialogue")


if __name__ == "__main__":
    unittest.main()
