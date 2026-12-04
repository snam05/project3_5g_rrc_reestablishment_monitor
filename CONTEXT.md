# CONTEXT

Toàn bộ bối cảnh dự án tính đến 25/11/2026, để Claude Code (local) đọc và hỏi đáp tiếp. Cập nhật file này sau mỗi thay đổi đáng kể.

## 1. Đề tài

- Project 3, IT2 HUST. Người làm: Nam. Hạn bàn giao **21/12/2026**.
- Sản phẩm: **giám sát quy trình RRC Reestablishment** trên lab OpenAirInterface 5G SA (RFsimulator): gây RLF có kiểm soát, thu log, gộp log thành một luồng Reestablishment hoàn chỉnh, đo thời gian phục hồi.
- Giảng viên **không đưa yêu cầu hay hướng dẫn nào**: phạm vi và tiêu chí do Nam tự đặt, nên phải chọn mục tiêu trình bày và bảo vệ được.
- 25/11/2026 Nam chọn **đi theo hướng của PDF** `docs/huong-dan-lab-oai-reestablishment.pdf`. Lộ trình chi tiết: [docs/HUONG-DAN-TRIEN-KHAI.md](docs/HUONG-DAN-TRIEN-KHAI.md). Nam sẽ hỏi theo số mục của file đó (ví dụ "làm 3.4").

## 2. Yêu cầu Nam đã nêu (23/11/2026)

- Trước hết **hiểu cách OAI hoạt động** và các thành phần mô phỏng, đủ để trả lời khi bảo vệ.
- **Kịch bản tái hiện được**: chạy lại cùng cấu hình ra cùng chuỗi sự kiện.
- **Kịch bản suy hao ngẫu nhiên**, sinh từ seed ghi lại được.
- **Kiểm tra UE có attach lại được không** sau mất kết nối; phân loại: Reestablishment thành công / fallback RRCSetup rồi đăng ký lại / mất hẳn.
- **`drb_recovery_ms` nằm trong phạm vi** ("tôi sẽ thêm drb recovery"). Nếu build gNB sửa mã trễ quá 6/12 thì chỉ báo `cfg_recovery_ms`, để trống `drb_recovery_ms`.
- Muốn có **website** giám sát (chọn kịch bản/seed, chạy, timeline UE/gNB, kết quả từng lần thử). Chưa chốt có giữ website trong lịch hay không (xem mục 8).
- Thích sơ đồ **đầy đủ khối và bản tin, có nhãn nguồn** (3GPP / OAI); không thích bản rút gọn.
- Ưu tiên tài liệu và sơ đồ vẽ sẵn của OAI (`doc/RRC/rrc-dev.md`) trước khi tự suy từ mã.

## 3. Lab mô tả trong PDF (tài liệu tham khảo)

Repo hiện là **project trống**: chưa triển khai gì, chưa chốt cấu trúc thư mục. Mục này tóm tắt lab mà PDF mô tả, làm cơ sở để triển khai.

- OAI RAN tag `2026.w47`, commit `75d439de6f4fb37c7e53b21774273f172f18cecb` (mã và image gNB/UE cùng tag). Core OAI CN5G `v2.2.2`, `mysql:9.6`.
- Máy PDF dùng để kiểm chứng: Ubuntu 26.04 arm64, 4 CPU, Docker 29.10.0, Compose 5.8.0, `OAI_LAB_CPUSET=1-3`. Máy lab của Nam: chưa xác định.
- PDF dùng các file `lab/versions.env`, `lab/compose.lab.yaml`, `lab/lab.sh`, `lab/fade.py` (mã đầy đủ ở phụ lục PDF §11.3). Trong repo, `compose.lab.yaml` (gNB monolithic) đã bỏ; lab chỉ chạy chế độ tách bằng `lab/compose.split.yaml`.
- 9 container (UE, CU-CP, CU-UP, DU, AMF, SMF, UPF, MySQL, ext-dn): `oai-nr-ue` .71.150, `oai-cucp`, `oai-cuup`, `oai-du` (tách; IP cần xác minh bằng `lab.sh compose config`), `oai-amf` .71.132, `oai-smf` .71.133, `oai-upf` .71.134/.72.134, `mysql` .71.131, `oai-ext-dn` 192.168.72.135. UE pool 12.1.1.0/24 (DNN `oai`).
- Gây RLF: `fade.py` qua telnet 127.0.0.1:9090 trong UE, `channelmod modify 0 ploss 65` trong 2,0 s ảo (đếm bằng `rfsimu vtime`), rồi về 10 dB. Chỉ suy hao downlink.

### Kết quả PDF ghi lại (22/11/2026, chưa chạy lại)

| Run (`lab/runs/…`) | RNTI cũ → mới | t_rrc−t_req | t_cfg−t_req | mất ping |
|---|---|---|---|---|
| `20261122T053947Z-baseline` | | | | ping 10/10 |
| `20261122T054006Z-rlf` | e513 → dc52 | 164,750 ms | 222,500 ms | 5,533 s |
| `20261122T054109Z-rlf` | dc52 → 22e4 | 160,368 ms | 218,715 ms | 5,531 s |
| `20261122T054146Z-rlf` | 22e4 → a307 | 160,472 ms | 220,349 ms | 5,497 s |

