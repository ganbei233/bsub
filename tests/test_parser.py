"""Tests for subtitle parsers (SRT, VTT, ASS)."""

import unittest

from bsub.parser import parse_subtitle


class ParserTests(unittest.TestCase):
    def test_srt_bom_crlf_and_an8_sign_vs_dialogue(self) -> None:
        srt = (
            "\ufeff1\r\n"
            "00:00:02,208 --> 00:00:04,833\r\n"
            "嘿 我们不会伤害你们\r\n\r\n"
            "2\r\n"
            "00:01:01,833 --> 00:01:06,041\r\n"
            "{\\an8}（佐治亚州 1982年）\r\n\r\n"
            "3\r\n"
            "00:26:22,291 --> 00:26:23,915\r\n"
            "{\\an8}莫顿先生？\r\n"
        )
        cues = parse_subtitle(srt, fmt="srt")
        self.assertEqual(len(cues), 3)
        self.assertIsNone(cues[0].alignment)
        self.assertFalse(cues[0].is_sign)

        self.assertEqual(cues[1].alignment, 8)
        self.assertTrue(cues[1].is_sign)
        self.assertEqual(cues[1].text, "（佐治亚州 1982年）")

        self.assertEqual(cues[2].alignment, 8)
        self.assertFalse(cues[2].is_sign)
        self.assertEqual(cues[2].text, "莫顿先生？")

    def test_vtt_parsing_and_offset(self) -> None:
        vtt = (
            "WEBVTT\n\n"
            "NOTE comment\n\n"
            "00:01.000 --> 00:03.500 align:start\n"
            "<v Sue>Hello <i>Carrie</i>\n"
        )
        cues = parse_subtitle(vtt, fmt="vtt", offset_ms=500)
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].start_ms, 1500)
        self.assertEqual(cues[0].end_ms, 4000)
        self.assertEqual(cues[0].text, "Hello <i>Carrie</i>")

    def test_ass_parsing(self) -> None:
        ass = (
            "[Script Info]\nTitle: Test\n\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:05.00,0:00:07.50,TopZH,,0,0,0,,{\\i1}你好{\\i0}\\N世界\n"
        )
        cues = parse_subtitle(ass, fmt="ass")
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].start_ms, 5000)
        self.assertEqual(cues[0].end_ms, 7500)
        self.assertEqual(cues[0].alignment, 8)
        self.assertEqual(cues[0].text, "<i>你好</i>\n世界")


if __name__ == "__main__":
    unittest.main()
