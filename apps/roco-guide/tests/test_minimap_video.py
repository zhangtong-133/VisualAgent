"""用本地短视频验证抽帧、隐私遮挡、手工标注入口和目录保护。"""

import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np

from visual_agent.capabilities.perception.models import BoundingBox
from visual_agent.capabilities.perception.sources import read_image
from roco_guide.cli import main
from roco_guide.minimap.benchmark import compare
from roco_guide.minimap.demo import REGION, write_demo
from roco_guide.minimap.video import extract


class VideoTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "视频 样本"
        self.root.mkdir()
        self.video = self.root / "原始.avi"
        self.output = self.root / "待标注"
        self.reference = self.root / "reference.png"
        self.box = BoundingBox(*REGION)

    def test_sampled_video_is_replayable_without_labels_and_keeps_only_the_selected_region(self):
        write_demo(self.root)
        writer = cv2.VideoWriter(str(self.video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (960, 540))
        if not writer.isOpened():
            self.skipTest("此 OpenCV 构建缺少 MJPEG 编码器")
        try:
            for index in range(5):
                writer.write(read_image(self.root / f"{index:03}.png"))
        finally:
            writer.release()
        with redirect_stdout(StringIO()) as output:
            code = main(["extract", "--video", str(self.video), "--reference", str(self.reference),
                         "--region", *map(str, REGION), "--output", str(self.output),
                         "--interval-ms", "200", "--seed", "210", "150"])
        self.assertEqual(code, 0)
        result = json.loads(output.getvalue())
        path = Path(result["manifest"])
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual([f["captured_ms"] for f in data["frames"]], [0, 200, 400])
        for frame in data["frames"]:
            self.assertNotIn("position", frame)
            pixels = read_image(self.output / frame["image"])
            self.assertEqual(pixels.shape, (540, 960, 3))
            x, y, w, h = REGION
            self.assertGreater(pixels[y:y+h, x:x+w].max(), 0)
            pixels[y:y+h, x:x+w] = 0
            self.assertFalse(pixels.any())
        trial = compare(path, details=True)["runs"][-1]
        self.assertGreater(len(trial["summary"]["fixes_by_detector"]), 0)
        self.assertIsNone(trial["summary"]["localization"]["coverage"])
        self.assertIsNone(trial["summary"]["wrong_hint_rate"])
        self.assertTrue(all(r["next_cell"] is None for r in trial["frames"]))
        with self.assertRaises(FileExistsError):
            extract(self.video, self.reference, self.output, self.box)

    def test_invalid_source_and_resolution_change_leave_no_partial_export(self):
        write_demo(self.root)
        with self.assertRaises(ValueError):
            extract(self.video, self.reference, self.output, self.box)
        self.video.write_bytes(b"fixture")
        with patch("roco_guide.minimap.video.cv2.VideoCapture") as factory:
            clip = factory.return_value
            clip.get.return_value = 10.0
            clip.read.side_effect = [(True, np.zeros(shape, np.uint8))
                                     for shape in ((540, 960, 3), (720, 1280, 3))]
            with self.assertRaisesRegex(ValueError, "分辨率发生变化"):
                extract(self.video, self.reference, self.output, self.box)
            clip.release.assert_called_once()
        self.assertFalse(self.output.exists())
