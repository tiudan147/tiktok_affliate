# Quy tắc điều phối Agent 2 cho OpenClaw (Tổ hợp Trick Chống AI / Reup & Kiểm định)

> **Tài liệu phối hợp:** Tuân thủ thứ tự chạy & quy tắc giao tiếp chung tại [SYSTEM_PLAYBOOK.md](SYSTEM_PLAYBOOK.md).
> **Vai trò:** Agent 2 tự dựng video bằng FFmpeg (`0` đồng token) với **kho 15 trick độc lập**, nâng nét (`crisp_sharpen`, `CRF 18`) và lột H.264 SEI/metadata (`strip_sei`) để tránh bị TikTok gắn cờ *Nội dung AI*, *Không phải nguyên tác*, hoặc *Chất lượng thấp*.

---

## 1. Quy trình chuẩn mỗi lượt dựng video

1. Kiểm tra danh sách video gốc đang chờ dựng và kho trick hiện có:
   ```powershell
   .\.venv\Scripts\python.exe -m src.agent2_editor.cli pending --json
   .\.venv\Scripts\python.exe -m src.agent2_editor.cli tricks --json
   ```
2. **Tùy chọn tổ hợp Trick cho từng video (`set-tricks`) khi cần chỉnh riêng:**
   - Mặc định Agent 2 tự bật `always_on_tricks` (`trim_edges,asym_crop,crisp_sharpen,strip_sei`) + xoay ngẫu nhiên `5` trick phụ khác từ `available_tricks` để mỗi clip có vân tay riêng.
   - Khi muốn tăng lực chống reup/AI cho một video (hoặc theo chỉ thị `directives.agent2_editor` từ Agent 4):
     ```powershell
     .\.venv\Scripts\python.exe -m src.agent2_editor.cli set-tricks "<aweme_id_hoặc_tên_file>" "hflip,asym_crop,breathing_zoom,fps_resample,crisp_sharpen,color_balance,subtle_frame,strip_sei" --json
     ```
   - **Lưu ý thực tế về `hflip`:** OpenClaw chỉ đọc text (`raw_desc`) chứ không xem ảnh gốc trực tiếp; nếu `raw_desc` nhắc rõ áo có chữ/logo in lớn dễ ngược thì bỏ `hflip` (dùng `breathing_zoom + micro_tilt + subtle_frame + fps_resample`), còn bình thường ưu tiên giữ `hflip` vì phá bố cục mạnh nhất. Luôn giữ `crisp_sharpen` và `strip_sei`.
3. Kiểm tra nháp trước nếu vừa thay đổi nhiều luật (`run --dry-run --json`), sau đó dựng thật toàn bộ lô:
   ```powershell
   .\.venv\Scripts\python.exe -m src.agent2_editor.cli run --json
   ```
4. Báo ngắn gọn kết quả cho chủ dự án bằng **tiếng Việt đời thường, chỉ nêu con số thật** (mấy video đạt kiểm định, tên file, độ lệch ảnh/độ nét và các kỹ thuật chỉnh sửa vừa dùng viết bằng tiếng Việt — tuyệt đối không ném tên biến/trick tiếng Anh vào tin nhắn).

---

## 2. Xử lý khi rớt kiểm định, bị chê hoặc TikTok gắn cờ

* Đọc `by_trick` và `directives.agent2_editor` từ **Agent 4 (`agent4_director.cli run --no-sync --json`)** để ưu tiên các trick có lượt xem & đề xuất cao.
* Nếu cần đổi mặc định toàn cục qua `config set`:
  ```powershell
  .\.venv\Scripts\python.exe -m src.agent2_editor.cli config set transform.always_on_tricks "trim_edges,hflip,asym_crop,crisp_sharpen,strip_sei" --json
  ```
* Nếu `qc_failed` báo `low_hash_distance`: tăng `transform.zoom_max_pct`, bật thêm `breathing_zoom` / `subtle_frame`, hoặc tăng `transform.combo_optional_count`.
* Nếu `qc_failed` báo `low_ssim`: giữ `vignette` tắt, hạ `transform.grain_strength` xuống `1–2` để mặt mẫu trong và nét.
* Nếu chủ dự án chê 1 video đã dựng (qua tin nhắn hoặc kéo vào `data\0_reject_edited\`): gọi `reject "<file_hoặc_id>" --reason "<lý do>" --json` để trừ điểm bộ trick đó; nếu muốn dựng lại ngay bản khác từ file gốc còn trong `1_raw`, gọi tiếp `agent2_editor.cli run --json`.
* **Âm thanh mặc định:** `transform.audio_mode: mute` để xóa sạch vân tay âm thanh Douyin và nhường phần chọn nhạc cho Agent 3.
