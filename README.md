# Traffic Sign Video Demo

Ứng dụng nghiên cứu trên Windows có hai tab: nhận diện biển báo trong video và mô phỏng xe 2D. YOLOv8n định vị biển báo và CNN TensorFlow phân loại 43 lớp. Cấu hình CPU hỗ trợ OpenVINO hoặc PyTorch cho YOLO. DirectML là tùy chọn trên GPU tương thích.

Repository kèm hai checkpoint mặc định, 43 ảnh biển báo và hai bộ WAV tiếng Việt. Chọn video MP4 hoặc AVI từ máy của bạn. Môi trường Python và bản xuất ONNX được tạo cục bộ theo các bước bên dưới.

## Cài đặt trên Windows

Dùng CPython 3.13 64 bit có Tkinter và Microsoft Visual C++ Redistributable cho TensorFlow. Môi trường phát triển dùng Python 3.13.7 x64. Chạy PowerShell tại thư mục gốc của repo.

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

## Model và tài nguyên

Kiểm tra hai checkpoint đi kèm ở các đường dẫn dưới đây. Dùng `Get-FileHash -Algorithm SHA256 -LiteralPath <đường-dẫn>` và so giá trị với bảng.

| Đường dẫn | SHA-256 | Nguồn |
|---|---|---|
| `models/candidates/gtsdb_yolov8n.pt` | `f1d5b008c38ea080aca89e82725fbf9080f70ea239378011df95b855f2e5797e` | Xem [hồ sơ nguồn](models/candidates/gtsdb_yolov8n.provenance.json). |
| `models/model.h5` | `8032e2b396dc9996d9ba6ca884c538e40ee39177e05f416c38b9512f02250d70` | Checkpoint 43 lớp đi kèm bản demo. Xem [ghi chú bên thứ ba](THIRD_PARTY_NOTICES.md). |

Bộ ảnh gồm `assets/traffic_signs/0.png` đến `42.png`. Bộ WAV tiếng Việt gồm `00.wav` đến `42.wav`. Vị trí của giọng dự phòng là `assets/voice_vi/`. Bộ Google ở `assets/voice_google/` được ưu tiên khi có. Ứng dụng phát WAV cục bộ. Từng bộ giọng có 43 tệp. SQLite lưu lần nhận diện đại diện của biển cùng mã khung, timestamp, tọa độ và độ tin cậy.

- Thiếu checkpoint YOLO hoặc CNN thì worker tương ứng không thể chạy. Hai tab dùng chung hai worker đang chạy. Chế độ PyTorch dự phòng dùng checkpoint YOLOv8n mặc định và cùng ánh xạ CNN. Mô phỏng cũng cần kết quả nhận diện để xác nhận các hành động điều khiển.
- Thiếu PNG thì không có ảnh biển báo tương ứng ở tab video và các cảnh mô phỏng dùng ảnh đó không thể dựng đầy đủ.
- Thiếu cả hai bộ WAV thì không có cảnh báo bằng giọng nói. Có thể dùng bộ dự phòng khi chưa có bộ Google.

## Khởi chạy và sử dụng

```powershell
$env:TRAFFIC_SIGN_CNN_PYTHON = (Resolve-Path .\.venv-cnn\Scripts\python.exe).Path
$env:TRAFFIC_SIGN_YOLO_PYTHON = (Resolve-Path .\.venv-yolo\Scripts\python.exe).Path
& $env:TRAFFIC_SIGN_CNN_PYTHON -m src.traffic_sign_demo
```

- **Video Recognition.** Chọn **Open Video** rồi mở MP4 hoặc AVI. Cảnh báo tiếng Việt phát khi kết quả đáp ứng điều kiện xác nhận. **Recognition History** mở đúng khung hình đã lưu cùng lớp, khung bao và độ tin cậy. Dùng **Original View** hoặc **Detection Overlay** để so sánh.
  - **Real-Time Playback (mặc định).** Video chạy theo thời gian nguồn, còn YOLO và CNN xử lý các khung hình được lấy mẫu ở chế độ nền. Kết quả đến muộn nằm trong **Current Detections** với nhãn **Earlier analyzed frame** và được lưu vào lịch sử. Khung bao chỉ xuất hiện trên đúng khung hình nguồn. Khung xem trực tiếp có kích thước tối đa 480 × 270 để giảm chi phí vẽ. AI vẫn nhận khung nguồn. Khi màn hình không theo kịp, một số khung có thể không được vẽ để bám tiến độ video. Nhật ký ghi số khung đã giải mã, hiển thị, phân tích và bỏ qua.
  - **Full Analysis.** Đánh dấu **Full Analysis** trước khi mở hoặc phát lại video. Mỗi khung đã giải mã sẽ chờ kết quả AI trước khi chuyển sang khung tiếp theo. Chế độ này thường chậm hơn thời gian thực trên CPU, và phù hợp khi cần phân tích tuần tự toàn bộ video.