Cả 3 ca: 65 dB, 2,0 s ảo, RLF qua lỗi random access (không phải T310), không có fallback `RRCSetup` hay `T311 expired`.

## 4. Đánh giá lab trong PDF (23/11/2026)

Mạnh: lab chạy lặp lại, phiên bản/image/hash ghim khớp; baseline + 3 ca RLF đủ chuỗi Reestablishment; chỉ số định nghĩa chặt; PDF 35 trang nối log với hàm OAI và 3GPP.

Yếu:
1. Chưa có tool phân tích, kịch bản có tên, suy hao ngẫu nhiên, website.
2. `drb_recovery_ms` chưa đo được, cần sửa mã gNB (`deliver_sdu_drb()`).
3. 3 ca cùng một đường (lỗi RA, 65 dB, một UE), kết quả gần giống nhau; chưa có fallback `RRCSetup` hay T311.
4. Số đo là thời gian máy dưới giới hạn CPU; RFsim lệch thời gian thực (2 s ảo ≈ 3,7 s thực), nên chỉ có nghĩa "trong điều kiện lab".
5. Telnet UE crash nếu client đóng socket trước khi đọc tới prompt (`lab/runs/20261122T060434Z-telnet-crash/`).

Hướng xử lý: báo số kèm điều kiện lab; ưu tiên thêm ca T311/fallback và kịch bản seed để đa dạng.

## 5. Phát hiện từ mã OAI 2026.w47

Đã đọc `rrc_gNB.c`, `rrc_UE.c`, `rrc_timers_and_constants.c`, `mac_rrc_dl_handler.c`, `f1ap_du_rrc_message_transfer.c`, và `doc/RRC/rrc-dev.md` (đọc qua raw.githubusercontent.com; gitlab.eurecom.fr bị chặn từ cloud).

