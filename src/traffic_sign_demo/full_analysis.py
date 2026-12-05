"""Per-segment accounting for lossless sequential video analysis."""

from dataclasses import asdict
import json
from pathlib import Path
from uuid import uuid4

from .vision import DisplayFrame, InferenceResult


class FullAnalysis:
    def __init__(self, directory: Path, video: str, start_frame: int) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"analysis-{uuid4().hex}.jsonl"
        self.stream = self.path.open("x", encoding="utf-8", newline="\n")
        self.frame: DisplayFrame | None = None
        self.result: InferenceResult | None = None
        self.submitted = False
        self.preview_while_paused = False
        self.decoded = self.sent = self.analyzed = self.displayed = 0
        self.yolo = self.cnn = self.interrupted = 0
        self.confirmed = self.withheld = 0
        try:
            self.write("begin", video=video, start_frame=start_frame)
        except OSError:
            self.stream.close()
            raise

    def write(self, status: str, **fields) -> None:
        self.stream.write(json.dumps(dict(status=status, **fields), ensure_ascii=False) + "\n")

    def accept(self, result: InferenceResult) -> None:
        yolo = result.yolo_detection_count
        self.write("analyzed", frame=result.frame_id, timestamp_ms=result.timestamp_ms,
                   generation=result.session_id, elapsed_ms=result.elapsed_ms,
                   yolo_count=yolo, detections=[asdict(d) for d in result.detections])
        self.result = result
        self.analyzed += 1
        self.yolo += yolo if yolo is not None else len(result.detections)
        self.cnn += len(result.detections)

    def finish(self, reason: str) -> None:
        try:
            if self.frame is not None and self.result is None:
                self.write("failed" if reason == "error" else "cancelled",
                           frame=self.frame.frame_id, timestamp_ms=self.frame.timestamp_ms)
            self.write("end", reason=reason, decoded=self.decoded, submitted=self.sent,
                       analyzed=self.analyzed, displayed=self.displayed, yolo=self.yolo,
                       cnn=self.cnn, confirmed=self.confirmed, withheld=self.withheld,
                       interrupted_attempts=self.interrupted,
                       unprocessed=self.decoded-self.analyzed)
        finally:
            self.stream.close()