- **AI Vehicle Simulation.** Chọn Continuous Route, Urban Route, Speed Control Route, Intersection Route, một kịch bản đơn lẻ hoặc 43-Class Sign Lab. Nhấn **Start** để xem kết quả nhận diện và hành động của xe. **History** phát lại trạng thái và sự kiện đã lưu.
- **Dữ liệu.** Lịch sử nhận diện SQLite, sự kiện JSONL và phiên mô phỏng nằm dưới `%LOCALAPPDATA%\TrafficSignDemo`. Nhật ký chẩn đoán nằm trong thư mục `logs/` của bản clone.

CNN nhận diện 43 lớp. Sáu lớp đã được kiểm chứng để điều khiển xe trong các ngữ cảnh mô phỏng cụ thể gồm giới hạn 50 km/h, giới hạn 80 km/h, hết giới hạn 80 km/h, STOP, đi thẳng và giữ bên phải. Có thể gặp nhận diện sai hoặc chậm. Phạm vi kiểm chứng chỉ bao gồm mô phỏng, không bao gồm điều khiển xe ngoài đường.

## Tăng tốc YOLO trên CPU với OpenVINO

OpenVINO chạy YOLO từ bản ONNX FP32 xuất bằng checkpoint GTSDB hiện có. CNN 43 lớp vẫn chạy TensorFlow và xử lý tất cả crop của cùng khung theo lô. Chuẩn bị môi trường CPU trong phần cài đặt trước khi chạy các lệnh sau.

```powershell
& .\.venv-yolo\Scripts\python.exe -m pip install "onnx==1.23.2"
& .\.venv-yolo\Scripts\python.exe scripts/export_directml_models.py yolo (Join-Path $PWD 'models\openvino')
py -3.13 -m venv .venv-openvino
& .\.venv-openvino\Scripts\python.exe -m pip install -r requirements-openvino.txt
$env:TRAFFIC_SIGN_OPENVINO_MODEL = (Resolve-Path .\models\openvino\yolo.onnx).Path
$env:TRAFFIC_SIGN_OPENVINO_PYTHON = (Resolve-Path .\.venv-openvino\Scripts\python.exe).Path
$env:TRAFFIC_SIGN_CNN_PYTHON = (Resolve-Path .\.venv-cnn\Scripts\python.exe).Path
& $env:TRAFFIC_SIGN_CNN_PYTHON -m src.traffic_sign_demo
```

Ứng dụng tự ưu tiên OpenVINO khi tìm thấy ONNX tại `models/openvino/yolo.onnx` hoặc trong thư mục OpenVINO của TrafficSignDemo dưới `%LOCALAPPDATA%`. Nếu OpenVINO không khởi động, ứng dụng ghi lý do và thử PyTorch trong môi trường YOLO. Đặt `$env:TRAFFIC_SIGN_OPENVINO_MODEL = 'off'` để chọn PyTorch. Nếu bật cả DirectML và OpenVINO, ứng dụng ưu tiên DirectML. Real-Time Playback lấy mẫu khung cho YOLO; Full Analysis vẫn phân tích tuần tự toàn bộ khung.

## Tăng tốc tùy chọn trên Windows với DirectML

Cấu hình CPU dùng OpenVINO khi có model và môi trường phù hợp, hoặc PyTorch dự phòng. DirectML cần GPU và trình điều khiển hỗ trợ DirectX 12. Mỗi adapter có một chỉ số DXGI. Trên máy thử, Intel UHD 620 là adapter 0 và Radeon 530 là adapter 1. Chỉ số trên máy khác có thể khác.

