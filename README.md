# project3_5g_rrc_reestablishment_monitor

Giám sát thủ tục 5G RRC Reestablishment trên mô phỏng OpenAirInterface (RFsimulator).

## Chạy lab lần đầu

Chuẩn bị máy Linux có Git, Bash, Python 3, Docker và Docker Compose từ 2.36.0. Máy cần hỗ trợ SCTP và có thiết bị `/dev/net/tun`. Mặc định lab dùng các CPU 1–3. Nếu cần đổi, đặt `OAI_LAB_CPUSET` trước khi chạy `up`.

Từ thư mục gốc dự án, tải mã nguồn OAI và các image rồi khởi động lab.

```bash
lab/lab.sh setup
lab/lab.sh pull
lab/lab.sh up
```

Lệnh `up` hiển thị IP của UE trên `oaitun_ue1`, DU đang phục vụ và kết quả ping tới `192.168.72.135`. Nếu ping thất bại, xem `lab/lab.sh logs` và kiểm tra lại bằng `lab/lab.sh status` trước khi thu log.

Khi ping thành công, thu một lượt bình thường để so sánh, rồi tăng suy hao hai chiều lên 65 dB trong 2 giây mô phỏng.

```bash
lab/lab.sh baseline
lab/lab.sh rlf 2
```

