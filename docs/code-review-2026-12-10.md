# Code review PR #7 và các thay đổi sửa lỗi (10/12/2026; lần hai 12/12/2026; lần ba 19/12/2026)

- Phạm vi review: PR #7 `lab-chuan-hoa-web` (merge `b83ae50`, so với `HEAD~1`), `/code-review max`.
- Kết quả review: 15 lỗi (3 quan trọng, 6 có từ trước PR, 6 nhỏ), cộng 5 lỗi nhỏ bị cắt vì giới hạn 15 mục.
- Sửa trên branch `sua-loi-review-pr7`, commit `d31a458`. Review lần hai trên commit đó: mục 7.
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

## 6. Cần xác minh trên máy lab

1. `docker compose exec -T` chuyển EOF của stdin vào `fade.py --wait` trong container (fade.py còn chờ thì tự thoát khi lab.sh đóng FIFO).
2. Một lượt `fault` bình thường (ví dụ `msg4`, `no-reconf`): `fire.txt` có dòng kích hoạt và "signal …", fade xảy ra đúng lúc, `fire_done` không chờ thừa.
3. Ctrl-C giữa `fault e1-pause` và giữa `fault msg4-fb`: CU-UP được unpause, không có fade lạc trong lượt kế tiếp, web hiện ghi chú dừng giữa chừng.
4. `rlf --loss 70` và một fade dài gần 15 s ảo: thu log đủ trong `CAPTURE_MAX` mặc định.
5. `./lab.sh web restart` để server nạp `server.py` mới.

## 7. Review lần hai (12/12/2026)