1. Từ thư mục gốc, dùng môi trường YOLO và CNN CPU đã cài ở trên để xuất bản FP32 của các checkpoint cục bộ. Script kiểm tra SHA-256 nguồn trước khi chuyển đổi. Dùng một thư mục đầu ra mới nếu cần xuất lại.

   ```powershell
   & .\.venv-yolo\Scripts\python.exe -m pip install "onnx==1.23.2"
   & .\.venv-cnn\Scripts\python.exe -m pip install "onnx==1.23.2" "tf2onnx==1.17.0"
   $models = Join-Path $PWD 'models\directml'
   & .\.venv-yolo\Scripts\python.exe scripts/export_directml_models.py yolo $models
   & .\.venv-cnn\Scripts\python.exe scripts/export_directml_models.py cnn $models
   ```

2. Cài môi trường worker riêng rồi khởi chạy giao diện bằng môi trường ứng dụng. Thay `'1'` bằng chỉ số adapter đã xác định trên máy của bạn.

   ```powershell
   py -3.13 -m venv .venv-directml
   $worker = (Resolve-Path .\.venv-directml\Scripts\python.exe).Path
   & $worker -m pip install -r requirements-directml.txt
   $env:TRAFFIC_SIGN_DIRECTML_MODELS = (Resolve-Path .\models\directml).Path
   $env:TRAFFIC_SIGN_DIRECTML_DEVICE = '1'
   $env:TRAFFIC_SIGN_YOLO_PYTHON = $worker
   $env:TRAFFIC_SIGN_CNN_PYTHON = $worker
   & .\.venv-cnn\Scripts\python.exe -m src.traffic_sign_demo
   ```

Để quay lại CPU, mở phiên PowerShell mới và dùng mục **Khởi chạy**. Nếu worker DirectML báo lỗi, kiểm tra thư mục ONNX, chỉ số adapter và dùng `--debug` để xem log. Một số toán tử chạy trên CPU dù DirectML đã nạp. Tốc độ thực tế phụ thuộc codec, tải máy và GPU.

## Cấu trúc repository

| Đường dẫn | Nội dung |
|---|---|
| `src/traffic_sign_demo/` | Giao diện Tkinter, phát video, worker YOLO/CNN, SQLite, cảnh báo và xuất JSONL |
| `src/vehicle_simulation/` | Bản đồ, camera ảo, chuyển động và phát lại mô phỏng |
| `models/` | Hai checkpoint mặc định và ánh xạ 43 lớp CNN trong `model.py` |
| `assets/` | 43 ảnh biển báo, 43 WAV giọng Google và 43 WAV dự phòng |
| `scripts/export_directml_models.py` | Xuất ONNX cục bộ. OpenVINO dùng bản xuất YOLO |
| `requirements-*.txt` | Phụ thuộc cho giao diện/CNN và từng môi trường YOLO |
| `tests/` | Hồi quy phát video, AI, lịch sử, cảnh báo và mô phỏng |

Chạy kiểm thử từ thư mục gốc bằng `& $env:TRAFFIC_SIGN_CNN_PYTHON -m unittest discover -s tests`. Kiểm thử model dự phòng trên video cục bộ được bỏ qua khi chạy mặc định.

## Hiệu năng đã đo

Trên Windows 11, i7‑8550U và 8 GB RAM, clip 720p có nguồn 30 FPS đạt 29,96 FPS hiển thị, 6,41 FPS nhận diện và độ trễ trung vị 132 ms với OpenVINO và TensorFlow. Trong lượt này AI phân tích 103/480 khung. Tốc độ thay đổi theo tải máy và video. Một clip 1080p 60 FPS chạy chậm hơn thời lượng nguồn trên cùng máy.

Biển nhỏ, ở xa hoặc hiện thoáng qua có thể bị bỏ lỡ. Các bảng ngoài 43 lớp có thể sinh nhãn CNN sai. Cảnh báo “Đi thẳng” còn yêu cầu bằng chứng hình ảnh của thân mũi tên. Dự đoán thô vẫn hiển thị và có thể xem trong lịch sử.

## Xử lý sự cố

- Nếu worker báo lỗi, kiểm tra đường dẫn Python, chạy `pip check` trong môi trường tương ứng và thêm `--debug` vào lệnh chạy.
- Nếu thiếu checkpoint hoặc sai hash, đối chiếu đường dẫn và SHA-256. Chỉ dùng checkpoint từ nguồn đã xác minh.
- Nếu không nghe cảnh báo, kiểm tra thiết bị đầu ra Windows và bộ WAV. Hệ thống có thể giữ lại những dự đoán chưa đủ điều kiện phát.
- Bản phát hành không kèm video. Nếu không mở được video, kiểm tra định dạng MP4 hoặc AVI và codec do OpenCV hỗ trợ.
