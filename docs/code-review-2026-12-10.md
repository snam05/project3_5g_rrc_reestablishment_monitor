# Code review PR #7 và các thay đổi sửa lỗi (10/12/2026)

- Phạm vi review: PR #7 `lab-chuan-hoa-web` (merge `b83ae50`, so với `HEAD~1`), `/code-review max`.
- Kết quả review: 15 lỗi (3 quan trọng, 6 có từ trước PR, 6 nhỏ), cộng 5 lỗi nhỏ bị cắt vì giới hạn 15 mục.
- Sửa trên branch `sua-loi-review-pr7`, **chưa commit**.
- File đổi: `lab/lab.sh`, `lab/fade.py`, `tools/reest_oai/web/server.py`, `tools/reest_oai/web/static/app.js`,
  `tools/reest_oai/web/static/style.css`, `CONTEXT.md`.
- Trên máy lab thật: **cần xác minh**. Phần `lab.sh` mới chỉ thử bằng docker giả (stub), không chạy `./lab.sh` trên lab.

## 1. Lỗi quan trọng (do PR #7 gây ra)

| # | Chỗ | Lỗi | Cách sửa |
|---|-----|-----|----------|
| 1 | `app.js:218` | Ghi chú chiều fade chỉ hiện khi `fade_ul=0`. 31 run trước 4/12 (chỉ đường xuống, không có khóa `fade_ul`) trông như mặc định hai chiều; `FADE_UL=0 scenario ul-only` ghi sai "chỉ đường xuống"; reestab, e1-pause (không fade) cũng bị ghi. Trái CLAUDE.md mục 5. | `server.py` thêm `fade_dir()` → trường `fade` của run: `both`, `dl` (có cả run thiếu `fade_ul`), `ul` (sc-ul-only), `None` (sc-reestab, ft-e1-pause, ft-no-drb). `app.js` luôn hiện "fade hai chiều", "fade chỉ đường xuống" hoặc "fade chỉ đường lên". |
| 2 | `server.py:69` | `run_kind` gọi `float()` không bắt lỗi: một run rlf có `seconds=--ramp` (lab.sh cũ) làm `/api/runs` trả 400, ẩn mọi run. | `_num()` trả `None` khi không phải số, giá trị đó hiện nguyên văn. |
| 3 | `lab.sh:447` | `fault e1-pause`: Ctrl-C lần hai trong lúc dọn dẹp thoát trước `dc unpause`, mà bộ hẹn giờ unpause đã bị kill: CU-UP kẹt pause. | `run_cleanup` gỡ trap ngay đầu (`trap '' INT HUP TERM`), unpause trước mọi việc khác, rồi mới kill bộ hẹn giờ. Luôn unpause khi lệnh là e1-pause (không xét mã thoát). |

## 2. Lỗi có từ trước PR

| # | Chỗ | Lỗi | Cách sửa |
|---|-----|-----|----------|
| 4 | `lab.sh:591` (`fade_armed`, `fire_when`, `fire_done`) | Tiến trình đọc FIFO (`fade.py --wait`) thừa kế đầu ghi của chính FIFO nên không bao giờ thấy EOF. `fire_done` và `run_cleanup` chỉ kill subshell bọc ngoài. Hệ quả: `fault no-reconf` treo mãi nếu dòng log không xuất hiện; sau khi dừng giữa chừng, grep và fade.py mồ côi có thể bắn fade 2 s vào lượt chạy kế tiếp. | Tiến trình đọc chạy với `7>&- 8>&-` (cả `fade_now` nền của msg4-fb). `fire_when` chạy trong nhóm tiến trình riêng (`setsid bash -c`, `timeout --foreground`), gửi tín hiệu xong thì `kill 0` cả nhóm. Thêm `fire_stop` (kill cả nhóm). `fire_done` chờ tín hiệu tối đa `CAPTURE_MAX`, lệnh gây sự cố lỗi thì không chờ. `run_cleanup` không kill fade.py mà đóng FIFO: fade.py còn chờ thì tự thoát "stdin đóng, không fade", đã nhận tín hiệu thì chờ chạy xong (tối đa 30 s), đúng CLAUDE.md mục 7. |
| 5 | `lab.sh:437` | Lượt bị dừng sau khi đã bắt đầu thu: `params.txt` không có `until=`, web hiện "Đang thu log" mãi; thư mục `/tmp/tmp.*` bị bỏ lại. | Biến toàn cục `capture_tmp`, `capture_open`, `capture_since`. `run_cleanup` xóa thư mục tạm, chép log tới lúc dừng vào thư mục run, ghi `until=… stop=aborted rc=<mã>`. Web hiện ghi chú "lab.sh dừng giữa chừng…". |
| 6 | `lab.sh:97` (`switch_cov`) | Với `FADE_UL=0`, cell-change, crossfade, ping-pong, rel-old-du không đổi đường lên: oai-du2 vẫn đỗ ở 65 dB từ lúc up, DU mới không nghe được UE. | Thêm `need_ul_switch`: các kịch bản này dừng ngay với `FADE_UL=0` (trước khi động vào lab), kèm lý do. Cập nhật `help env` và `CONTEXT.md`. |
| 7 | `app.js:631` (`showLog`) | Đoạn log mở ra không cuộn tới dòng tô sáng (`offsetTop` tính từ phần tử định vị, không phải `<pre>`). | Tính theo `getBoundingClientRect()` của dòng và của `<pre>`. |
| 8 | `app.js:410` | Khi đang thu một lượt, SSE cứ 2 s vẽ lại run đang xem: sơ đồ về đầu, đoạn log và "Mã OAI" đóng lại. | `openRun(..., refresh)`: JSON của run không đổi thì không vẽ lại; có đổi thì vẽ lại giữ vị trí cuộn (`keepScroll` truyền qua `renderDetail` tới `renderLadder`). |
| 9 | `app.js:179` (`openRun`) | Bấm run A rồi nhanh run B: kết quả muộn của A đè lên B. | Sau `await` kiểm `state.runName !== name` thì bỏ kết quả. |