Mỗi lượt được lưu trong một thư mục riêng dưới `lab/runs/`. Chạy `lab/lab.sh web start` rồi mở [trang phân tích](http://127.0.0.1:8765/) trên máy lab. Dùng `lab/lab.sh help scenario` và `lab/lab.sh help fault` để xem các kịch bản khác.

Khi kết thúc, chạy `lab/lab.sh web stop` để tắt trang phân tích và `lab/lab.sh down` để gỡ các container và mạng của lab. Các lượt đã thu vẫn còn trên đĩa.

## Phân tích các lượt đã thu

Từ thư mục gốc, chạy các lệnh sau để phân tích lại `lab/runs/`. Lệnh `stats` dùng Python 3, không cần bật Docker và giữ nguyên log gốc.

```bash
lab/lab.sh stats
lab/lab.sh stats --scenario rlf --fade both --seconds 2 --ramp 0 --timers standard --steps
lab/lab.sh stats --export csv --out ket-qua.csv
lab/lab.sh help stats
```

- **Lượt** là một thư mục thu log. Một lượt có thể không phát sinh Request hoặc có nhiều phiên. `NO_UL_FAILURE` nghĩa là không thấy UL failure hay Request. `UL_SELF_RECOVERY` ghi nhận UL failure rồi RA C-RNTI thành công trên cùng DU, không có Request.
- **Phiên** được phân tích lại từ log gNB. CSV có một dòng mỗi phiên và giữ một dòng cho lượt không có phiên. Khi đếm lượt, lọc `included=True` rồi đếm các giá trị `run` khác nhau. Khi tính phân bố thời gian phục hồi, lọc thêm `outcome=SUCCESS`. CSV chỉ ghi vào file mới.
- **Thời gian** lấy từ đồng hồ monotonic của OAI trên máy. Mốc đầu là lúc CU-CP nhận Request. CFG kết thúc lúc CU-CP nhận RRCReconfigurationComplete. DRB kết thúc lúc PDCP tại CU-UP giao dữ liệu cho SDAP. Thời gian giữ fade và ramp dùng giây mô phỏng RFsimulator. Tải CPU vẫn ảnh hưởng đến số đo.
- **E1 đến muộn** (`E1_LATE`) ghi nhận CU-UP xử lý sau cửa sổ ghép 1 giây của công cụ. Vẫn đo CFG nếu có đủ bằng chứng. Để trống DRB khi chưa xác định được gói qua quãng gián đoạn.
- **RRC hoàn tất, thiếu log gNB** (`RRC_CONFIRMED`) ghi nhận CU-CP nhận cả ReestablishmentComplete và ReconfigurationComplete. Nếu DU thiếu log XER ở #25, chỉ lấy các mốc trực tiếp của cùng UE, cell và giao dịch ở CU-CP. Nếu DU thiếu log debug GTP-U ở #57, vẫn kiểm tra CU-UP nhận gói đúng TEID và kích thước rồi PDCP giao đúng DRB. Các phiên này nằm ngoài nhóm `SUCCESS` khi tính thời gian phục hồi. `validate --issues` vẫn hiện phần bằng chứng thiếu.
- **So sánh** theo phiên bản OAI, CPU, DU, mức suy hao, chiều fade, thời lượng và timer. `--timers standard` chỉ xác nhận log không ghi cấu hình ghi đè. `cpu_source=env` là CPU khai báo ở lượt cũ, `docker` là cấu hình đọc qua Docker. Dùng `--loss`, `--du` và `--cpuset` để lọc tiếp.
- **Ngoại lệ** được gắn cờ khi nằm ngoài khoảng từ Q1 − 1,5 × IQR đến Q3 + 1,5 × IQR trong nhóm tương đồng có ít nhất 4 mẫu. Công cụ giữ các điểm này trong báo cáo. Thời gian từng bước đo từ bằng chứng đầu đến cuối bước. Các bước có thể chồng lấn.
- **Ping** được báo riêng. Khoảng lớn nhất giữa hai phản hồi bỏ sót phần mất liên tục cuối lượt. Công cụ báo chưa thấy ping phục hồi khi đã có phản hồi trước trigger, ít nhất 4 gói cuối chưa được trả lời và im lặng ít nhất 1 giây. Log cũ dùng `until` để ước tính lúc dừng ping.

## Đối chiếu gNB với UE trên terminal

Chỉ lệnh `validate` chạy cả hai bộ đọc. Lệnh này đọc lại log từ đĩa, dùng được khi lab đã tắt và không ghi báo cáo. Chạy từ thư mục gốc dự án.

```bash
lab/lab.sh validate
lab/lab.sh validate --issues
lab/lab.sh validate 20261203T172617Z-ft-no-reconf
lab/lab.sh validate --runs /duong/dan/toi/runs --issues -v
```

Mặc định công cụ quét toàn bộ `lab/runs/`. Khi chọn một lượt theo tên hoặc đường dẫn, terminal in từng phép kiểm và từng dòng bằng chứng theo thời gian. Dùng `-v` để xem mức chi tiết đó cho nhiều lượt. `--issues` ẩn các dòng khớp và hai trường hợp chỉ kiểm chứng được một phần do không có UL failure hoặc E1 đến muộn. Bảng tổng kết vẫn tính tất cả các lượt đủ dữ liệu.

1. `reest_oai.py` phân tích log gNB như khi chạy bình thường.
2. `ue_validator.py` tự dựng từng lần thử từ `ue.log`, bắt đầu ở dòng `Initiating RRC re-establishment`. UE về IDLE, bắt đầu Setup mới hoặc khởi tạo lại đều kết thúc lần thử trước.
3. `validation_report.py` ghép từng lần thử tối đa một lần theo thời gian monotonic và C-RNTI. Công cụ kiểm tra nguyên nhân, PCI đích, RNTI mới, DRB và thứ tự các mốc gửi/nhận khi có bằng chứng. Dung sai thứ tự là 3 ms, giống bộ đọc gNB.
4. Trong lab một UE, nếu DU thấy mất UL nhưng không có Request re-establishment, `IDLE_THEN_SETUP` cho biết UE cùng C-RNTI đã về IDLE rồi tạo SetupRequest mới và CU-CP nhận SetupRequest. Sự kiện này không tăng số lần UE khởi tạo re-establishment.
5. `RA_FAILED_NO_MSG3` cho biết UE đã mã hóa Request, hết cửa sổ nhận RAR và báo RA thất bại với cùng C-RNTI. Chưa thấy Msg3 trong lần thử đó. Nếu UE thử lại, công cụ giữ riêng từng lần và chỉ ghép Request ở CU-CP với lần tương ứng. Lần thử thiếu phiên gNB vẫn hiện trong `--issues` với nhãn `PARTIAL`.
6. `NO_NEW_ATTEMPT` dùng cho đợt mất UL ở RNTI mới của lần thử trước. Sau cửa sổ quan sát 15 giây, log UE vẫn có mẫu CONNECTED cùng RNTI và không có lần khởi tạo mới xen giữa. Nhãn này chỉ giải thích một phần kết quả `NO_REESTABLISHMENT`. Cần kiểm tra riêng đường dữ liệu.

| Nhãn | Cách đọc |
|---|---|
| `MATCH` | Các mốc UE quan sát được phù hợp với kết luận gNB. Một lần thất bại ở Msg4 cũng có thể khớp với T301 hết hạn. |
| `PARTIAL` | Chỉ kiểm chứng được một phần, ví dụ UE đã tạo CFG Complete nhưng không thấy được trao đổi E1. |
| `PEER_DIFFERENCE` | Hai phía ghi nhận khác nhau, ví dụ UE đã nhận Msg4 nhưng DU chưa nhận ACK. Kiểm tra đường truyền và log hai phía. |
| `REVIEW` | Cần kiểm tra parser, ví dụ CU-CP nhận Complete sau bước parser dừng do thiếu bằng chứng. |
| `MISMATCH` | Có bằng chứng mâu thuẫn về định danh, nhánh RRC hoặc thứ tự thời gian. |
| `INCONCLUSIVE` | Thiếu bằng chứng, ghép phiên không rõ ràng hoặc lượt thu không hợp lệ. |

Số phiên gNB, số lần UE khởi tạo và số dòng đối chiếu có thể khác nhau. Ví dụ UE có thể hết T311 trước khi gửi Request. Một lượt không có phiên gNB vẫn có dòng đối chiếu. Tỷ lệ ghép Request đo mức độ tìm được lần khởi tạo tương ứng. UE không xác nhận được thời điểm CU-UP giao dữ liệu cho SDAP. Kết quả đối chiếu chỉ giúp điều tra, không thay đổi kết luận gNB.

Mã thoát 1 báo có `MISMATCH` hoặc lỗi phân tích, 2 báo tham số hay đường dẫn không hợp lệ. Mã 0 vẫn có thể có `REVIEW`, chênh lệch giữa hai phía hoặc lượt chưa đủ bằng chứng.

## Dữ liệu lưu và cách nạp lại mã

- Lượt mới chỉ lưu log gốc và thông tin thí nghiệm, gồm phiên bản, tham số và lý do dừng thu. Kết luận tạm của `--check` dùng để quyết định thời điểm dừng. Các lượt cũ được giữ nguyên. Công cụ bỏ qua `summary.txt` và trường `last_check` cũ.
- Mỗi lần chạy analyzer, `stats` hay `validate` đều dùng phiên bản code đang có. Chỉ khi chủ động dùng `--log` của analyzer hoặc `--out` của `stats` mới có file báo cáo riêng. Phân tích lại không khôi phục được các dòng nằm ngoài cửa sổ thu ban đầu.
- Mỗi lần gọi `lab/lab.sh web start`, web nạp lại mã và quét toàn bộ lượt trước khi sẵn sàng. Nếu web đang chạy, lệnh này khởi động lại tiến trình của lab nên trang sẽ gián đoạn ngắn. Kết quả chỉ giữ trong RAM. `lab/.web/` chứa PID và log vận hành máy chủ. Web chỉ dùng log gNB để kết luận phiên, không chạy validate.

## Thu lượt mới và kiểm thử

`lab/lab.sh rlf`, `scenario` và `fault` khóa lượt chạy đồng thời bằng `flock`. Lab kiểm tra phản hồi ping sau 2 giây trước khi gây sự cố. Lượt lỗi kiểm tra ping, lỗi gây sự cố, lỗi phân tích, dừng giữa chừng hoặc chưa đủ log bị loại khỏi mẫu. Xem `lab/lab.sh help capture` để biết các mốc dừng.

Để kiểm thử định dạng log, cần có mã nguồn OAI ở `lab/upstream/openairinterface5g` từ bước `setup`. Chạy bộ kiểm thử từ thư mục gốc.

```bash
python3 -m unittest discover -s tools/reest_oai/tests
```