- `rrc_handle_RRCReestablishmentRequest()` có 4 nhánh: A cùng cell/DU (PCI trùng); B khác DU (PCI khác và assoc_id khác); C quay về cell nguồn khi đang handover (rollback); D PCI khác cùng DU thì fallback RRCSetup ("too fast movement"). Có 7 điều kiện fallback và 3 điều kiện bỏ qua im lặng. Không có nhánh Xn/inter-gNB.
- Lab là intra-gNB, 1 CU-CP, 1 CU-UP, 2 DU (mỗi DU một cell): cùng cell đi nhánh A, khác cell đi nhánh B. Nhánh D (khác cell cùng DU) không xảy ra được trên OAI w47, xem bên dưới.
- UE chỉ tự phát cause `otherFailure` và `handoverFailure`.
- gNB phát hiện mất UE bằng PUSCH DTX; `UL_FAILURE_TIMEOUT` ≈ 30 s thì F1 Release Request → NGAP release. UE quay lại sau đó sẽ bị fallback (cách tạo ca fallback).
- CellGroupConfig lỗi dùng cause `otherFailure` thay vì `reconfigurationFailure`. T311 dừng ngay khi giải được MIB. Tìm cell chỉ cùng tần số. PDCP AM re-establish không phát lại SDU (khác TS 38.323 §5.1.2).
- Lab chạy tách CU-CP/CU-UP/DU nên F1AP/E1AP đi qua SCTP thật (xem log debug trong `lab/runs/*-rlf-split`). CU hỏi CellGroupConfig bằng F1AP UE Context Modification. Fallback gửi NGAP UE Context Release Request.
- Khác biệt `rrc-dev.md` so với mã: (1) doc vẽ E1AP Bearer Context Modification ngay sau RRCReestablishmentComplete, còn mã gửi trong `rrc_gNB_generate_dedicatedRRCReconfiguration()` sau F1 Response; (2) doc vẽ reconfigCellGroup cho cả hai nhánh DU, mã chỉ làm khi tìm thấy UE cũ; (3) doc không vẽ F1 Release Command tới DU cũ.
- Log đủ cho F1AP/E1AP hai phía chỉ bằng cấu hình (`lab/compose.split.yaml`, 2/12): `--log_config.ASN1_debug 1` ở CU-CP và DU làm `f1ap_decode_pdu()` in XER mọi PDU F1AP nhận được, `e1ap` in XER encode/decode ở CU-CP; NGAP debug ở CU-CP in XER NGAP gửi đi; `gtpu_log_level debug` ở DU in G-PDU F1-U gửi lên CU-UP. Không có XER thì DU nhận DLRRCMessageTransfer / UEContextModificationRequest chỉ in `SCTP_DATA_IND`, không tên bản tin.
- Thứ tự thật trong mã (khác `rrc-dev.md`): F1 UEContextModification (GNB-DUConfigurationQuery) → Response có CellGroupConfig → RRCReconfiguration song song E1 BearerContextModification (`pDCP-Reestablishment`) → RRCReconfigurationComplete → F1 UEContextModification (RRCReconfigurationCompleteIndicator) → DU re-establish RLC LCID 2, 4.
- `oldgNB-DU-UE-F1AP-ID` trong F1 DLRRCMessageTransfer bằng C-RNTI cũ; DU UE ID = RNTI mới. RLC in UE ID dạng thập phân.
- Sau re-establishment, gói DRB UL đầu tiên tới CU-UP phải chờ t-Reordering của PDCP (~100 ms) mới giao SDAP, nên `drb_recovery_ms` gồm cả khoảng này.
- Lab 2 DU (2/12): thêm `oai-du2` (gNB_DU_ID 0xe01, cell 87654321, PCI 1, cùng `earfcn_dl=641280`, F1-C 192.168.72.4, F1-U 192.168.73.4 trên `f1u-1-net` dùng chung CU-UP, ue-net 192.168.78.3). UE là server rfsim, kênh tạo theo thứ tự DU nối vào: `rfsimu_channel_ue0` = DU, `ue1` = DU2 (lúc lên đặt 65 dB). `lab.sh scenario cell-change` đổi vai hai kênh (`fade.py --switch`).
- Nhánh B (khác DU) chạy thật: CU-CP in `Reestablishment request received (PCI 1) and UE was attached to cell 0` (rrc_gNB.c:1581), `Re-establishment on different DU` (1679), `releasing old DU immediately` (1704) → F1 UEContextReleaseCommand (proc 6) tới DU cũ; DU mới báo `old gNB-DU UE F1AP ID ... has no matching UE-associated F1-connection` (mac_rrc_dl_handler.c:1150), ở nhánh B là bình thường. Sau ReestablishmentComplete CU-CP gửi F1 UEContextSetupRequest (proc 5, `rrc_f1_ue_context_setup_for_target_du` rrc_gNB.c:4331) thay cho UEContextModification có query. CU-CP gửi **hai** E1 BearerContextModification đều có `pDCP-Reestablishment` (`cuup_notify_reestablishment` rrc_gNB.c:1187, gọi từ xử lý UE Context Setup Response và từ dựng RRCReconfiguration 1102); CU-UP re-establish DRB 1 hai lần rồi `Update tunnel ... remote 192.168.73.4`. Bản thứ hai có thừa không: cần xác minh với upstream.
- Khác cell cùng DU: chuẩn cho phép (TS 38.401: một gNB-DU phục vụ một hoặc nhiều cell, một cell chỉ thuộc một DU; F1 Setup tối đa `maxCellingNBDU` = 512 cell), OAI có nhánh fallback RRCSetup cho trường hợp này (rrc_gNB.c:1719, "too fast movement"). Nhưng OAI 2026.w47 mỗi DU chỉ chạy một cell (`gnb_config.c:617`, `:2611` assert `num_gnbs == 1`; `:2971` "only one cell supported at the moment") nên trường hợp này không xảy ra được; Nam chốt không dựng (3/12). Phạm vi intra-gNB trên OAI: cùng cell = cùng DU (nhánh A), khác cell = khác DU (nhánh B). Tool vẫn giữ phân loại này, kiểm bằng test tổng hợp.
- Có 2 DU thì CU-CP cấu hình đo cell lân cận: UE gửi MeasurementReport ngay sau RRCReconfigurationComplete, DU có thể gửi hai UL RRC trước khi CU-CP nhận bản đầu → tool ghép UL RRC theo kích thước (`calling pdcp_data_ind for SRB n with size N`).
- Stdout nhiều luồng của CU-CP chen nhau: khoảng trắng chen vào thẻ XER, phần thụt lề XER dính trước dòng log OAI (3 dòng/15 run). Parser chịu khoảng trắng ở cả hai chỗ.
- T311 đếm theo frame của RFsimulator: fade 3 s (ảo) đã đủ làm T311 hết vì UE mất thêm vài giây để chọn lại cell (run `20261202T134603Z`); fade 2 s thì re-establish thành công.

## 6. Sơ đồ đã vẽ (artifact claude.ai)

- Chi tiết 12 khối, 10 pha, nhãn 3GPP+OAI / OAI / 3GPP, theo `rrc-dev.md` (bản dùng chính): https://claude.ai/artifact/Hy78P5ny1pFjnH35wWDQZE
- Bản đầu 16 khối: https://claude.ai/artifact/3qsWeVsLbGMixzVUFksDyA
- Bản rút gọn 7 khối (Nam chê sơ xài): https://claude.ai/artifact/G19LQsmBEqqrUXrx5Qj74c
- Sơ đồ mạng lab (10 container, 2 DU, IP từng card, tunnel F1-U/N3): https://claude.ai/artifact/XmbUzPQg9cPvYZinqEpKrg
- Luồng re-establishment OAI tách CU-DU từ log thật, thêm nhánh khác cell/khác DU (3/12): https://claude.ai/artifact/ByV1bC6zmrsRBhdrY36o34
- Kế hoạch theo tuần (bản cũ, trước khi chọn hướng PDF): https://claude.ai/artifact/BXab99QW1DJt1pVRk2jmeo

