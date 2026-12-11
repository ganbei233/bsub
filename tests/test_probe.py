"""Tests for ffprobe stream parsing and smart track selection."""

import json
import unittest

from bsub.probe import parse_ffprobe_streams, select_tracks


class ProbeTests(unittest.TestCase):
    def _sample_tracks(self):
        payload = {
            "streams": [
                {
                    "index": 2,
                    "codec_type": "subtitle",
                    "codec_name": "subrip",
                    "tags": {"language": "eng", "NUMBER_OF_FRAMES": "873"},
                    "disposition": {"default": 0, "original": 1},
                },
                {
                    "index": 3,
                    "codec_type": "subtitle",
                    "codec_name": "subrip",
                    "tags": {"language": "eng", "title": "SDH", "NUMBER_OF_FRAMES": "979"},
                    "disposition": {"hearing_impaired": 1},
                },
                {
                    "index": 4,
                    "codec_type": "subtitle",
                    "codec_name": "hdmv_pgs_subtitle",
                    "tags": {"language": "chi", "title": "Simplified PGS"},
                    "disposition": {},
                },
                {
                    "index": 38,
                    "codec_type": "subtitle",
                    "codec_name": "subrip",
                    "tags": {"language": "chi", "title": "Simplified", "NUMBER_OF_FRAMES": "674"},
                    "disposition": {},
                },
                {
                    "index": 39,
                    "codec_type": "subtitle",
                    "codec_name": "subrip",
                    "tags": {"language": "chi", "title": "Traditional", "NUMBER_OF_FRAMES": "669"},
                    "disposition": {},
                },
            ]
        }
        return parse_ffprobe_streams(json.dumps(payload))

    def test_auto_select_simp_and_non_sdh(self) -> None:
        tracks = self._sample_tracks()
        zh, en = select_tracks(tracks, zh_variant="simp", prefer_sdh=False)
        self.assertIsNotNone(zh)
        self.assertIsNotNone(en)
        self.assertEqual(zh.stream_index, 38)
        self.assertEqual(en.stream_index, 2)

    def test_auto_select_trad_and_sdh(self) -> None:
        tracks = self._sample_tracks()
        zh, en = select_tracks(tracks, zh_variant="trad", prefer_sdh=True)
        self.assertEqual(zh.stream_index, 39)
        self.assertEqual(en.stream_index, 3)

    def test_reject_bitmap_override(self) -> None:
        tracks = self._sample_tracks()
        with self.assertRaises(ValueError):
            select_tracks(tracks, zh_track=4)


if __name__ == "__main__":
    unittest.main()
