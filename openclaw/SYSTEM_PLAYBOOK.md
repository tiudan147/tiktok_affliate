# SỔ TAY VẬN HÀNH TỔNG THỂ CHO OPENCLAW (`SYSTEM_PLAYBOOK`)

> **Mục tiêu:** Điều phối nhịp nhàng cả **4 Agent** (`Agent 4 Tổng chỉ huy & Radar Hashtag` → `Agent 1 Săn Douyin` → `Agent 2 Dựng FFmpeg` → `Agent 3 Đăng bài TikTok`) trên một nguồn sự thật chung (`data\db\scout.db`), giữ an toàn tài khoản và báo cáo gọn gàng cho chủ dự án.

---

## 1. Quy tắc Khóa Chrome & Thứ tự chạy bắt buộc (KHÔNG CHẠY SONG SONG)

- **Hai profile Chrome riêng biệt:**
  - `data\browser_profile\` → Chỉ **Agent 1** dùng (Douyin).
  - `data\tiktok_profile\` → **Agent 3 và Agent 4 dùng chung** (TikTok).
- **Tuyệt đối không gọi Agent 3 và Agent 4 (bản mở Chrome) cùng lúc** (kể cả `agent3_publisher run`, `agent4_director discover-tags`, và `agent4_director run` không `--no-sync`) vì Chrome sẽ sập lỗi khóa profile (`BrowserConnectError`).
- **Thứ tự chuẩn trong một chu kỳ:**
  1. **Agent 4 (`agent4_director`)**: Kiểm tra tồn kho & chỉ thị (`run --no-sync --json` cho kiểm tra thường xuyên; `run --json` 1–2 lần/ngày khi kéo số liệu thật); nếu `vn_wave_tags_count < 6` hoặc đến kỳ **2–3 ngày/lần**, cho Agent 4 quét hashtag VN (`discover-tags --json`).
  2. **Agent 3 (`agent3_publisher`)**: Đọc hàng chờ (`pending --json`), chuẩn bị mô tả + bộ trộn 5–6 tag từ kho sóng VN (`set-post`), kiểm tra nháp (`run --dry-run --json`), rồi mới đăng vào đúng khung giờ vàng (`run --json`).
  3. **Agent 1 (`agent1_scout`)**: Chỉ chạy cào Douyin khi kho `2_edited` đã cạn (`edited_mp4_count == 0`, Agent 1 tự kiểm soát). Kết hợp sóng VN từ Agent 4 với gu Douyin để xoay vòng từ khóa khi cần.
  4. **Agent 2 (`agent2_editor`)**: Khi `1_raw` có bài mới chưa dựng (`pending_edit_count > 0`), chọn tổ hợp trick (`set-tricks`) theo phản hồi Agent 4 rồi chạy `run --json`. *(Lệnh `src.run_all` chỉ gộp sẵn bước 3 + 4).*

---

## 2. Nhịp chạy an toàn chống CAPTCHA & Xử lý sự cố Chrome

| Lệnh mở trình duyệt | Tần suất tối đa khuyến nghị | Ghi chú |
| :--- | :--- | :--- |
| `agent4_director run --json` (kéo số liệu thật) | **1–2 lần/ngày** (sau bài đăng ~3–4h và cuối ngày đủ 24h) | Các lần kiểm tra kho khác trong ngày bắt buộc dùng `agent4_director run --no-sync --json` |
| `agent4_director discover-tags --json` | **2–3 ngày/lần** (hoặc khi sóng VN còn < 6 tag) | Không quét liên tục mỗi giờ |
| `agent3_publisher run --json` | Theo khung giờ vàng & giới hạn `daily_post_cap` | Luôn kiểm `run --dry-run --json` ngay trước khi đăng thật; chỉ dùng `--ignore-cadence` khi chủ yêu cầu đăng bù/test |
| `agent1_scout run --json` | Chỉ khi `2_edited` trống | Tôn trọng cooldown mặc định nếu không có lệnh ép |

**Xử lý mã lỗi (`exit code`) & sự cố:**
- **Exit code `2` (CAPTCHA ở bất kỳ Agent nào):** **DỪNG NGAY LẬP TỨC** toàn bộ lệnh mở Chrome của Agent đó, không thử lại vòng lặp; báo chủ dự án chạy lại `auth` đúng Agent bị dính (`agent1_scout.cli auth` cho Douyin, `agent3_publisher.cli auth` cho TikTok).
- **Exit code `1` kèm thông báo chưa đăng nhập (`/login`):** Hết phiên cookie -> báo chủ dự án chạy `auth` lại 1 lần.
- **Agent 4 báo `sync.possible_dom_drift: true` (`scraped_count == 0` dù DB đã có bài đăng):** TikTok vừa đổi giao diện HTML trang Quản lý nội dung -> **dừng chạy `sync` và báo ngay cho chủ dự án cập nhật bộ đọc giao diện**, không được hiểu nhầm là kênh trắng bài.

---

## 3. Thang leo thang xử lý khi video bị đánh cờ AI / Không phải nguyên tác / Chất lượng thấp

Khi Agent 4 (`flagged_count > 0` hoặc `overall_stance == "fix_anti_reup"`) hoặc chủ dự án báo video bị TikTok đánh cờ:
1. **Lớp 1 — Đổi tổ hợp Trick ngay ở Agent 2 (`set-tricks`):** Dựa vào `by_trick` từ Agent 4, tắt các trick yếu, giữ chắc nhóm nâng nét & lột luồng (`crisp_sharpen`, `strip_sei`), tăng lực phá bố cục (`hflip`, `asym_crop`, `breathing_zoom`, `fps_resample`, `subtle_frame`, `color_balance`), **không tăng `grain_strength` quá mức và giữ `vignette` tắt**. Với các file cũ trong `2_edited` dựng từ công thức yếu, dùng `reject` để rút bỏ và chạy lại `agent2_editor run` nếu `1_raw` còn gốc.
2. **Lớp 2 — Truy nguồn Douyin ở Agent 1 (`ban_ai_source_kol`):** Nếu cùng 1 kênh KOL Douyin lặp lại từ `2` bài dính cờ trở lên dù đã đổi trick mạnh → nhiều khả năng bản gốc bên Trung dùng app làm mịn/ghép mặt quá nặng. Dùng `agent1_scout ban` loại vĩnh viễn KOL đó và bổ sung từ khóa chặn nếu cần.
3. **Lớp 3 — Hãm phanh tạm nghỉ:** Nếu tỷ lệ bài dính cờ `>= 30%`, tạm ngưng đăng `24h` để chờ hạ nhiệt trước khi đăng thử lô mới.

---

## 4. Nhật ký vận hành hằng ngày & Giao tiếp với Chủ dự án (BẮT BUỘC)

- **Ghi nhật ký vấn đề & nguyên nhân hằng ngày:**
  - Mỗi lần chạy `agent4_director run --json` (hoặc `run --no-sync --json`), Python tự lưu file nhật ký ngày tại `data\journals\YYYY-MM-DD.md` và trả khối `daily_journal` gồm danh sách sự cố (`problem`) + lý do xảy ra (`why`) + gợi ý nâng cấp code (`code_hint`).
  - Trong ngày, bất cứ khi nào OpenClaw thấy biểu hiện lạ khi điều phối thực tế *(như trang web tải chậm, phải thử lại nút chọn nhạc, mặt mẫu bị trùng lặp, hay lý do chủ dự án vừa phàn nàn)*, **bắt buộc ghi thêm 1 dòng tiếng Việt ngắn gọn kèm nguyên nhân**:
    ```powershell
    .\.venv\Scripts\python.exe -m src.agent4_director.cli journal --area "<agent1|agent2|agent3|agent4|general>" --note "<Chuyện gì xảy ra — Tại sao xảy ra>" --json
    ```
  - Cuối ngày (hoặc khi chủ dự án quay lại sau 1–2 tuần), chạy `agent4_director journal --days 14 --json` để tổng hợp toàn bộ phễu thực chiến + nguyên nhân lặp lại nhiều nhất cho chủ dự án biết cần sửa code ở đâu.
- **Kỷ luật ngôn ngữ (100% tiếng Việt tự nhiên, đời thường — chỉ nêu số liệu thực tế):**
  - **TUYỆT ĐỐI KHÔNG** để lộ tên biến/cờ JSON kỹ thuật (`weekly_audit`, `possible_dom_drift`, `sec_uid`, `by_trick`...), không bê nguyên ID trick tiếng Anh (`breathing_zoom`, `strip_sei`, `hflip`, `cool_bottom`, `short_6_12s`) vào tin nhắn báo chủ mà phải diễn giải dễ hiểu (*"lật gương + zoom chuyển động nhẹ + xóa chữ ký ẩn + tăng nét"*). Luôn kèm nghĩa tiếng Việt bên cạnh nếu nhắc tên từ khóa tiếng Trung.
