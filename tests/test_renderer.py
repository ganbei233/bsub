"""Tests for ASS and SRT renderers."""

import unittest

from bsub.models import BilingualCue, get_preset
from bsub.renderer import format_ass_time, render_ass, render_srt


class RendererTests(unittest.TestCase):
    def test_ass_timestamp_carry(self) -> None:
        # 1996ms rounds to 200cs -> 0:00:02.00 (never 0:00:01.100)
        self.assertEqual(format_ass_time(1996), "0:00:02.00")
        self.assertEqual(format_ass_time(59996), "0:01:00.00")

    def test_render_ass_styles_tags_and_layers(self) -> None:
        cues = [
            BilingualCue(2166, 4915, zh="你好", en="<i>Hello</i>", layer="dialogue"),
            BilingualCue(61833, 66041, zh="（佐治亚州）", layer="top_sign"),
            BilingualCue(1581916, 1583915, zh="莫顿先生？", en="Mr. Morton?", layer="top_dialogue"),
        ]
        ass = render_ass(cues, preset=get_preset("cinema"), order="zh-en")
        self.assertIn("Style: ZH,", ass)
        self.assertIn("Style: TopSign,", ass)
        self.assertIn("Dialogue: 0,0:00:02.17,0:00:04.92,ZH,,0,0,0,,你好\\N{\\rEN}{\\i1}Hello{\\i0}", ass)
        self.assertIn("Dialogue: 1,0:01:01.83,0:01:06.04,TopSign,,0,0,0,,（佐治亚州）", ass)
        self.assertIn("Dialogue: 0,0:26:21.92,0:26:23.92,TopZH,,0,0,0,,莫顿先生？\\N{\\rTopEN}Mr. Morton?", ass)

    def test_render_srt_order_and_an8(self) -> None:
        cues = [
            BilingualCue(1000, 2000, zh="你好", en="Hello", layer="dialogue"),
            BilingualCue(3000, 4000, zh="（字幕）", layer="top_sign"),
        ]
        srt = render_srt(cues, order="en-zh")
        self.assertIn("1\n00:00:01,000 --> 00:00:02,000\nHello\n你好", srt)
        self.assertIn("2\n00:00:03,000 --> 00:00:04,000\n{\\an8}（字幕）", srt)


if __name__ == "__main__":
    unittest.main()
