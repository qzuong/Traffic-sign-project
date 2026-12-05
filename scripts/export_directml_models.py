"""Convert the approved Demo 1.1 models locally for the optional DirectML workers."""

import argparse
import hashlib
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
YOLO_PATH = ROOT / "models/candidates/gtsdb_yolov8n.pt"
CNN_PATH = ROOT / "models/model.h5"
YOLO_SHA256 = "f1d5b008c38ea080aca89e82725fbf9080f70ea239378011df95b855f2e5797e"
CNN_SHA256 = "8032e2b396dc9996d9ba6ca884c538e40ee39177e05f416c38b9512f02250d70"


def export_yolo(output: Path) -> None:
    os.environ["ULTRALYTICS_SAFE_LOAD"] = "1"
    os.environ["TORCH_FORCE_WEIGHTS_ONLY_LOAD"] = "1"
    import torch
    from ultralytics import YOLO
    from ultralytics.nn.modules.head import Detect

    torch.set_num_threads(2)
    yolo = YOLO(str(YOLO_PATH), task="detect")
    if list(yolo.names.values()) != ["traffic_sign"]:
        raise RuntimeError("Expected the approved single-class GTSDB detector.")
    model = yolo.model.eval().fuse()
    for module in model.modules():
        if isinstance(module, Detect):
            module.export = True
            module.dynamic = True
            module.format = "onnx"
    with torch.inference_mode():
        torch.onnx.export(
            model, torch.zeros(1, 3, 384, 640), str(output), dynamo=False, opset_version=17,
            input_names=["images"], output_names=["boxes"],
            dynamic_axes={"images": {2: "height", 3: "width"}, "boxes": {2: "anchors"}},
        )


def export_cnn(output: Path) -> None:
    import tensorflow as tf
    import tf2onnx

    tf.config.threading.set_intra_op_parallelism_threads(2)
    tf.config.threading.set_inter_op_parallelism_threads(1)
    model = tf.keras.models.load_model(str(CNN_PATH), compile=False)
    if tuple(model.input_shape[1:]) != (30, 30, 3) or model.output_shape[-1] != 43:
        raise RuntimeError("Expected a 30 × 30 RGB CNN with 43 outputs.")
    signature = (tf.TensorSpec((None, 30, 30, 3), tf.float32, name="crops"),)

    @tf.function(input_signature=signature)
    def predict(batch):
        return model(batch, training=False)

    tf2onnx.convert.from_function(
        predict, input_signature=signature, opset=17, output_path=str(output),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=("yolo", "cnn"))
    parser.add_argument("directory", type=Path)
    options = parser.parse_args()
    source, expected, export = (
        (YOLO_PATH, YOLO_SHA256, export_yolo) if options.model == "yolo"
        else (CNN_PATH, CNN_SHA256, export_cnn)
    )
    if hashlib.sha256(source.read_bytes()).hexdigest() != expected:
        parser.error(f"{source.name} does not match the approved source checkpoint.")
    output = options.directory / f"{options.model}.onnx"
    if output.exists():
        parser.error(f"{output} already exists. Choose a fresh output directory.")
    output.parent.mkdir(parents=True, exist_ok=True)
    export(output)
    print(f"{output} SHA-256 {hashlib.sha256(output.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
