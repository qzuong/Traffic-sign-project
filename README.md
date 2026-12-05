# Traffic Sign Video Demo

Ứng dụng nghiên cứu trên Windows có hai tab: nhận diện biển báo trong video và mô phỏng xe 2D. YOLO và CNN chạy trên CPU.

**Bản phát hành chỉ gồm mã nguồn tối giản.** Repository chưa kèm checkpoint, ảnh biển báo hoặc WAV. Để chạy đủ chức năng, bạn cần lấy các tệp đúng phiên bản từ nguồn được phép cung cấp. Quy trình dưới đây chưa được xác minh là một bản cài hoàn chỉnh trên Windows sạch.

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

Đặt các checkpoint đã được cấp quyền tại các đường dẫn bên dưới. Dùng `Get-FileHash -Algorithm SHA256 -LiteralPath <đường-dẫn>` và so giá trị với bảng.

| Đường dẫn | SHA-256 | Nguồn |
|---|---|---|
| `models/candidates/gtsdb_yolov8n.pt` | `f1d5b008c38ea080aca89e82725fbf9080f70ea239378011df95b855f2e5797e` | URL ghim theo commit có trong [hồ sơ nguồn](models/candidates/gtsdb_yolov8n.provenance.json). Đang xác minh điều khoản phân phối. |
| `models/model.h5` | `8032e2b396dc9996d9ba6ca884c538e40ee39177e05f416c38b9512f02250d70` | Đang xác minh nguồn cung cấp công khai. |

Bộ ảnh gồm `assets/traffic_signs/0.png` đến `42.png`. Bộ WAV tiếng Việt gồm `00.wav` đến `42.wav`. Vị trí của giọng dự phòng là `assets/voice_vi/`. Bộ Google ở `assets/voice_google/` được ưu tiên khi có. Ứng dụng phát WAV cục bộ.

- Thiếu checkpoint YOLO hoặc CNN thì worker tương ứng không thể chạy. Cả hai tab cần hai worker để nhận diện và phân loại biển báo. Mô phỏng cũng cần kết quả nhận diện để xác nhận các hành động điều khiển.
- Thiếu PNG thì không có ảnh biển báo tương ứng ở tab video và các cảnh mô phỏng dùng ảnh đó không thể dựng đầy đủ.
- Thiếu cả hai bộ WAV thì không có cảnh báo bằng giọng nói. Có thể dùng bộ dự phòng khi chưa có bộ Google.

## Khởi chạy

```powershell
$env:TRAFFIC_SIGN_CNN_PYTHON = (Resolve-Path .\.venv-cnn\Scripts\python.exe).Path
$env:TRAFFIC_SIGN_YOLO_PYTHON = (Resolve-Path .\.venv-yolo\Scripts\python.exe).Path
& $env:TRAFFIC_SIGN_CNN_PYTHON -m src.traffic_sign_demo
```

- **Video Recognition.** Chọn **Open Video** rồi chọn video MP4 hoặc AVI của bạn. Ứng dụng hiển thị khung nhận diện, nhãn và Simulation Events. Cảnh báo tiếng Việt phát khi kết quả đáp ứng điều kiện xác nhận.
- **AI Vehicle Simulation.** Chọn Continuous Route, Urban Route, Speed Control Route, Intersection Route, một kịch bản đơn lẻ hoặc 43-Class Sign Lab. Nhấn **Start** để xem kết quả nhận diện và hành động của xe. **History** phát lại trạng thái và sự kiện đã lưu.
- **Dữ liệu.** Sự kiện và phiên mô phỏng nằm dưới `%LOCALAPPDATA%\TrafficSignDemo`. Nhật ký chẩn đoán nằm trong thư mục `logs/` của bản clone.

CNN nhận diện 43 lớp. Sáu lớp đã được kiểm chứng để điều khiển xe trong các ngữ cảnh mô phỏng cụ thể gồm giới hạn 50 km/h, giới hạn 80 km/h, hết giới hạn 80 km/h, STOP, đi thẳng và giữ bên phải. Có thể gặp nhận diện sai hoặc chậm. Phạm vi kiểm chứng chỉ bao gồm mô phỏng, không bao gồm điều khiển xe ngoài đường.

## Xử lý sự cố

- Nếu worker báo lỗi, kiểm tra đường dẫn Python, chạy `pip check` trong môi trường tương ứng và thêm `--debug` vào lệnh chạy.
- Nếu thiếu checkpoint hoặc sai hash, đối chiếu đường dẫn và SHA-256. Chỉ dùng checkpoint từ nguồn đã xác minh.
- Nếu không nghe cảnh báo, kiểm tra thiết bị đầu ra Windows và bộ WAV. Hệ thống có thể giữ lại những dự đoán chưa đủ điều kiện phát.
- Bản phát hành không kèm video. Nếu không mở được video, kiểm tra định dạng MP4 hoặc AVI và codec do OpenCV hỗ trợ.
