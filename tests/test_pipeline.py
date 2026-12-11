"""End-to-end tests for the merge pipeline and quality checker."""

import tempfile
import unittest
from pathlib import Path

from bsub.checker import check_file
from bsub.pipeline import process_merge


class PipelineTests(unittest.TestCase):
    def test_merge_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            zh_srt = tmp_dir / "zh.srt"
            en_srt = tmp_dir / "en.srt"
            zh_srt.write_text(
                "1\n00:00:01,050 --> 00:00:03,000\n你好世界\n\n"
                "2\n00:00:05,000 --> 00:00:07,000\n{\\an8}（东京 2026）\n",
                encoding="utf-8",
            )
            en_srt.write_text(
                "1\n00:00:01,000 --> 00:00:03,100\n<i>Hello world</i>\n",
                encoding="utf-8",
            )
            out_base = tmp_dir / "movie.zh-en"
            res = process_merge(zh_srt, en_srt, out_base)
            self.assertTrue(res.check_report["ok"])
            self.assertEqual(len(res.outputs), 2)

            for path in res.outputs:
                self.assertTrue(path.exists())
                rep = check_file(path)
                self.assertTrue(rep["ok"], f"Failed check for {path}: {rep}")
                self.assertEqual(rep["invalid_durations"], [])
                self.assertEqual(rep["same_layer_overlaps"], [])


if __name__ == "__main__":
    unittest.main()
