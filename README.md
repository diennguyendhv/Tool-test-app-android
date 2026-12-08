# Tool tự động test chéo 12 Testers

Ứng dụng Windows hỗ trợ chạy test chéo trên điện thoại Android thật qua USB và ADB.

## Dùng bản đóng gói

1. Giải nén toàn bộ thư mục `TestCheo12` vào một thư mục người dùng có quyền ghi.
2. Mở `TestCheo12.exe` hoặc bấm `CHAY_TEST_50_APP.bat`.
3. Cắm điện thoại, bật USB debugging, mở khóa điện thoại và chấp nhận hộp thoại cho phép máy tính.
4. Bấm **Kiểm tra và chạy**. Nút **Chạy thử** giúp kiểm tra luồng mà không gửi báo cáo.

Ứng dụng tự tìm điện thoại đang kết nối. Nếu có nhiều thiết bị, đặt serial mong muốn trong `config.yaml` cạnh ứng dụng. Lần đầu cấp quyền USB debugging trên điện thoại vẫn cần thao tác trực tiếp.

## Điều khiển và dữ liệu

- Giao diện có tạm dừng, tiếp tục và dừng an toàn.
- Dữ liệu, lịch sử, ảnh và log được lưu trong `%LOCALAPPDATA%\TestCheo12`.
- Có thể dùng `DUNG_TOOL.bat` để yêu cầu dừng từ ngoài giao diện.
- `config.yaml` cạnh ứng dụng sẽ được ưu tiên nếu có; nếu không, ứng dụng dùng cấu hình mẫu đi kèm.
- Tool chỉ quản lý app thuộc danh sách TestChéo và giữ giới hạn 50 app. Mặc định tool chỉ tạo kế hoạch dọn ở `%LOCALAPPDATA%\TestCheo12\cleanup_plan.json`; không tự gỡ. Chỉ bật `session.apply_retention_cleanup` sau khi đã audit danh sách, và khai báo app cần giữ trong `safety.protected_packages`.
- App đã test thành công hôm nay luôn được bảo vệ khỏi dọn. App có nguồn cài không rõ sẽ chỉ được đưa vào phần blocked của kế hoạch; cần xác nhận package rõ ràng trong `safety.cleanup_allow_existing_packages` mới có thể gỡ.
- Tool lấy danh sách app đã có trên máy từ bộ lọc **App đã tải** trong TestChéo, không liệt kê toàn bộ package Android để tìm app cần test. Chỉ sau khi quét hết danh sách này mới chuyển sang bộ lọc **App cần test** để cài app mới; khi đủ 50 app thì dừng cài để chờ audit dọn chỗ.
- Xếp hạng dùng số lần test thành công và lần gần nhất. Đây không phải chuỗi chính thức của TestChéo; nếu thiếu dữ liệu chuỗi hoặc nhóm được bảo vệ, phải xem là chưa rõ và không dùng làm căn cứ gỡ.
- Khai báo app cần ưu tiên theo nhóm trong `safety.priority_app_names` hoặc `safety.priority_packages`; tool xếp app nhóm lên trước trong danh sách đang quét và bảo vệ chúng khỏi dọn tự động.
- Mỗi lần chạy lại, app đã nộp thành công hôm nay được bỏ qua dựa trên DB runtime để tiếp tục các app chưa hoàn thành.
- Cấu hình Android SDK, tài khoản và tùy chọn test cần được rà soát trước khi chạy thật.

## Tạo bản Windows

Trên Windows có Python 3.11, cài Android SDK Platform-Tools và thêm `adb.exe` vào `PATH`, sau đó chạy:

```powershell
./build_windows.ps1
```

Bản `onedir` được tạo tại `dist/TestCheo12`. Hãy phân phối toàn bộ thư mục này, không chỉ riêng file `.exe`.

## Dòng lệnh dành cho phát triển

```powershell
python run.py start --dry-run --limit 1
python run.py status
python launcher.py --check
```
