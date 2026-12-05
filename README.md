# Traffic Sign Video Demo

## 1. Project Overview

Traffic Sign Video Demo is a Windows desktop application for recognizing traffic signs in recorded video and exploring how sign recognition can inform a 2D vehicle simulation. The interface has two tabs, **Video Recognition** and **AI Vehicle Simulation**.

## 2. Features

- Real-Time Playback, with sampled inference, and Full Analysis, with sequential frame-by-frame inference.
- Current Detections, frame-matched bounding boxes, and Vietnamese sign labels.
- SQLite Recognition History with **Original View** and **Detection Overlay**.
- Vietnamese voice alerts from bundled WAV files and automatic JSONL event export.
- Simulated routes, a 43-Class Sign Lab, and replay of saved simulation sessions.

## 3. System Architecture

YOLOv8n locates traffic signs. A separate CNN classifies the cropped signs into 43 classes. The application batches crops from the same frame for CNN inference. Tkinter presents results and manages playback independently of inference in Real-Time Playback mode. Both tabs share persistent inference workers.

The standard CPU setup uses TensorFlow for the CNN and PyTorch for YOLO. Installing OpenVINO and exporting the YOLO checkpoint enables CPU acceleration. The application prefers an available OpenVINO export and falls back to PyTorch if the OpenVINO worker cannot start. DirectML is an optional backend for compatible Windows GPUs.

## 4. Installation

Use Windows with 64-bit CPython 3.13, Tkinter, and the Microsoft Visual C++ Redistributable required by TensorFlow. Run the PowerShell commands below from the repository root.

```powershell
py -3.13 -m venv .venv-cnn
py -3.13 -m venv .venv-yolo

$cnn = (Resolve-Path .\.venv-cnn\Scripts\python.exe).Path
$yolo = (Resolve-Path .\.venv-yolo\Scripts\python.exe).Path

& $cnn -m pip install -r requirements-app-cnn.txt
& $yolo -m pip install --index-url https://download.pytorch.org/whl/cpu "torch==2.15.0+cpu" "torchvision==0.29.2+cpu"
& $yolo -m pip install -r requirements-yolo.txt
& $cnn -m pip check
& $yolo -m pip check
```

### Optional OpenVINO CPU acceleration

After installing the standard CPU setup, export YOLO to ONNX and install its OpenVINO worker. The export script checks the checkpoint hash. Run the export once per output location.

```powershell
& .\.venv-yolo\Scripts\python.exe -m pip install "onnx==1.23.2"
& .\.venv-yolo\Scripts\python.exe scripts/export_directml_models.py yolo (Join-Path $PWD 'models\openvino')
py -3.13 -m venv .venv-openvino
& .\.venv-openvino\Scripts\python.exe -m pip install -r requirements-openvino.txt
```

### Optional DirectML setup

DirectML requires a DirectX 12-compatible GPU and driver. Use the DXGI adapter index for the GPU you want to use.

```powershell
& .\.venv-yolo\Scripts\python.exe -m pip install "onnx==1.23.2"
& .\.venv-cnn\Scripts\python.exe -m pip install "onnx==1.23.2" "tf2onnx==1.17.0"
$models = Join-Path $PWD 'models\directml'
& .\.venv-yolo\Scripts\python.exe scripts/export_directml_models.py yolo $models
& .\.venv-cnn\Scripts\python.exe scripts/export_directml_models.py cnn $models
py -3.13 -m venv .venv-directml
& .\.venv-directml\Scripts\python.exe -m pip install -r requirements-directml.txt
```

## 5. Required Models and Assets

These files are included in the repository. The application uses them at their existing paths.

| Path | Purpose |
|---|---|
| `models/candidates/gtsdb_yolov8n.pt` | Default YOLOv8n traffic-sign detector |
| `models/model.h5` | CNN checkpoint for 43 traffic-sign classes |
| `models/model.py` | CNN class mapping |
| `assets/traffic_signs/` | 43 sign images used by the interface and simulation |
| `assets/voice_google/` | 43 Vietnamese WAV clips, preferred for playback |
| `assets/voice_vi/` | 43 Vietnamese WAV clips used as a fallback |

ONNX exports and Python environments are created locally. Supply your own MP4 or AVI file for video recognition.

| Checkpoint | SHA-256 |
|---|---|
| YOLOv8n | `f1d5b008c38ea080aca89e82725fbf9080f70ea239378011df95b855f2e5797e` |
| CNN | `8032e2b396dc9996d9ba6ca884c538e40ee39177e05f416c38b9512f02250d70` |