## 3. Lỗi nhỏ

| # | Chỗ | Lỗi | Cách sửa |
|---|-----|-----|----------|
| 10 | `lab.sh:461` | `rlf 0`, `rlf 600` qua bước kiểm, tạo run rác. `rlf --loss 70` báo "số giây phải là số" dù cú pháp ghi `[giây]` không bắt buộc. | Tham số đầu là số giây chỉ khi không bắt đầu bằng `--` (bỏ trống: 2.0). Kiểm `giây > 0` và `giây + 2 × ramp ≤ 15` s ảo (`RLF_MAX_S`) trước `run_begin`. Thêm `num_cmp` (so số thực bằng awk). |
| 11 | `app.js:433`, `app.js:339` | Thanh cuộn thường (không overlay): sơ đồ bản tin rộng hơn khung khi chuyển "Cả phiên"; sơ đồ 21 bước 996 px trong khung 989 px ở màn 1280 px. | `.ladder { scrollbar-gutter: stable }`. Sơ đồ 21 bước đo lại sau khi vẽ, khung hẹp đi thì vẽ lại một lần; cột tối thiểu 54 → 53 px. ResizeObserver xét riêng từng khung (theo dõi cả `#ladder`), khung hẹp đi dù 1 px là vẽ lại. |
| 12 | `app.js:472`, `style.css` | Màn 1301–1540 px: sơ đồ bản tin còn ~690 px, nhãn đầu cột và giờ ở lề chạm lifeline. | `.work` cột sơ đồ tối thiểu 860 px; điểm ngắt cột bằng chứng xuống dưới đổi 1300 → 1530 px. |
| 13 | `app.js:471` | Đầu cột giờ luôn ghi "từ t_req", nhưng phiên không có t_req tính từ t_ul_fail. | `server.py` gửi `t_ref_name`; `app.js` ghi "từ t_req" hoặc "từ t_ul_fail". |
| 14 | `lab.sh:48` | Danh mục ghi du-lost "dừng ở bước 10", tool báo `FAILED_AT_STEP_15` (#36). | Sửa thành "bước 15". Không sửa `CONTEXT.md:122` vì nhóm dòng 2/12 đã ghi rõ là đánh số theo bản 15 bước cũ. |
| 15 | `server.py:373` | `lab/runs` là symlink hoặc `--runs` trỏ chỗ khác: mất tiêu đề mọi kịch bản, không báo gì. | Tìm `lab.sh` theo vị trí của `server.py` (`HERE.parents[2]/lab/lab.sh`); không đọc được file hoặc không thấy `catalog()` thì in cảnh báo ra stderr. |

## 4. Năm lỗi nhỏ bị cắt khỏi danh sách review

| Chỗ | Lỗi | Cách sửa |
|-----|-----|----------|
| `server.py:71-74` | So số dạng chuỗi: `--ramp 0.00` vẫn hiện "yếu dần/mạnh dần 0 s", `--loss 65.0` hiện "65.0 dB"; mức mặc định 65 viết cứng. | So bằng số; `LOSS_DB` đọc từ `lab.sh`; loss cũng ghi dấu phẩy như số giây. |
| `app.js:167/215` | Server chạy từ trước khi cập nhật không gửi `title`: tiêu đề trống. | `runTitle(r)` = `title`, không có thì nhãn thư mục. |
| `lab.sh:851`, `fade.py` | Help hứa (0, 600) s nhưng giới hạn 60 s đồng hồ máy của fade.py cắt fade dài hơn khoảng 12 s ảo. | Giới hạn của `lab.sh rlf` là 15 s ảo (xem #10). `fade.py`: `wall_limit()` = 60 + 10 × số giây ảo. |
| `lab.sh:856` | "rlf 0.3 quá ngắn" dựa trên một run chỉ fade đường xuống. | Ghi thêm "(n=1, fade chỉ đường xuống)". |
| `lab.sh:637`, `:404` | `fade_pid`, `fade_ul_pid` là `local`, set -e làm mất trước `run_cleanup`; comment ghi sai là SIGINT làm mất biến local. | Chuyển thành biến toàn cục, `fire_done` xóa sau khi xong; sửa comment (set -e gỡ hàm trước trap EXIT). |

## 5. Đã kiểm thế nào

- `bash -n lab/lab.sh`, `py_compile` cho `fade.py` và `server.py`, `node --check app.js`.
- `python3 -m unittest discover -s tools/reest_oai/tests`: qua.
- `server.py` với run giả có `seconds=--ramp`, `ramp_s=0.00`, `loss_db=65.0`: không lỗi, hiện "fade --ramp s" và "fade 2 s".
- Web (server thử cổng 8799 trên `lab/runs` thật, Chromium headless, thanh cuộn thường): 33/33 mục qua.
  - Bề rộng 1280, 1366, 1440, 1500, 1530, 1531, 1600, 1920, 2560 px, cả "Bước này" và "Cả phiên": không cuộn ngang, nhãn đầu cột không chồng, giờ ở lề không chạm lifeline UE; đổi cỡ cửa sổ qua điểm ngắt mà không tải lại trang cũng vậy.
  - Nhãn fade: 20261202T161701Z-rlf-split "chỉ đường xuống", 20261204T203425Z-rlf-split "hai chiều", 20261202T140259Z-sc-reestab không có nhãn.
  - 20261202T140820Z-sc-idle: "từ t_ul_fail".
  - 20261204T200956Z-sc-cell-change bước 20 #54, `du.log:951`: dòng tô sáng nằm trong khung ở 1600 và 1200 px.
  - Race (A trễ 1,5 s): trang hiện run bấm sau. SSE làm mới run không đổi: giữ cuộn và đoạn log đang mở.
- `lab.sh` với docker giả (`docker logs` in dòng khớp hoặc không khớp, `dc exec` đọc stdin như `fade.py --wait`):
  - Khớp: cả hai fade.py nhận "go", `fire_done` xong sau 2 s.
  - Không khớp (`CAPTURE_MAX=3`): fade.py thoát "stdin đóng, không fade", `fire_done` xong sau 4 s, không treo.
  - `die` giữa chừng: fade.py tự thoát, FIFO bị xóa, không còn tiến trình docker/grep/timeout nào sót.
  - e1-pause, Ctrl-C hai lần cách 0,3 s và 1,2 s: vẫn unpause, chép log, ghi `stop=aborted rc=130`.
- `rlf`: `""`, `2`, `6`, `--loss 70`, `--ramp 1.5`, `1 --ramp 1.5` được nhận; `0`, `600`, `16`, `0.5 --ramp 7.5`, `abc`, `2 --bad`, `2 --loss` bị từ chối trước khi động vào lab. `FADE_UL=0` với `scenario cell-change`, `fault rel-old-du` bị từ chối.

## 6. Cần xác minh trên máy lab trước khi commit

1. `docker compose exec -T` chuyển EOF của stdin vào `fade.py --wait` trong container (fade.py còn chờ thì tự thoát khi lab.sh đóng FIFO).
2. Một lượt `fault` bình thường (ví dụ `msg4`, `no-reconf`): `fire.txt` có dòng kích hoạt và "signal …", fade xảy ra đúng lúc, `fire_done` không chờ thừa.
3. Ctrl-C giữa `fault e1-pause` và giữa `fault msg4-fb`: CU-UP được unpause, không có fade lạc trong lượt kế tiếp, web hiện ghi chú dừng giữa chừng.
4. `rlf --loss 70` và một fade dài gần 15 s ảo: thu log đủ trong `CAPTURE_MAX` mặc định.
5. `./lab.sh web restart` để server nạp `server.py` mới.
