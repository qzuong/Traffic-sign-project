"""Inference helpers for locally exported Traffic Sign Demo ONNX models."""

from pathlib import Path

import cv2
import numpy as np


def directml_session(path: Path, device_index: int):
    import onnxruntime as ort

    if not path.is_file():
        raise FileNotFoundError(f"Missing exported ONNX model: {path}")
    if "DmlExecutionProvider" not in ort.get_available_providers():
        raise RuntimeError("Install onnxruntime-directml in the worker environment.")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.enable_mem_pattern = False
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    session = ort.InferenceSession(
        str(path), options,
        providers=[("DmlExecutionProvider", {"device_id": str(device_index)}), "CPUExecutionProvider"],
    )
    if session.get_providers()[0] != "DmlExecutionProvider":
        raise RuntimeError(f"DirectML failed to initialize for DXGI adapter {device_index}.")
    return session


def openvino_predictor(path: Path, image_size: int):
    import openvino as ov

    if not path.is_file():
        raise FileNotFoundError(f"Missing exported YOLO model: {path}")
    core = ov.Core()
    model = core.read_model(str(path))
    config = {"PERFORMANCE_HINT": "LATENCY", "INFERENCE_NUM_THREADS": 2,
              "INFERENCE_PRECISION_HINT": "f32"}
    # The demo's 16:9 video and simulation camera use the same stride-aligned shape.
    wide_height = ((round(image_size * 9 / 16) + 31) // 32) * 32
    wide_shape = (1, 3, wide_height, image_size)
    wide_model = model.clone()
    wide_model.reshape({"images": wide_shape})
    compiled = core.compile_model(wide_model, "CPU", config)
    wide_request = compiled.create_infer_request()
    dynamic_request = None

    def predict(tensor):
        nonlocal dynamic_request
        request = wide_request
        if tensor.shape != wide_shape:
            if dynamic_request is None:
                dynamic_request = core.compile_model(model, "CPU", config).create_infer_request()
            request = dynamic_request
        return next(iter(request.infer({"images": tensor}, share_inputs=True, share_outputs=True).values()))

    return predict


def detect_signs(predict, frame: np.ndarray, image_size: int, confidence: float) -> list[dict]:
    height, width = frame.shape[:2]
    gain = image_size / max(height, width)
    resized_width, resized_height = round(width * gain), round(height * gain)
    pad_x, pad_y = ((image_size - resized_width) % 32) / 2, ((image_size - resized_height) % 32) / 2
    left, top = round(pad_x - 0.1), round(pad_y - 0.1)
    resized = cv2.resize(frame, (resized_width, resized_height))
    padded = cv2.copyMakeBorder(
        resized, top, round(pad_y + 0.1), left, round(pad_x + 0.1),
        cv2.BORDER_CONSTANT, value=(114, 114, 114),
    )
    tensor = np.ascontiguousarray(padded[:, :, ::-1].transpose(2, 0, 1)[None], dtype=np.float32)
    tensor /= 255
    raw = predict(tensor)
    if raw.ndim != 3 or raw.shape[:2] != (1, 5):
        raise RuntimeError(f"Expected a single-class YOLOv8 export, got output {raw.shape}.")
    proposals = raw[0].T
    proposals = proposals[proposals[:, 4] > confidence]
    boxes = proposals[:, :4].copy()
    boxes[:, :2] -= boxes[:, 2:] / 2
    # Keep floating-point coordinates during NMS, as the PyTorch detector does.
    boxes[:, 2:] += boxes[:, :2]
    order = np.argsort(-proposals[:, 4], kind="stable")
    selected = []
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    while order.size and len(selected) < 300:
        index, rest = order[0], order[1:]
        selected.append(index)
        overlap = np.maximum(
            0, np.minimum(boxes[index, 2:], boxes[rest, 2:]) - np.maximum(boxes[index, :2], boxes[rest, :2])
        ).prod(axis=1)
        iou = overlap / np.maximum(areas[index] + areas[rest] - overlap, 1e-7)
        # Ultralytics 8.4.216 prediction defaults to an IoU threshold of 0.5.
        order = rest[iou <= 0.5]
    detections = []
    for index in selected:
        xs = np.clip((boxes[index, ::2] - left) / gain, 0, width)
        ys = np.clip((boxes[index, 1::2] - top) / gain, 0, height)
        detections.append({
            "bbox": [float(xs[0]), float(ys[0]), float(xs[1]), float(ys[1])],
            "class_id": 0, "class_name": "traffic_sign", "confidence": float(proposals[index, 4]),
        })
    return detections
