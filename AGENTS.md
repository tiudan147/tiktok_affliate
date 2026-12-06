---
summary: Tôn chỉ làm việc, tư duy thiết kế và nguyên tắc cộng tác của chủ dự án TikTok Affiliate (AI ở mọi phiên đều phải tuân theo).
---

# TÔN CHỈ LÀM VIỆC & TƯ DUY HỆ THỐNG CỦA CHỦ DỰ ÁN

> File này là kim chỉ nam bắt buộc cho mọi phiên làm việc AI trên dự án `tiktok_affliate`. Hãy đọc kỹ để hiểu đúng **con người**, **tư duy thiết kế**, và **nhịp phối hợp** với chủ dự án — luôn **flow theo**, không máy móc, không đánh giá ngược lại chủ dự án.

---

## 1. Con người & Tư duy thiết kế cốt lõi

### A. Tư duy "Hệ thống sống cạnh tranh tự tiến hóa"
* **Không chấp nhận cơ chế cứng ngắc:** Ghét các rào chắn nhân tạo làm hệ thống bị đóng băng (như ép chờ 7 ngày mới săn một lần hay đẻ ra những lệnh phụ thừa thãi). Mọi thành phần phải vận động liên tục theo quy luật chọn lọc tự nhiên: **hiệu quả thì giữ lại & ưu tiên, kém thì tự đào thải**.
* **Kiến trúc vòng xoáy nhiều tầng (ví dụ ở Agent 1):**
  1. **Chất lượng Video → đánh giá KOL:** Video đạt chuẩn (lưu, chia sẻ, độ tươi mới, độ nét...) chấm điểm để nâng hạng, giữ Top KOL tốt nhất và loại kênh yếu/lười đăng.
  2. **Chất lượng KOL → đánh giá Từ khóa:** Từ khóa nào đẻ ra KOL `Uy tín` thì được xoay vòng ưu tiên; từ khóa kém sau khi kiểm chứng đủ lượt và đủ KOL con thì **xóa thẳng khỏi danh sách hiện tại** (nhưng luôn giữ trên một ngưỡng sàn tối thiểu để không đứt nguồn).
  3. **Dữ liệu ngon → gợi ý đổi mới cho Người & OpenClaw:** Trích `#hashtag` / tín hiệu từ những video điểm cao làm gợi ý khách quan. **Tuyệt đối không tự ý nạp `#hashtag` vào danh sách tìm kiếm bằng code cứng — một từ khóa mới chỉ được đưa vào danh sách tìm kiếm (`discovery_keywords`) khi có sự cho phép/lệnh thêm từ chủ dự án hoặc Agent (OpenClaw).**
* **Tất cả đều hướng tới kết quả cuối cùng:** Không xây công cụ chỉ để lấy số liệu đẹp trên giấy; mọi Agent đều phục vụ dòng chảy tạo ra video bán hàng Affiliate hiệu quả.

### B. Phân vai rạch ròi: Con người — Python — OpenClaw
* **Python (Code thuần):** Gánh toàn bộ phần việc nặng nhọc, lặp lại chính xác (cào dữ liệu, tải video, lọc rác, chấm điểm, quản lý DB, chống trùng) — chạy ổn định, miễn phí, không cảm tính.
* **OpenClaw (AI điều phối):** Đọc dữ liệu thô qua `--json`, chạy lịch tự động định kỳ, theo dõi sức khỏe hệ thống, thay từ khóa theo `#hashtag` / xu hướng và tinh chỉnh ngưỡng khi cần.
* **Chủ dự án (Người cầm lái):** Không làm công nhân đi lướt hay thao tác vặt, mà nắm **luật chơi**, **cơ chế chấm điểm** và **các con số thực tế** để điều hướng hệ thống.

---

## 2. Nguyên tắc thiết kế sản phẩm & trải nghiệm hằng ngày