- Phạm vi: `/code-review max` trên commit `d31a458`. Kết quả: 13 lỗi (3 quan trọng, 1 có từ trước, 9 nhỏ), sửa ở commit kế
  tiếp trên cùng branch. Lúc thử bản sửa lộ thêm một lỗi (#21).
- File đổi: `lab/lab.sh`, `tools/reest_oai/web/server.py`, `tools/reest_oai/web/static/app.js`, `CONTEXT.md`, file này.
- Vì sao lần 1 không thấy #17, #20: docker giả lần 1 là hàm `dc` viết bằng bash, không bắt lại SIGINT như Docker
  Compose. Đã thử với Docker Compose v5.8.1 thật (lệnh chỉ đọc `compose events`): shell bỏ qua SIGINT (`trap ''`) thì
  Compose vẫn thoát 130 khi nhận SIGINT; chạy bằng `setsid` thì không nhận.

| # | Chỗ | Lỗi | Cách sửa |
|---|-----|-----|----------|
| 16 | `lab.sh` `run_cleanup` | Mất SSH (terminal đóng) hoặc stdout/stderr là pipe đã đứt (`2>&1 \| tee` rồi Ctrl-C): `echo >&2` lỗi EIO hoặc nhận SIGPIPE, set -e dừng phần dọn trước khi chép log; web hiện "Đang thu log" mãi (#5 chưa hết). | `run_cleanup` chạy với `set +e`, bỏ qua thêm SIGPIPE. |
| 17 | `lab.sh` `run_cleanup` (e1-pause) | Ctrl-C lần hai trúng lúc `dc unpause` đang chạy: Compose thoát 130 trước khi unpause, bộ hẹn giờ unpause bị kill, CU-UP kẹt pause. | `dc` có chế độ chạy client trong session riêng (`setsid -w`): hàm `dcs`, và `run_cleanup` đặt `dc_setsid=1` cho mọi lệnh dc của nó. Unpause tối đa 3 lần; chỉ kill bộ hẹn giờ khi `dc ps --status running oai-cuup` thấy CU-UP chạy lại, không thì in cảnh báo. |
| 18 | `app.js` `runOutcome` | Run dừng giữa chừng trước khi có phiên hiện "Không re-establish" như một kết luận, kèm câu "CU-CP không nhận RRCReestablishmentRequest nào…". | Nhãn "Dừng giữa chừng"; bỏ câu đó với run `stop=aborted`. |
| 19 | `lab.sh` `capture_end` (có từ trước) | Ghi `until= stop=` và xóa `capture_open` trước khi chép log cuối: Ctrl-C lúc chép thì log cụt mà `params.txt` vẫn `stop=final`, web coi như lượt chạy xong. | Chép log (`collect_run`) trước, ghi `until=` sau cùng. |
| 20 | `lab.sh` fade | `run_cleanup` chờ PID của client `docker compose exec` trên host, client thoát ngay khi Ctrl-C nên không chờ thật; fade.py trong container có thể còn giữ telnet UE khi lab.sh đã thoát. | Mọi client fade.py chạy qua `dcs`. `fade_now`, `switch_cov` chạy trong subshell bỏ qua INT, HUP: Ctrl-C trong lúc fade thì lab.sh dừng khi fade xong (bash chạy trap sau khi lệnh foreground xong), log đường lên vẫn được gộp. Fade nền (`fade_bg`: scenario fallback, du-lost; fault msg4-fb) và fade của fault được `run_cleanup` chờ. |
| 21 | `lab.sh` `run_cleanup` (lộ ra khi thử #20) | Trap chạy giữa lúc một hàm đang chuyển stdout/stderr vào file (`dcs … > fade.txt 2>&1`, `dc logs > cucp.log`): thông báo dọn dẹp và summary ghi vào file đó (đã thấy rơi vào `fade.txt`). | `run_begin` giữ stdout, stderr gốc ở fd 5, 6; `run_cleanup` lấy lại trước khi in hay chép log. |
| 22 | `lab.sh` nhánh aborted | Run dừng giữa chừng thiếu `versions.txt` (tag, commit, cpuset) và `summary.txt`, trái CLAUDE.md mục 5. | Nhánh aborted gọi `collect_run` như lúc thu xong; gộp `fade-ul.txt` vào `fade.txt` như `fire_done`. |
| 23 | `server.py` `fade_dir` | Run baseline (không có `params.txt`) ghi "fade chỉ đường xuống". | Không có `params.txt` thì không có nhãn fade. Mọi run gây sự cố trong `lab/runs` đều có `params.txt`. |
| 24 | `lab.sh` `cmd_rlf` | Giới hạn 15 s ảo cố định nhưng lời báo nói do CAPTURE_MAX: `CAPTURE_MAX=300` vẫn từ chối `rlf 20`, `CAPTURE_MAX=40` lại nhận `rlf 10` (thu log dừng ngay sau fade). | Giới hạn = (CAPTURE_MAX − 20) / 4,5 s ảo, 15 với mặc định 90; lời báo và help ghi theo CAPTURE_MAX đang dùng. |
| 25 | `lab.sh` `cmd_rlf` | `rlf "" --loss 70` bị từ chối, mã cũ dùng 2.0. | Chuỗi rỗng là 2.0. |
| 26 | `app.js` `select` | Màn 1301–1530 px: chọn bản tin chỉ đổi cột bằng chứng, mà cột này nằm dưới sơ đồ, ngoài màn hình. | `revealInspector`: khi cột bằng chứng nằm dưới sơ đồ (≤ 1530 px) và đầu cột còn dưới mép màn hình, cuộn trang vừa đủ để thấy 200 px đầu cột, không đẩy hàng vừa chọn khỏi màn hình (chuột, phím, nút bản tin trả lời). |
| 27 | `lab.sh` help, comment | Khẳng định chưa kiểm trên lab mà không ghi "cần xác minh": Ctrl-C lần nữa vô hại, chờ fade.py xong, 15 s ảo ≈ 70 s. | Viết lại help capture, help rlf và comment, ghi "cần xác minh". |
| 28 | `lab.sh` help capture; file này | "ba điều kiện" nhưng liệt kê bốn (aborted); file này ghi "chưa commit" và "cần xác minh trước khi commit" dù đã commit `d31a458`. | aborted thành đoạn riêng; sửa dòng đầu và tiêu đề mục 6. |

Đã kiểm:

- `bash -n`, `py_compile`, `node --check`, `python3 -m unittest discover -s tools/reest_oai/tests`: qua.
- `lab.sh` với docker giả viết bằng Python, tự cài lại handler SIGINT như Compose. Chạy chính các lệnh `cmd_rlf`,
  `cmd_fault`, `cmd_scenario` trong session riêng, Ctrl-C gửi cả nhóm tiến trình như terminal; so với bản `d31a458`:
  - `rlf`, Ctrl-C lúc fade: thoát 130 sau khi fade xong, `fade.txt` đủ cả dòng đường lên, `stop=aborted rc=130`.
  - `rlf 2>&1 | cat`, Ctrl-C giết cả đầu đọc: mới ghi `stop=aborted rc=130`, đủ log. Cũ: không có `until=`, chỉ còn
    `fade.txt`, `params.txt`, `ping.txt`.
  - Đóng terminal (pty) lúc đang thu: mới `stop=aborted rc=129`, đủ log. Cũ: thoát 1, không có `until=`.
  - `fault e1-pause`, Ctrl-C hai lần cách 0,1 s: mới CU-UP chạy lại (unpause chạy trong session riêng). Cũ: lệnh
    unpause nhận SIGINT, CU-UP còn pause.
  - Ctrl-C lúc chép log cuối: mới chỉ có `stop=aborted`, có `summary.txt`. Cũ: `stop=no_reestab`, thiếu `summary.txt`.
  - `fault msg4`, Ctrl-C lúc fade.py đang fade: mới cả hai fade.py chạy xong, `run_cleanup` chờ, `fade.txt` có dòng
    `UL:`. Cũ: cả hai client nhận SIGINT giữa lúc fade, không chờ.
  - `fault msg4` khớp và không khớp (`CAPTURE_MAX=6`), `scenario fallback` Ctrl-C khi fade nền còn chạy: đúng, không
    còn tiến trình sót. Không file nào trong thư mục run dính output của phần dọn.
  - `rlf`: `""`, `"" --loss 70`, `--loss 70` nhận 2.0; giới hạn 15, 4, 62, 0 s ảo với `CAPTURE_MAX` 90, 40, 300, 20.
- Web (Chromium headless, server thử): run aborted không phiên hiện "Dừng giữa chừng", không còn câu về CU-CP;
  baseline không có nhãn fade; 1280×720, 1366×768, 1440×900: bấm hàng và phím ↓ khi đầu cột bằng chứng dưới mép màn
  hình thì thấy đầu cột, hàng đang chọn vẫn trong màn hình; 1600 px không cuộn; nút bản tin ở kết luận vẫn thấy đầu
  cột: 13/13. 33 mục kiểm của lần 1 trên `lab/runs`: 33/33.

Cần xác minh trên máy lab (thêm vào mục 6):

1. `setsid -w docker compose …`: client fade.py và lệnh của phần dọn không nhận Ctrl-C; Ctrl-C trong lúc `rlf` fade
   thì lab.sh dừng sau khi fade xong, lượt kế tiếp không đụng telnet UE của fade cũ.
2. `fault e1-pause`, Ctrl-C hai lần nhanh: `docker compose ps --status running oai-cuup` thấy CU-UP sau unpause.
3. Tỉ số wall/ảo 4,5 với fade dài (giới hạn của `rlf`).

## 8. Review lần ba (19/12/2026)

- Phạm vi: PR #8 `sua-loi-review-pr7` (merge `9524328`, so với `HEAD~1`), `/code-review max`. Kết quả: 1 lỗi đáng sửa,
  3 lỗi nhỏ. Sửa trên branch `sua-loi-review-pr8`.
- File đổi: `lab/lab.sh`, `lab/fade.py`, `tools/reest_oai/web/server.py`, `CONTEXT.md`, file này.

| # | Chỗ | Lỗi | Cách sửa |
|---|-----|-----|----------|
| 29 | `lab.sh` `fade_now … &`, `fade_armed` | Đóng terminal (SIGHUP cho cả nhóm tiến trình) giết ngay lớp bọc ngoài của fade chạy nền (fallback, du-lost, fault msg4, no-complete, no-reconf, msg4-fb): chỉ subshell bên trong `fade_now` và client `setsid` bỏ qua HUP. `run_cleanup` thấy PID đã mất nên không chờ (#20 chưa hết với HUP): chép log khi kênh còn fade, lab.sh thoát khi fade.py còn chạy; fault: `fade-ul.txt` gộp vào `fade.txt` lúc fade.py phía UE còn ghi, các dòng `UL:` bị ghi đè. Ctrl-C không bị vì tiến trình nền tự bỏ qua INT. | Tiến trình nền được lưu PID khởi động bằng `{ trap '' HUP; …; } &`. |
| 30 | `server.py` `NO_FADE` | `ft-no-drb` bị coi là không fade, nhưng run 20261203T175240Z-ft-no-drb có fade 2 s (chỉ đường xuống). Fault mà dòng kích hoạt không tới (fade.py thoát, không fade) lại hiện nhãn fade. | Bỏ `NO_FADE`: có fade khi `fade.txt` hoặc `fade-cause.txt` có dòng `ploss=` (fade.py in mỗi khi đổi path loss). |
| 31 | `fade.py` `wall_limit` | "60 s cắt mất fade dài hơn khoảng 12 s ảo" là ngoại suy: fade hai chiều dài nhất từng đo 2,17 s ảo, fade 6 s chỉ đường xuống (wall/ảo khoảng 2,5). Trái CLAUDE.md mục 8. | Ghi "ngoại suy; tỉ số với fade dài: cần xác minh". |
| 32 | `lab.sh` `fade_armed` | Comment khẳng định đóng FIFO thì fade.py thấy stdin đóng và thoát, mà mục 6.1 ghi việc này cần xác minh. Trái CLAUDE.md mục 8. | Ghi "cần xác minh" ngay trong comment. |

Đã kiểm:

- `bash -n`, `py_compile`, `node --check`, `python3 -m unittest discover -s tools/reest_oai/tests`: qua.
- Nhãn fade trên 136 run trong `lab/runs`, so với `server.py` cũ: chỉ đổi 20261203T175240Z-ft-no-drb (không có ->
  chỉ đường xuống).
- `lab.sh` trong bản sao lab ở thư mục tạm, docker giả viết bằng Python (bắt lại SIGINT như Compose; fade.py giả in
  `ploss=` và chạy 4 s), SIGHUP hoặc SIGINT gửi cả nhóm tiến trình như terminal; so với bản `9524328`:
  - SIGHUP lúc fade nền đang chạy, `scenario fallback`, `fault msg4`, `fault msg4-fb`: cũ thoát trước khi fade cuối xong
    1,5–2,4 s, `fault msg4` mất hết dòng `UL:`. Mới thoát sau fade cuối 0,5–0,6 s, đủ dòng `UL:`, `stop=aborted rc=129`.
  - Không đổi: Ctrl-C lúc fade nền (`fallback`, `msg4`) vẫn chờ fade xong; `rlf 2` bình thường và SIGHUP lúc fade;
    `msg4`, `msg4-fb`, `cell-change` bình thường; `msg4` không có dòng kích hoạt: hai fade.py thoát "stdin đóng", web
    không hiện nhãn fade; `e1-pause` SIGHUP sau pause: CU-UP được unpause. Không còn tiến trình nào sót.

Đã thử trên máy lab (19/12/2026, sau merge `2e35ae2`): `./lab.sh` chạy trong một pty, đóng pty (như đóng cửa sổ
terminal) giữa lúc fade. Giờ UTC lấy từ log Docker (lệnh telnet `channelmod modify … ploss 10` trả kênh về).

| Run | Đóng pty | Kênh UE, DU về 10 dB | `until=` | lab.sh thoát |
|-----|----------|----------------------|----------|--------------|
| 20261218T192803Z-sc-fallback (sau `rrc ctx_rel_req` 0,5 s) | 19:28:11,77 | 19:28:16,63, 16,75 | 19:28:17,92 | 19:28:35,70, mã 129 |
| 20261218T192921Z-ft-msg4 (2 s sau khi fade đúng lúc bắt đầu) | 19:29:38,28 | 19:29:42,65, 42,72 | 19:29:43,63 | 19:30:02,10, mã 129 |

- Cả hai: lab.sh chờ fade xong rồi mới chép log (`ue.log`, `du.log` của run có lệnh trả kênh), `fade.txt` đủ dòng
  đường lên (4 dòng `UL oai-du:`; 5 dòng `UL:`), `stop=aborted rc=129`, không còn client docker nào trên host lúc
  lab.sh thoát. `fault msg4`: `fire.txt` có dòng kích hoạt và "signal …", fade bắt đầu 0,33 s sau tín hiệu; FIFO đã
  xóa. Mục 6.1 (EOF tới fade.py còn chờ tín hiệu) chưa thử trên lab.
- Sau `fault msg4` dừng giữa chừng, UE kẹt: UE coi mình còn CONNECTED với RNTI mới, DU đã ngừng cấp lịch (UL failure
  lúc fade), 111 s sau DU xin release ("request release after UL failure timer expiry"), ping vẫn không qua; phải
  `down` + `up`. Bốn run `fault msg4` chạy đủ trước đây đều tự hồi sau 15–24 s, khi ping nền còn chạy. Có phải vì
  ping nền dừng ngay sau fade (UE không có dữ liệu đường lên để phát hiện lỗi) không: cần xác minh.
