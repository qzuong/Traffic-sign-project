from __future__ import annotations

from time import perf_counter

_ENTRY = perf_counter()

import argparse
import base64
import contextlib
import json
from pathlib import Path
import sys
import time

import numpy as np

from .class_mapping import load_class_mapping


def _write_message(message: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--mapping", required=True)
    parser.add_argument("--onnx", type=Path)
    parser.add_argument("--directml-device", type=int)
    args = parser.parse_args()
    print(f"CNN worker sys.executable: {sys.executable}", file=sys.stderr, flush=True)

    try:
        mapping = load_class_mapping(args.mapping)
        if args.onnx:
            from .onnx_backend import directml_session

            session = directml_session(args.onnx, args.directml_device)
            input_shape = (None, *session.get_inputs()[0].shape[1:])
            output_shape = (None, *session.get_outputs()[0].shape[1:])

            def predict(batch):
                return session.run(None, {"crops": batch})[0]
        else:
            with contextlib.redirect_stdout(sys.stderr):
                import_started = perf_counter()
                import tensorflow as tf
                import_finished = perf_counter()

                tf.config.threading.set_intra_op_parallelism_threads(2)
                tf.config.threading.set_inter_op_parallelism_threads(1)
                load_started = perf_counter()
                model = tf.keras.models.load_model(args.model, compile=False)
                load_finished = perf_counter()
            input_shape, output_shape = model.input_shape, model.output_shape

            @tf.function(input_signature=[tf.TensorSpec((None, 30, 30, 3), tf.float32)])
            def classify(batch):
                return model(batch, training=False)

            def predict(batch):
                return classify(batch).numpy()

        if tuple(input_shape[1:]) != (30, 30, 3):
            raise RuntimeError(f"Unexpected CNN input shape: {input_shape}.")
        output_count = int(output_shape[-1])
        if output_count != len(mapping):
            raise RuntimeError(f"CNN output has {output_count} classes but mapping has {len(mapping)}.")
        with contextlib.redirect_stdout(sys.stderr):
            if predict(np.zeros((1, 30, 30, 3), dtype=np.float32)).shape != (1, output_count):
                raise RuntimeError("CNN warm-up returned an invalid shape.")
    except Exception as exc:
        _write_message({"type": "error", "error": f"{type(exc).__name__}: {exc}"})
        return

    _write_message(
        {
            "type": "ready",
            "python": sys.executable,
            "input_shape": list(input_shape),
            "output_shape": list(output_shape),
            "backend": "directml" if args.onnx else "tensorflow",
            "startup_seconds": {} if args.onnx else {
                "pre_tensorflow": import_started - _ENTRY,
                "tf_import": import_finished - import_started,
                "load": load_finished - load_started,
                "init": load_started - import_finished + perf_counter() - load_finished,
            },
        }
    )

    tensor_bytes = 30 * 30 * 3 * np.dtype(np.float32).itemsize
    for line in sys.stdin:
        request = json.loads(line)
        if request.get("operation") == "stop":
            break
        try:
            predict_ms = 0.0
            tensors = []
            for encoded in request["tensors"]:
                raw = base64.b64decode(encoded, validate=True)
                if len(raw) != tensor_bytes:
                    raise ValueError("A preprocessed crop has an invalid byte length.")
                tensor = np.frombuffer(raw, dtype=np.float32).reshape((30, 30, 3))
                if not np.isfinite(tensor).all():
                    raise ValueError("A preprocessed crop contains non-finite pixels.")
                tensors.append(tensor)

            if not tensors:
                classifications: list[dict[str, object]] = []
            else:
                batch = np.stack(tensors)
                predict_started = time.perf_counter()
                with contextlib.redirect_stdout(sys.stderr):
                    predictions = predict(batch)
                predict_ms = (time.perf_counter() - predict_started) * 1000
                if predictions.shape != (len(tensors), output_count):
                    raise RuntimeError(
                        f"CNN returned unexpected prediction shape {predictions.shape}."
                    )
                classifications = []
                for detection_index, scores in enumerate(predictions):
                    class_id = int(np.argmax(scores))
                    classifications.append(
                        {
                            "detection_index": detection_index,
                            "class_id": class_id,
                            "class_name": mapping[class_id],
                            "score": float(scores[class_id]),
                        }
                    )

            response = {
                "type": "result",
                "session_id": request["session_id"],
                "frame_id": request["frame_id"],
                "timestamp_ms": request["timestamp_ms"],
                "classifications": classifications,
                "predict_ms": predict_ms,
            }
        except Exception as exc:
            response = {
                "type": "error",
                "session_id": request.get("session_id"),
                "frame_id": request.get("frame_id"),
                "error": f"{type(exc).__name__}: {exc}",
            }
        _write_message(response)


if __name__ == "__main__":
    main()