## 7. Định nghĩa phép đo

- `t_req`: gNB nhận RRCReestablishmentRequest (`rrc_gNB.c:1529`).
- `t_rrc`: gNB nhận RRCReestablishmentComplete (`rrc_gNB.c:1313`).
- `t_cfg`: gNB nhận RRCReconfigurationComplete của cấu hình phục hồi (`rrc_gNB.c:2294`, ghép theo xid).
- `t_drb`: gói uplink đầu tiên qua DRB 1 tại gNB (`nr_pdcp_oai_api.c:401` `deliver_sdu_drb()`). Lab split đã có dòng debug `deliver_sdu_drb() (drb 1) sending message to SDAP` ở CU-UP nên đo được không cần sửa mã; log `[MEAS]` vẫn cần cho lab monolithic.
- `cfg_recovery_ms = t_cfg − t_req`; `drb_recovery_ms = t_drb − t_req`. Không suy `t_drb` từ ping.

## 8. Câu hỏi còn mở

- Khi cả hai cell cùng mạnh, UE OAI chọn cell nào lúc re-establish: cần xác minh.
- Cấu trúc thư mục của repo (chưa chốt).
- Máy dùng để chạy lab (cấu hình, hệ điều hành).

## 9. Tiến độ

Theo [docs/HUONG-DAN-TRIEN-KHAI.md](docs/HUONG-DAN-TRIEN-KHAI.md) mục 6:

- [ ] B1 Hiểu mô phỏng (25–29/11)
- [ ] B2 Chốt cấu trúc repo, dựng lab, baseline, 1 ca RLF (26–30/11)
- [ ] B3 Thu log đầy đủ: core.log, pcap (30/11–4/12)
- [ ] B4 Điểm đo `[MEAS]` trong gNB + probe UDP (hạn cứng 6/12)
- [~] B5 Tool phân tích log (3–10/12): `tools/reest_oai/reest_oai.py` (58 bản tin, 21 bước, chỉ log gNB, không INFERRED; bản tin giữa hai node gNB cần log cả hai phía), test `tools/reest_oai/tests/` (61 test gồm cả web, phát lại `--check` và đối chiếu mã OAI `tests/test_oai_source.py`, fixture cắt từ run thật). Kết quả 2/12 trên lab split, 75d439d, cpuset 1-3 (số bước trong các dòng ngày 2/12 bên dưới là theo bản 15 bước cũ):
  - Mỗi trường hợp có bước riêng trên sơ đồ (Nam chốt 3/12): bước 1–5 chung; fallback: 6 AMF release UE cũ, 7 RRCSetup → Complete; khác cell (khác DU, nhánh B): 8 release UE ở DU cũ, 12 DU mới không có UE cũ, 16 F1 UE Context Setup + E1 lần 1; cùng cell (DU giữ context, nhánh A; nhánh C quay về cell nguồn sau HO hỏng cũng đi đường này, rrc_gNB.c:1649): 11 DU gộp UE cũ, 15 F1 UE Context Modification (query); chung cho cùng cell và khác cell: 9, 10, 13, 14, 17–21. Trường hợp chốt ở #8; bước của trường hợp khác là SKIPPED kèm lý do "phiên này cùng cell / khác cell / fallback". Phiên dừng trước #8 thì chưa biết trường hợp, các bước sau là chưa xét.
  - Chỉ dùng log gNB (Nam chốt 3/12): ngoài thực tế không lấy được log UE. Tool đọc `du.log`, `du2.log`, `cucp.log`, `cuup.log`; bỏ `--ue`, `--core`, không đọc `ue.log`, `core.log` (AMF không phải gNB). Lab vẫn lưu `ue.log` để làm đáp án cho bảng kịch bản và test; test `TestGnbOnly` kiểm kết quả giống hệt khi xóa `ue.log`, `core.log` khỏi mọi fixture. Quy tắc bằng chứng theo `kind`: `inter` (F1AP, E1AP, F1-U) cần gửi và nhận; `uu_ul` cần DU nhận; `uu_dl` cần DU gửi, và bản tin UE gửi lên sau đó là xác nhận UE đã nhận; `ngap_out`/`ngap_in` chỉ phía CU-CP. Bảng cặp đi → về `REPLIES` theo lớp thủ tục trong ASN.1 của OAI (class 1: F1AP UEContextSetup/Modification/Release, E1AP BearerContextModification/Release, NGAP UEContextRelease có Response/Complete trong cùng bước; class 2: Initial/DL/UL RRC Message Transfer, NGAP UEContextReleaseRequest). Test `TestPairing` kiểm: Response class 1 cùng bước với Request, mọi bản tin class 1 đều có cặp, mọi bản tin xuống UE có bản tin về ở bước đó hoặc bước sau.
  - (Bản 17 bước, thay bằng 21 bước ở trên) 17 bước: 1 DU mất UE cũ (UL failure, không bắt buộc), 2 Msg1/Msg2, 3 Msg3, 4 F1 Initial UL, 5 kiểm tra request (+ nhánh B: F1 UEContextReleaseCommand/Complete với DU cũ), 6 fallback: NGAP UEContextReleaseRequest → Command → F1 Release → NGAP Complete → E1 BearerContextRelease, 7 fallback: RRCSetup → RRCSetupComplete, 8 RRCReestablishment + SRB1, 9 F1 DL + DU gộp UE, 10 Msg4 (DU gửi + HARQ ACK), 11 RRCReestablishmentComplete, 12 F1 UE Ctx Mod/Setup + (nhánh B) E1 lần 1, 13 SRB2 + E1, 14 RRCReconfiguration, 15 RRCReconfigurationComplete, 16 F1 UE Ctx Mod (complete indicator), 17 user plane.
  - Phát hiện phiên chỉ từ gNB: anchor CU-CP `Reestablishment RNTI X req C-RNTI Y` kèm đợt `Detected UL Failure` của Y ở DU trong 60 s trước. Đợt UL failure không có request nào sau đó: DU thấy `RA with C-RNTI Y complete` thì UE tự hồi, không tạo phiên (151850Z); không thì sau 15 s log DU kết luận `NO_REESTABLISHMENT` thay cho `UE_IDLE` cũ (từ phía gNB không phân biệt được T311 hết, UE sang cell khác hay tắt). Lỗi phía UE sau Msg4 (T301, integrity) giờ hiện thành thiếu bản tin về (FAILED ở bước 10 hoặc 11).
  - Nhánh B có hai cặp E1 BearerContextModification (rrc_gNB.c:2869 sau UEContextSetupResponse, rrc_gNB.c:1102 khi dựng RRCReconfiguration): #37–#39 và #41–#43, mỗi lần chỉ ghép bằng chứng sau mốc của lần trước. Fallback có đủ RRCSetup → RRCSetupComplete chỉ bằng log gNB (Msg4 + ACK ở DU, `Delivering SDU` SRB1, F1 UL, `Received RRCSetupComplete`).
  - Cần xác minh: chuỗi #11–#17 (fallback còn context cũ, `rrc_gNB.c:1762`) chưa chạy được trên lab trong một re-establishment; mẫu log đã kiểm trên chuỗi release NGAP thật ngay trước t_req của fixture fallback (test `test_ngap_release_chain_matches_gnb_logs`). Nối một RRCSetupRequest mới với UE cũ (qua 5G-S-TMSI) chưa làm, tool chỉ ghi ngữ cảnh.
  - Kết quả 3/12: bảng 18 run thật, tool chỉ đọc log gNB so với đáp án grep có dùng `ue.log`: khớp 18/18 (kết luận và cột cell); 61 test qua (sau khi tách bước theo trường hợp: 18/18, 66 test); đối chiếu mã OAI: 134 mẫu tìm, 0 NO_SOURCE, 0 BAD_REF, 0 LOG_MISMATCH, 3 REVIEW cũ (`cannot re-establish %sRB`).
  - Sửa 3/12: OAI in slot Msg4 dạng `%4d.%2d` (`gNB_scheduler_RA.c:2196`), slot < 10 ra `618. 7`; mẫu cũ `(\S+)` bỏ sót nên 2/10 run `rlf 2.0` (080809Z, 081551Z) bị FAILED ở bước 13 oan. Đã sửa mẫu, thêm test hồi quy: 67 test qua, 38/38 run khớp đáp án.
  - `rlf 2.0` (20261202T140155Z): SUCCESS, cfg_recovery 318.3 ms, drb_recovery 542.1 ms (gồm ~98 ms chờ t-Reordering PDCP ở CU-UP).
  - `scenario reestab` (20261202T140259Z): SUCCESS, nguyên nhân UE là RLC max retransmissions; cfg 300.1 ms, drb 417.8 ms.
  - `scenario fallback` (20261202T140341Z): FALLBACK_RRCSETUP, "without UE context" (rrc_gNB.c:1600), không có NGAP release lần hai.
  - `scenario du-lost` (20261202T140419Z): FAILED ở bước 10; DU bỏ UE Context Modification "only one LCID" (mac_rrc_dl_handler.c:894), UE kẹt CONNECTED chỉ có SRB1 suốt 22 s còn lại của bản thu; phải down/up lab.
  - `scenario idle` (20261202T140820Z) và 20261202T134603Z: UE_IDLE do T311.
  - Run cũ 20261130T103204Z (không XER): FAILED ở bước 7, thiếu phía DU nhận DLRRCMessageTransfer, đúng yêu cầu không suy luận.
  - Mỗi kịch bản mới chạy n=1; chưa phải số đo chiến dịch (B7).
  - Đối chiếu mã OAI 75d439d (2/12, `python3 tools/reest_oai/tests/test_oai_source.py --report`): 135 mẫu tìm (141 nhánh chuỗi log) đều có lệnh LOG in ra được (giao regex tool với định dạng printf); 105 đã thấy trong log thật và dòng mã `(func:line)` nằm đúng lệnh LOG khớp, 31 chưa thấy nhưng khớp nguyên văn, 3 khớp nhờ `%s` đã xem tay (`cannot re-establish %sRB`); 98 [SRC] tồn tại, bảng nhánh trỏ đúng lệnh LOG; procedureCode/IE/tên trường XER có trong ASN.1 bản OAI build (F1AP 16.21.0, E1AP R16.78.0, NGAP 15.8.0, NR RRC 17.3.0). Tìm ra và sửa 1 lỗi: mẫu `Reestablishment\s+failed to add PCell` không khớp được vì OAI in `Reestablishment: failed to add PCell` (rrc_gNB.c:1738). Thử làm hỏng 30 mẫu ngẫu nhiên: bộ kiểm bắt cả 30. Bảng kịch bản 13 run thật: kết luận tool khớp bộ grep độc lập 13/13.
  - Cắt log theo sự kiện (Nam chốt 2/12), dùng chung cho `rlf` và `scenario`: đầu = mốc gây sự cố − `CAPTURE_PRE` (10 s); cuối = mọi phiên có kết luận cuối (`reest_oai.py --check --gap CAPTURE_WAIT`, 5 s) + `CAPTURE_POST` (5 s); không có re-establishment sau `CAPTURE_IDLE` (20 s) hoặc quá `CAPTURE_MAX` (90 s) thì dừng. Mọi container cùng một cặp `--since/--until`; ping chạy suốt lượt và bị dừng khi thu xong (bỏ `PING_WINDOW`). `params.txt` ghi `trigger, since, until, stop=final|no_reestab|max`. Bản tin #3 (dò cell, kết thúc theo T311) chờ tối thiểu 15 s mới coi là chặn (`SETTLE_MIN`): phát lại 7 run cắt theo từng 0.5 s, trước khi thêm thì `--check` chốt FAILED sớm ở bước 2 trong 3 run, sau khi thêm không còn lần chốt sai nào. Đã chạy trên lab 2/12: `rlf 2.0` (151303Z) SUCCESS dừng ở +18.5 s; `fallback` (151351Z) dừng ở +21.9 s; `idle` (151804Z) dừng ở +26.1 s; `rlf 0.3` (151850Z) không re-establish, dừng ở +21.3 s; `CAPTURE_MAX=6 rlf 2.0` (151924Z) dừng vì quá giới hạn (run thử).
  - Lab 2 DU (2/12): tool đọc thêm `du2.log` (`--du2`), tự chọn vai DU mới (RA của RNTI mới) và DU cũ (RNTI cũ xuất hiện gần nhất), xếp loại cell: cùng cell / khác cell khác DU / khác cell cùng DU / quay về cell nguồn. Handler nhánh B: #11 Release DU cũ (hai phía), #18 "no matching" ở DU mới, #26–#28 UE Context Setup (proc 5), #19/#20 SKIPPED có lý do. Kết quả: `cell-change` DU→DU2 (160810Z) SUCCESS khác DU, cfg 335.8 ms, drb 567.6 ms; DU2→DU (161846Z) SUCCESS khác DU, cfg 361.0 ms, drb 592.8 ms; `rlf 2.0` trên DU2 (161701Z) SUCCESS cùng cell, cfg 497.7 ms, drb 714.0 ms; `reestab` (161959Z) SUCCESS cùng cell; `fallback` (162039Z) FALLBACK, ping hồi lại. Bảng kịch bản 18/18 khớp (kết luận và cột cell); 48 test qua; đối chiếu mã OAI không còn NO_SOURCE/BAD_REF/LOG_MISMATCH. n=1 mỗi kịch bản.
  - Sau `scenario fallback` 151351Z: UE đăng ký lại, có PDU session, UPF có rule DL nhưng ping không qua; CU-UP chỉ gửi UL tới UPF, không có DL về DU. Lần fallback 140341Z thì user plane hồi lại. Nguyên nhân phía Core/UPF cần xác minh; tạm thời down/up lab sau kịch bản fallback nếu ping không qua.
  - Test theo nhánh log gNB (4/12): xóa toàn bộ test cũ (cả test web và `test_oai_source.py`), thay bằng `tests/test_branches.py` + `tests/branches.py`: mỗi hàng của `docs/ban-tin-va-nhanh-log-gnb.pdf` (318 nhánh, 58 bản tin) là một test, dựng log đúng nhánh trên 5 log nền cắt từ run thật (`tests/fixtures/`, `tests/cut_fixture.py`) và kiểm kết luận theo gNB (bình thường → SUCCESS; lỗi dừng → BLOCKED chỉ đúng dòng lỗi; fallback; cảnh báo → WARN; OAI tự thử lại → không kết luận lỗi; không phải re-establishment → không ảnh hưởng). Test `test_log_format` kiểm mỗi dòng log của bảng khớp định dạng của đúng lệnh LOG ở file:dòng trong OAI 2026.w47. Lần chạy đầu đỏ 95 nhánh. Sửa tool: thêm bảng `GNB_ERRORS` (dòng lỗi/cảnh báo gNB theo từng bản tin, chỉ nhận dòng in từ đúng file:dòng, cửa sổ của chính bản tin); giới hạn cửa sổ để không lấy nhầm dòng của bản tin sau (#33↔#51, #41/#42 so với #45/#46); ghi thêm dòng phụ (#1 hết timer/DU tự xóa UE, #6, #8, #12/#22, #49 phát lại); #28 không có tunnel → WARN; mẫu Msg4 hỏng đúng `RA Procedure failed at Msg4`. Kết quả: 318/318 xanh; kết luận và trạng thái từng bản tin trên 17 phiên ở `lab/runs` không đổi. PDF sinh lại, cột "Tool hiểu là" lấy từ kết quả chạy test thật, không còn nhánh "KHÔNG XÉT". Các nhánh lỗi phần lớn là log mô phỏng (chưa gặp trên lab): cần xác minh trên lab khi gây được lỗi thật.
  - Kiểm nhóm 1 trên lab thật (4/12, `./lab.sh fault <tên>`, chỉ dùng telnet ci/rrc có sẵn, kênh rfsim, docker pause; không sửa OAI, overlay compose giữ nguyên). Gây được và tool đúng: #21.3 (rel-old-du, 2/2), #30.7 (msg4, Msg4 hết phát lại), #32.2, #50.2, #18.2 (UE không gửi Complete), #26.3 và #52.3 (lần re-establishment thứ hai), #45 (e1-pause). Không gây được: #17.7 (msg4-fb 0/5, Msg3→Msg4 của RRCSetup ~5 ms, hẹp hơn độ trễ kích hoạt); #9–#17, #11.4, #13.3, #28.1 (cần UE không còn DRB, nhưng OAI release RRC ngay khi DRB cuối bị xóa, `rrc_gNB_NGAP.c:1888`); #5.5 (`MAX_MOBILES_PER_GNB` = 16 cố định khi build). Lỗi tool lộ ra và đã sửa: dòng log OAI dính sau mảnh XER do thread khác in dở làm phiên FAILED oan ở #45 (lỗi có từ trước); dòng lỗi đến sau chuỗi phát lại (Msg4: +116 ms) nằm ngoài cửa sổ tìm; SRC #26 `:1212` → `:1211`. #4.2 thật (Msg3 hỏng): CU-CP không nhận yêu cầu, gNB không biết RA đó của UE nào -> tool ra NO_REEST, Nam chốt giữ kết luận này, test #4.2 sửa theo (không mở phiên). Còn mở: E1 tới muộn 22 s (e1-pause) tool vẫn ra FAILED #45, không phân biệt tới muộn với không tới.
  - Fade hai chiều (4/12, mặc định; `FADE_UL=0` = chỉ đường xuống như trước): overlay bật `chanmod` ở DU/DU2 (model `rfsimu_channel_enB0` có sẵn trong conf DU, áp lên đường lên), oai-du2 đỗ đường lên ở 65 dB; `lab.sh` chạy `fade.py` ở UE và ở DU cùng lúc (`fade_now`, `switch_cov`, `fade_armed` 2 FIFO). So 15 kịch bản trước/sau (baseline chạy lại cùng ngày): kết luận tool giống ở rlf, reestab, fallback, du-lost, idle, cell-change ×2, rel-old-du, no-reconf, e1-pause. Khác do UE hành xử khác, tool đọc đúng log gNB ở cả hai: msg4 thêm phiên 2 FALLBACK (DU xin release sau Msg4 hỏng, UE re-establish lại 13 s sau, CU-CP "search by rnti not found"); no-complete phiên 2 NO_REEST (UE làm RA C-RNTI rồi kẹt CONNECTED, DU đã UL failure, không có yêu cầu mới trong 15 s); msg4-fb trúng #17.7 3/3. Chỉ fade đường xuống thì DU2 nghe được mọi PRACH của UE (mỗi RA ở DU có một RA hỏng "soi gương" ở DU2) và DU có ~10 RA hỏng mỗi lần fade; hai chiều thì hết. Chi phí: AWGN đường lên làm rfsim chậm hơn (wall/virtual 3,8 → 4,5), các số ms (đồng hồ máy) tăng theo: rlf cfg 500–600 → 630–730 ms, drb 690–830 → 800–1060 ms (n=3, chưa đủ để tách phần do nhiễu đường lên). Baseline lộ lỗi tool: OAI in RNTI lúc `%x` (`f1ap_du_rrc_message_transfer.c:78` "UE RNTI 85a"), tool tìm "085a" nên RNTI mới có số 0 đầu làm #33 FAILED oan; sửa bằng `rx_rnti()` cho mọi regex RNTI, thêm test `TestRntiLeadingZero`.
  - Kịch bản mới (4/12, fade hai chiều, mỗi cái 3 lượt; `lab.sh scenario <tên>`): ul-only, short (0,5 s), ramp (0,75/0,5/0,75 s), crossfade (2 s), double, ping-pong. 31 phiên, tool khớp log gNB ở cả 31 sau khi sửa: ul-only, short, ramp SUCCESS cùng cell (0,5 s vẫn đủ gây re-establishment); crossfade SUCCESS khác DU; double 2 phiên SUCCESS; ping-pong 2 phiên khác DU, một lượt có phiên 3 cùng cell 10 s sau khi quay về (UE "RLC reached max retransmissions", DU2 UL failure trước 31 ms; nguyên nhân phía OAI cần xác minh). Chuỗi RNTI nối liền mọi phiên. Ramp dài (1,5/1/1,5 s): UE bắt đầu re-establish lúc đang yếu dần, T311 hết, IDLE: NO_REEST đúng (20261204T092434Z). Lỗi tool lộ ra và đã sửa: CU-UP gửi hai E1 BearerContextModificationResponse cách 13 µs trước khi CU-CP decode bản đầu, tool chặn cửa sổ ở lần gửi thứ hai nên #43 FAILED oan (crossfade, ping-pong); nay lấy bản decode đầu tiên sau lần trao đổi trước (SCTP giữ thứ tự), thêm test `TestE1ResponsesBackToBack`. Rà các chỗ chặn cửa sổ bên nhận bằng lần gửi kế tiếp bên gửi: DL RRC, UE Context Setup/Modification chưa từng gửi liền nhau (< 5 ms) trong mọi log, chưa sửa. rlf hai chiều n=13: cfg median 640 ms (345–1019), drb median 878 ms (504–1313); một chiều hôm nay n=3: 503 / 689 ms.
- [~] B6 Kịch bản đa dạng: T311, fallback, seed (8–14/12): `lab.sh scenario reestab|fallback|du-lost|idle` đã chạy được; nhánh B chạy được với `scenario cell-change` (2 DU, 2/12); còn thiếu seed và nhánh C (rollback HO). Khác cell cùng DU không làm (OAI mỗi DU một cell).
- [ ] B7 Chiến dịch đo (12–15/12)
- [~] B8 Giao diện (11–17/12): Nam chốt giữ web (2/12). `tools/reest_oai/web/server.py` (thư viện chuẩn, bật/tắt bằng `./lab.sh web start|stop|restart|status|logs`, mặc định 127.0.0.1:8765, PID và log ở `lab/.web/`; nghe 127.0.0.1 và IP Tailscale; giờ hiển thị theo `REEST_TZ` hoặc múi giờ máy, log và tên run vẫn UTC) đọc `lab/runs`, mỗi run một kết quả. Bố cục làm lại 3/12 cho gọn: kết luận một dòng kèm trường hợp và ba số đo từ t_req (Complete, cfg_recovery, drb_recovery); sơ đồ tuyến 21 bước kiểu bản đồ tàu điện, sau bước 5 rẽ ba nhánh fallback / cùng cell / khác cell, đường phiên đi tô đậm, nhánh khác mờ và bước trên đó "bỏ qua"; bấm một bước thì chỉ hiện bản tin của bước đó (nút "Cả phiên" để xem toàn bộ), bằng chứng gọn ở cột bên, phần kỹ thuật (mã OAI, nhánh lỗi, giá trị trích) thu trong "Chi tiết kỹ thuật"; sơ đồ 10 lifeline (cột UE ghi "không có log", bản tin Uu chỉ có bằng chứng ở DU), bằng chứng, bản tin về của từng bản tin đi và đoạn log gốc; không mở `ue.log`, `core.log`. SSE `/api/events` tự làm mới khi có run mới. Kết quả phân tích giữ trong RAM của server (phân tích sẵn mọi run lúc khởi động, phân tích lại một run khi file log đổi), không lưu ra đĩa: sửa tool thì `./lab.sh web restart`. Artifact "Re-establishment OAI 21 bước" (https://claude.ai/artifact/ByV1bC6zmrsRBhdrY36o34) vẽ lại theo đúng 58 bản tin / 21 bước của tool, số đo lấy từ ba run lab (cùng cell 20261202T161701Z, khác cell 20261202T161846Z, fallback 20261202T162039Z). Lab 2 DU: danh sách run có nhãn cell, kết luận có dòng "Cell", sơ đồ đổi hộp DU thành "DU mới (du2.log)" khi khác DU. Chuẩn hóa 4/12: tiêu đề tiếng Việt và cách gây cho mọi loại run (rlf, sc-*, ft-*), nhãn điều kiện chạy (fade hai chiều / chỉ downlink theo `fade_ul` trong `params.txt`, DU bắt đầu, DU đích); kết luận ghi "Dừng ở bước N" kèm nút tới bản tin bị chặn và thứ thiếu trong log thay cho chuỗi lý do thô; tên 21 bước tiếng Việt (tên bản tin giữ như tool và PDF). Các run thử ngày 4/12 đã xóa khỏi `lab/runs` (tên run nhắc ở trên chỉ còn là ghi chép). Còn làm: chế độ live (thu log trực tiếp, phiên đang chạy hiện "Đang xử lý" tới khi có kết luận).
- [ ] B9 Báo cáo, demo (15–20/12)