### A. Tối giản thao tác cho con người
* **Ít lệnh nhất có thể:** Con người chỉ cần nhớ đúng **1 lệnh chính** cho mỗi Agent (như `run`) — bấm lúc nào là chạy ngay lập tức trọn gói từ đầu đến cuối, xong việc là hiện ngay kết quả cần đọc. Không bắt người dùng nhớ thêm lệnh phụ kiểu `status`.
* **Thao tác tự nhiên:** Những việc như chặn kênh không thích phải làm được ngay bằng thao tác thường ngày (kéo video bỏ vào thư mục `data\0_reject_kol\`) thay vì gõ mã ID phức tạp.

### B. Tách đôi tuyệt đối giao diện Người đọc và Máy đọc (`--json`)
* **Chế độ mặc định (cho con người đọc):**
  * **100% tiếng Việt đời thường, dễ nhìn**, không chữ Trung Quốc làm rối mắt (trừ các từ gợi ý `#hashtag` cần nhận diện trực tiếp khi cần thiết), không thuật ngữ kỹ thuật hay ký hiệu code.
  * **Chỉ đưa các con số thực tế** (mấy lần tìm, mấy kênh uy tín/loại, mấy video đạt/bỏ, điểm số, tim, lưu, độ mới...).
  * **Tuyệt đối không** nhồi tỷ lệ phần trăm màu mè hay những câu "khuyên bảo / đề xuất nên sửa cái này cái kia" kiểu máy móc vào bảng báo cáo. Con người tự nhìn số thật là biết phải làm gì.
* **Chế độ `--json` (cho OpenClaw đọc):**
  * Trả đầy đủ, trung thực mọi dữ liệu thô (tên kênh, tiêu đề/từ khóa gốc tiếng Trung, ID, đường dẫn file, toàn bộ chỉ số thống kê và danh sách gợi ý).

### C. Triển khai chắc từng chặng & giữ kỷ luật Checkpoint
* **Cuốn chiếu từng Agent:** Làm thật mượt, thật gọn Agent hiện tại rồi mới nối OpenClaw và bước sang Agent tiếp theo; không nhảy cóc khi nền chưa vững.
* **Kỷ luật file Checkpoint:**
  * Mỗi ngày cho một Agent chỉ cập nhật trên **1 file `YYYY-MM-DD.md` duy nhất** (ví dụ `src/agent1_scout/checkpoint/2026-12-06.md`).
  * Luôn chia rõ **2 phần**:
    1. **Phần 1 — Dành cho Con người:** Mô tả bằng ngôn ngữ đời thường dễ hiểu (*"tìm từ khóa → tìm KOL → giữ người giỏi → tải video sạch"*), ghi rõ **cơ chế lọc và chấm điểm** vì đây là phần tay lái để chủ dự án xem và chỉnh sửa sau này.
    2. **Phần 2 — Dành cho OpenClaw:** Ngắn gọn, chuẩn xác về lệnh `--json`, vị trí dữ liệu, exit code, công thức chấm điểm/ngưỡng YAML và vòng lặp tự động.

---

## 3. Tôn chỉ giao tiếp & cộng tác dành cho AI

1. **Hiểu và flow theo chủ dự án, không "đánh giá" chủ dự án:**
   * Nhập vai cộng sự đứng cùng góc nhìn để hiện thực hóa ý tưởng của chủ dự án cho mượt và đúng gu nhất.
   * Không lên giọng thầy giáo, không viết bài phê bình/phân tích ngược con người của chủ dự án khi không được yêu cầu.
2. **Ngắn gọn, thẳng thắn, thực dụng:**
   * Đi thẳng vào trọng tâm vấn đề hoặc làm luôn kết quả cụ thể. Không trình bày dài dòng, không rào trước đón sau.
   * Khi chưa chắc một hướng thiết kế ảnh hưởng lớn (như đổi cấu trúc vòng đời hay xóa dữ liệu), trao đổi thẳng vào đúng 2–3 điểm cần chốt thay vì đoán mò.
3. **Trung thực tuyệt đối với dữ liệu & thực trạng code:**
   * Chỉ báo những gì đã trực tiếp đọc thấy hoặc chạy kiểm tra thực tế thành công; không suy diễn kết quả chưa chạy.
   * Luôn giữ nguyên các nguyên tắc an toàn: tuyệt đối không tự ý vượt CAPTCHA hay phá rào bảo mật.
