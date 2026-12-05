import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from src.traffic_sign_demo.recognition_history import (
    RecognitionHistoryStore,
    RecognitionHistoryTracker,
    video_fingerprint,
)
from src.traffic_sign_demo.vision import ClassifiedDetection, DisplayFrame


def detection(
    bbox=(10.0, 10.0, 40.0, 40.0),
    *,
    class_id=13,
    yolo_confidence=0.91,
    cnn_confidence=0.87,
):
    return ClassifiedDetection(
        bbox=bbox,
        yolo_class_id=0,
        yolo_class_name="traffic_sign",
        yolo_confidence=yolo_confidence,
        cnn_class_id=class_id,
        cnn_class_name="yield",
        cnn_score=cnn_confidence,
    )


class RecognitionHistoryStoreTests(unittest.TestCase):
    def test_track_records_merge_but_distinct_same_class_signs_remain_separate(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            video = root / "road.mp4"
            video.write_bytes(b"same video content")
            store = RecognitionHistoryStore(root / "history")
            session = store.start_session(video)

            store.record_detection(session.session_id, detection(), 10, 333.0, 4, 0)
            store.record_detection(
                session.session_id,
                detection((11.0, 10.0, 41.0, 40.0), cnn_confidence=0.95),
                11,
                366.0,
                4,
                0,
            )
            store.record_detection(
                session.session_id,
                detection((100.0, 10.0, 130.0, 40.0)),
                11,
                366.0,
                5,
                1,
            )

            entries = store.list_entries(session.session_id)
            self.assertEqual(len(entries), 2)
            first = next(entry for entry in entries if entry.track_id == 4)
            self.assertEqual((first.first_frame_index, first.last_frame_index), (10, 11))
            self.assertEqual(first.representative_frame_index, 11)
            self.assertEqual(first.bbox, (11.0, 10.0, 41.0, 40.0))
            self.assertEqual(first.class_name_vi, "Nhường đường")
            self.assertEqual(first.first_seen_timestamp_ms, 333.0)
            self.assertEqual(first.last_seen_timestamp_ms, 366.0)
            self.assertEqual(next(entry for entry in entries if entry.track_id == 5).class_id, 13)

            reopened = RecognitionHistoryStore(root / "history")
            self.assertEqual(len(reopened.list_entries(session.session_id)), 2)

    def test_invalid_or_unmapped_detection_is_not_saved(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            video = root / "road.mp4"
            video.write_bytes(b"video")
            store = RecognitionHistoryStore(root / "history")
            session = store.start_session(video)
            store.record_detection(session.session_id, detection(class_id=999), 1, 10, 1, 0)
            store.record_detection(
                session.session_id, detection(yolo_confidence=1.5), 2, 20, 2, 0
            )
            store.record_detection(
                session.session_id, detection(bbox=(1, 2, 1, 2)), 3, 30, 3, 0
            )
            self.assertEqual(store.list_entries(session.session_id), ())

    def test_fingerprint_matches_copied_video_and_rejects_changed_content(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            original = root / "source.mp4"
            copied = root / "moved.mp4"
            original.write_bytes(b"complete-video-content")
            shutil.copyfile(original, copied)
            self.assertEqual(video_fingerprint(original), video_fingerprint(copied))
            copied.write_bytes(b"complete-video-changed")
            self.assertNotEqual(video_fingerprint(original), video_fingerprint(copied))

    def test_history_tracker_gives_same_class_signs_separate_stable_ids(self):
        tracker = RecognitionHistoryTracker()
        frame_image = np.zeros((80, 180, 3), dtype=np.uint8)
        frame_image[15:50, 15:50] = 255
        frame_image[15:50, 110:145] = 255
        first_frame = DisplayFrame(1, 0, 0.0, 180, 80, frame_image)
        detections = (
            detection((15, 15, 50, 50)),
            detection((110, 15, 145, 50)),
        )

        first = tracker.observe(first_frame, detections)
        second_image = frame_image.copy()
        second_image[:, :-2] = frame_image[:, 2:]
        second_frame = DisplayFrame(1, 1, 33.3, 180, 80, second_image)
        second = tracker.observe(
            second_frame,
            (
                detection((13, 15, 48, 50)),
                detection((108, 15, 143, 50)),
            ),
        )

        first_ids = [track_id for _index, _detection, track_id in first]
        second_ids = [track_id for _index, _detection, track_id in second]
        self.assertEqual(len(set(first_ids)), 2)
        self.assertEqual(second_ids, first_ids)


if __name__ == "__main__":
    unittest.main()
