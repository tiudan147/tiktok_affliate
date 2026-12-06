# Quy tắc điều phối Agent 4 cho OpenClaw (Tổng Chỉ Huy & Radar Hashtag)

> **Tài liệu phối hợp:** Tuân thủ quy tắc khóa Chrome chung tại [SYSTEM_PLAYBOOK.md](SYSTEM_PLAYBOOK.md) (**tuyệt đối không chạy song song bản mở Chrome của Agent 4 với Agent 3**).
> **Vai trò:** Agent 4 đứng ở vị trí cao nhất toàn chuỗi — thay mặt chủ dự án:
> 1. **Kéo số liệu thật từ TikTok Studio (`run`)**, chấm điểm thưởng/phạt ngược về Agent 1, Agent 2 và kho hashtag VN;
> 2. **Săn & cập nhật radar hashtag thời trang Việt Nam (`discover-tags`)**, tạo cầu nối xu hướng Việt–Trung;
> 3. **Nhìn toàn cảnh tồn kho (`1_raw` → `2_edited` → `3_published`)** rồi phát **Chỉ thị điều hướng (`directives`)** cho cả Agent 1, 2, 3.

---

## 1. Lệnh chạy chuẩn theo 2 chế độ an toàn

1. **Kiểm tra tồn kho & chỉ thị hàng ngày (KHÔNG mở Chrome — chạy bao nhiêu lần cũng an toàn):**
   ```powershell
   .\.venv\Scripts\python.exe -m src.agent4_director.cli run --no-sync --json
   ```
2. **Kéo số liệu thật từ TikTok Studio + chấm điểm + phát chỉ thị (chỉ chạy 1–2 lần/ngày):**
   ```powershell
   .\.venv\Scripts\python.exe -m src.agent4_director.cli run --json
   ```
   *(Thêm `--apply` nếu muốn Python tự động tạm nghỉ luôn các KOL flop lặp lại đã qua mốc 24h hoặc dính nhiều cờ vi phạm.)*
3. **Săn hashtag thời trang VN định kỳ (2–3 ngày/lần hoặc khi `vn_wave_tags_count < 6`):**
   ```powershell
   .\.venv\Scripts\python.exe -m src.agent4_director.cli discover-tags --json
   ```
4. **Quy tắc an toàn CAPTCHA / Đổi giao diện / Hết phiên / Bài mới chưa đủ 24h:**
   - Hễ exit code = `2` (CAPTCHA) hoặc exit code = `1` báo chưa đăng nhập → **DỪNG NGAY LẬP TỨC** và báo chủ dự án chạy `.\.venv\Scripts\python.exe -m src.agent3_publisher.cli auth`.
   - Nếu thấy `sync.possible_dom_drift == true` (`scraped_count == 0` dù trong DB đã có bài đăng): **dừng sync và báo ngay cho chủ dự án** vì TikTok có thể đã thay đổi cấu trúc trang Quản lý nội dung.
   - **Không chê oan bài mới đăng (`< 24h`):** Nếu bài mới lên vài chục phút – vài tiếng còn `0` view và **không có cảnh báo vi phạm**, phải hiểu là TikTok đang chờ phân phối, **tuyệt đối không tạm dừng KOL hay kết luận flop** trước mốc 24h (trừ trường hợp bị gắn cờ hạn chế/AI).

---

## 2. Cách OpenClaw thay mặt chủ dự án thực thi `directives` sang Agent 1, 2, 3

Đọc khối `directives`, `inventory`, `insights` (`by_hour`, `by_duration_bucket`, `by_trick`, `by_kol`), và `viet_trung_bridge` trong `run --json`:

1. **Điều hướng Agent 1 (`directives.agent1_scout`):**
   - `ban_ai_source_kol`: Khi 1 KOL có `>= 2` bài bị TikTok gắn cờ AI/không nguyên tác dù Agent 2 đã xử lý -> dùng `agent1_scout.cli ban` chặn vĩnh viễn nguồn đó.
   - `pause_flop_kol`: dùng `agent1_scout.cli kol pause <sec_uid> --days 7 --json` khi kênh đẹp ở Douyin nhưng đăng sang TikTok toàn ít view.
   - `tighten_duration_to_short_sweet_spot`: chỉnh `video_filter.max_duration_sec` / `scoring` ở Agent 1 để bám đúng độ dài thắng thế.
   - `pair_viet_trung_keywords`: ghép `viet_trung_bridge.vn_wave_hashtags` với `douyin_trusted_hashtags` thành **từ khóa lai tiếng Trung** và nạp qua `keyword add discovery "<từ_khóa_lai>" --json`.
   - Chỉ mở Agent 1 cào Douyin khi kho `2_edited` đã trống (`edited_mp4_count == 0`).

2. **Điều hướng Agent 2 (`directives.agent2_editor`):**
   - Nếu `pending_edit_count > 0`, gọi `agent2_editor.cli run --json` dựng bù.
   - Nếu `review_flagged_preset` cảnh báo bài bị tắt tiếng/AI/hạn chế đề xuất: đọc `by_trick` để ưu tiên tổ hợp trick mạnh qua `set-tricks` (`hflip,asym_crop,breathing_zoom,fps_resample,crisp_sharpen,color_balance,subtle_frame,strip_sei`), **tắt `vignette` và giữ `grain_strength` ở mức thấp (`1–2`)**, tuyệt đối không tăng hạt nhiễu gây mờ ảnh.

3. **Điều hướng Agent 3 (`directives.agent3_publisher` & tự nạp sóng VN khi thiếu):**
   - Nếu thấy chỉ thị `refresh_vn_hashtag_radar` (`vn_wave_tags_count < 6`), chạy `.\.venv\Scripts\python.exe -m src.agent4_director.cli discover-tags --json` để bổ sung sóng VN trước khi Agent 3 chọn bài.
   - Khi đủ dữ liệu thật (`avg_views > 0`), canh đúng khung giờ vàng (`by_hour[0]`) mới gọi `agent3_publisher.cli run --json` (không đặt `--schedule-at` mà chạy sớm); điều chỉnh `publish.daily_post_cap` và `publish.min_hours_between_posts` theo hiệu suất thật.

4. **Báo cáo cuối ngày & Nhật ký nguyên nhân cho chủ dự án:**
   - Đọc thêm khối `daily_journal.issues` mỗi lần chạy `run --json`: **báo cáo thẳng hôm nay xảy ra những vấn đề gì và giải thích rõ TẠI SAO** bằng **100% tiếng Việt đời thường, chỉ nêu số liệu thật**, dịch toàn bộ khái niệm kỹ thuật/tên trick sang ngôn ngữ bình thường.
   - Nếu có trục trặc thực chiến bên ngoài (ví dụ UI lag, nút bấm hụt, chủ dự án vừa góp ý gu), lưu ngay bằng `agent4_director.cli journal --area <agentX> --note "<chuyện gì — tại sao>" --json` để cuối đợt 14 ngày chạy `agent4_director.cli journal --days 14 --json` tổng kết danh sách việc cần nâng cấp code.
