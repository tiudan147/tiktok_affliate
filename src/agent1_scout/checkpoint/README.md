# Quy ước Checkpoint — Agent 1

## Quy tắc bắt buộc cho các lần cập nhật sau (dành cho LLM)

1. **1 ngày = 1 file duy nhất:** Chỉ tạo/sửa trên 1 file `YYYY-MM-DD.md` cho toàn bộ thay đổi trong ngày thuộc phạm vi Agent 1.
2. **Mỗi file checkpoint phải có 2 phiên bản tách biệt:**
   - **Phiên bản 1 — Dành cho Con người:** Viết bằng tiếng Việt đời thường, ngắn gọn, dễ hình dung ngay Agent 1 đang làm được việc gì ngoài thực tế (theo đúng mạch: *Từ khóa do LLM/người đặt → Agent 1 tự đi tìm KOL → lưu & lọc danh sách KOL → tự tải video về máy*). **Tuyệt đối không dùng thuật ngữ lập trình/kỹ thuật** (không ghi tên hàm, tên bảng DB, tên thư viện, mã hash...).
   - **Phiên bản 2 — Dành cho OpenClaw:** Tối ưu tuyệt đối cho AI Agent đọc và thực thi ngay (đường dẫn, lệnh CLI chuẩn, cờ `--json`, mã thoát `exit code`, vòng lặp tự theo dõi & cập nhật cấu hình).
3. **Quy tắc giao diện CLI 2 chế độ (bắt buộc giữ ở các lần nâng cấp code):**
   - **Không có `--json`:** Chỉ in tiếng Việt đời thường cho **con người** đọc (giấu chữ Trung và chi tiết kỹ thuật rối mắt).
   - **Có `--json`:** Giữ nguyên toàn bộ dữ liệu thô có cấu trúc cho **OpenClaw** đọc và phân tích.

---

## Danh sách file checkpoint
- [2026-12-06.md](./2026-12-06.md)
