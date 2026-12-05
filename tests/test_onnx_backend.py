import unittest

import numpy as np

from src.traffic_sign_demo.onnx_backend import detect_signs


class OnnxDetectorTests(unittest.TestCase):
    def test_float_nms_discards_one_overlapping_proposal_and_preserves_two_signs(self):
        # The first two boxes overlap by 54.6% in floating-point coordinates.
        predictions = np.array([
            [12.0, 12.0, 3.0, 4.0, 0.9],
            [12.88, 12.0, 3.0, 4.0, 0.7],
            [24.0, 22.0, 3.0, 4.0, 0.8],
            [30.0, 40.0, 3.0, 4.0, 0.25],
        ], dtype=np.float32)
        detections = detect_signs(
            lambda _: predictions.T[None], np.zeros((64, 64, 3), np.uint8), 64, 0.25,
        )
        self.assertEqual(len(detections), 2)
        self.assertEqual(detections[0]["bbox"], [10.5, 10.0, 13.5, 14.0])
        self.assertEqual(detections[1]["bbox"], [22.5, 20.0, 25.5, 24.0])
