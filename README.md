# TikTok Affiliate Automation

Hệ thống 3 Agent tự động tìm nguồn video trên Douyin theo từng ngách/định hướng, xử lý bản quyền/bản địa hóa, và đăng lên TikTok (sẵn sàng tích hợp OpenClaw).

## Cấu trúc dự án

- `config/` — File cấu hình (`scout.yaml`: định hướng ngách, từ khóa, luật lọc, ngưỡng vòng đời KOL)
- `data/` — Kho lưu trữ theo dòng chảy: `0_reject_kol/` (thả video vào đây để chặn KOL), `1_raw/` → `2_edited/` → `3_published/` và `db/` (SQLite)
- `src/` — Mã nguồn chia 3 phần: `agent1_scout/`, `agent2_editor/`, `agent3_publisher/` + `common/`
- `openclaw/` — Cấu hình điều phối OpenClaw (tích hợp sau khi hoàn thiện code lõi)
- `tests/` — Kiểm thử tự động

## Agent 1 — Sử dụng hằng ngày qua CLI

```powershell
# Lần đầu tiên (chỉ làm 1 lần): mở Chrome đăng nhập Douyin giữ phiên
.\.venv\Scripts\python.exe -m src.agent1_scout.cli auth

# Chạy tự động hằng ngày (chặn KOL trong 0_reject_kol -> dọn kênh cũ -> săn KOL mới nếu thiếu -> quét & tải video + xem bảng Từ khóa & Kênh KOL)
.\.venv\Scripts\python.exe -m src.agent1_scout.cli run
```

### Chặn KOL không thích
- **Bằng chuột:** Kéo file `.mp4` từ `data/1_raw/` sang `data/0_reject_kol/` → lần `run` kế tiếp tự chặn vĩnh viễn KOL đó và dọn file.
- **Bằng lệnh:** `.\.venv\Scripts\python.exe -m src.agent1_scout.cli ban "<ID_video | file_mp4 | ten_kol | sec_uid>"`