See the [YOLO checkpoint provenance](models/candidates/gtsdb_yolov8n.provenance.json) and [third-party notices](THIRD_PARTY_NOTICES.md) for source and licensing information.

## 6. Running the Application

For the standard CPU setup, run the following from the repository root.

```powershell
$env:TRAFFIC_SIGN_CNN_PYTHON = (Resolve-Path .\.venv-cnn\Scripts\python.exe).Path
$env:TRAFFIC_SIGN_YOLO_PYTHON = (Resolve-Path .\.venv-yolo\Scripts\python.exe).Path
if (Test-Path .\.venv-openvino\Scripts\python.exe) {
    $env:TRAFFIC_SIGN_OPENVINO_PYTHON = (Resolve-Path .\.venv-openvino\Scripts\python.exe).Path
}
& $env:TRAFFIC_SIGN_CNN_PYTHON -m src.traffic_sign_demo
```

The application discovers the OpenVINO model and worker installed at the paths in the setup above. For a custom installation, set `TRAFFIC_SIGN_OPENVINO_MODEL` to the ONNX file and `TRAFFIC_SIGN_OPENVINO_PYTHON` to the worker interpreter. To select PyTorch explicitly, set `$env:TRAFFIC_SIGN_OPENVINO_MODEL = 'off'` before launch.

To use DirectML after installing it, launch from a separate PowerShell session.

```powershell
$worker = (Resolve-Path .\.venv-directml\Scripts\python.exe).Path
$env:TRAFFIC_SIGN_DIRECTML_MODELS = (Resolve-Path .\models\directml).Path
$env:TRAFFIC_SIGN_DIRECTML_DEVICE = Read-Host 'DXGI adapter index'
$env:TRAFFIC_SIGN_YOLO_PYTHON = $worker
$env:TRAFFIC_SIGN_CNN_PYTHON = $worker
& .\.venv-cnn\Scripts\python.exe -m src.traffic_sign_demo
```

If startup fails, check the worker interpreter paths and run `pip check` in each environment. Add `--debug` to the launch command for diagnostics. If a video fails to open, check that OpenCV supports its codec. If eligible alerts are silent, check the WAV files and the Windows audio output device.

To run the regression suite after setting the CPU interpreter variables, use `& $env:TRAFFIC_SIGN_CNN_PYTHON -m unittest discover -s tests`.

## 7. Video Recognition

Select **Open Video** and choose an MP4 or AVI file. Use **Pause**, **Resume**, **Stop**, **Replay**, or the timeline to control playback.

| Mode | Behavior |
|---|---|
| **Real-Time Playback** (default) | Prioritizes the source playback speed and samples frames for background inference when needed. |
| **Full Analysis** | Processes every successfully decoded frame before advancing. Playback may run slower than the source. Enable **Full Analysis** before opening or replaying a video. |

**Current Detections** displays sign predictions. Live bounding boxes appear only on the frame that produced them. If a result arrives after playback has advanced, the panel labels it **Earlier analyzed frame**. Vietnamese voice alerts require additional visual and temporal confirmation. The application automatically writes recognition events as JSONL.

## 8. AI Vehicle Simulation

Select a route or scenario, then press **Start** to follow the vehicle, simulated camera, detections, and actions. A vehicle action requires an eligible prediction confirmed in the relevant scenario. Use the **43-Class Sign Lab** to inspect recognition, or **History** to replay saved simulation states and events.

## 9. Recognition History

The SQLite database stores representative detections with the video, frame index, timestamp, class, bounding box, and confidence. Select a saved entry to revisit its source frame. Switch between **Original View** and **Detection Overlay** to inspect the frame and its saved result. Keep the source video available for review.

Recognition history, JSONL exports, and simulation sessions are stored locally under `%LOCALAPPDATA%\TrafficSignDemo`.

## 10. Technical Limitations

- Small, distant, or briefly visible signs may be missed. Real-Time Playback may skip inference on some frames.
- The CNN supports 43 classes. Signs and objects outside those classes may receive incorrect labels.
- Recognition quality and processing speed depend on the footage, codec, and available hardware.
- Raw predictions may remain visible when the evidence is insufficient for a voice alert.
- The vehicle simulation is a research demonstration. Its behavior applies to the supported simulated scenarios.
