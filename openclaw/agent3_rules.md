# Quy tắc điều phối Agent 3 cho OpenClaw (Chuyên Trách Đăng Video TikTok)

> **Tài liệu phối hợp:** Tuân thủ quy tắc khóa Chrome chung tại [SYSTEM_PLAYBOOK.md](SYSTEM_PLAYBOOK.md) (**tuyệt đối không chạy song song với Agent 4 khi Agent 4 mở Chrome**).
> **Vai trò:** Agent 3 chỉ làm đúng một khâu thực thi cuối cùng thật sắc: **Chuẩn bị bài từ `2_edited` (chú thích tự nhiên + ghép hashtag từ kho Agent 4 + nhạc nền) → kiểm nháp → đăng lên TikTok (`run`) → dọn sạch `1_raw` + `2_edited`**. Phần quét hashtag xu hướng VN & kéo số liệu kênh do **Agent 4 (`agent4_director`)** đảm nhận.

---

## 1. Chuẩn bị từng bài trước khi đăng (`pending` -> `set-post`)

1. Đảm bảo kho sóng hashtag VN đủ dùng trước khi soạn bài (nếu `vn_wave_tags_count < 6`, nhờ **Agent 4** chạy `agent4_director.cli discover-tags --json` trước — **không** chạy song song).
2. Đọc hàng chờ `2_edited` (`raw_desc`, `scout_score`, `hash_distance`, `applied_tricks`):
   ```powershell
   .\.venv\Scripts\python.exe -m src.agent3_publisher.cli pending --json
   ```
3. Dùng `set-post "<edited_video_id_hoặc_tên_file>"` chuẩn bị nội dung từng video:
   - **Caption (`--caption`, `--caption-style`):** Dịch/viết lại tự nhiên tiếng Việt dựa trực tiếp vào `raw_desc` bên Douyin cho khớp trang phục; **không** nhồi câu hỏi gạ bình luận sáo rỗng hay từ ngữ dễ dính spam.
   - **Hashtag (`--hashtags`):** Giữ bộ trộn chuẩn **`5–6` hashtag = `2` tag xương sống + `2` tag sóng mới tại Việt Nam** (lấy từ kho của Agent 4) **+ `1–2` `#hashtag` mới từ `raw_desc` Douyin dịch sang tiếng Việt** (đón sóng mới). Tránh tag loãng (`#fyp`, `#xuhuong`).
   - **Âm thanh (`--sound-query`) & Ưu tiên (`--priority`):** Truyền `--sound-query` nếu muốn thử nhạc cụ thể đang thắng theo báo cáo Agent 4; bỏ trống để tự chọn trên TikTok Studio. Đẩy `--priority` xen kẽ gương mặt KOL, tránh đăng 2 bài trùng một mặt liên tiếp.
   - **Lưu ý quan trọng về giờ đăng & nhịp đăng:** Trình duyệt hiện bấm nút **Đăng ngay** khi chạy `run` (chưa tự bấm công tắc hẹn giờ trên TikTok Web); tham số `--schedule-at` chỉ ghi mốc kế hoạch trong DB. Vì vậy **OpenClaw phải tự canh đúng khung giờ vàng của Agent 4 rồi mới gọi lệnh `run`**, tôn trọng `daily_post_cap` & `min_hours_between_posts` (chỉ thêm `--ignore-cadence` khi chủ dự án yêu cầu test hoặc đăng bù ngay).

---

## 2. Kiểm tra nháp (BẮT BUỘC) -> Chạy đăng bài & Dọn kho

1. **Bắt buộc chạy kiểm tra nháp trước khi bấm đăng thật** để chắc chắn đúng tên file, caption, hashtag và âm thanh:
   ```powershell
   .\.venv\Scripts\python.exe -m src.agent3_publisher.cli run --dry-run --json
   ```
2. Khi mọi thứ trong `dry_run_plan` đã khớp chính xác, chạy đăng bài thật:
   ```powershell
   .\.venv\Scripts\python.exe -m src.agent3_publisher.cli run --json
   ```
   - Đăng thành công: video được rút khỏi `data\2_edited\` (lưu ở `data\3_published\` hoặc xóa tùy `archive_to_published_dir`) và bản gốc trong `data\1_raw\` tự động xóa (`delete_raw_after_publish: true`).
3. **Quy tắc an toàn CAPTCHA & Hết phiên:**
   - Hễ exit code = `2` (CAPTCHA) hoặc exit code = `1` báo chưa đăng nhập (`/login`) → **DỪNG NGAY** toàn bộ thao tác trình duyệt và báo chủ dự án chạy `.\.venv\Scripts\python.exe -m src.agent3_publisher.cli auth`.
