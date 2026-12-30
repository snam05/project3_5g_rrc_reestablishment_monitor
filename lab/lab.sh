#!/usr/bin/env bash
# Điều khiển lab OAI 5G SA + RFsimulator cho đề tài RRC Reestablishment.
# Mọi lệnh Docker Compose của dự án đi qua hàm dc() bên dưới.
set -euo pipefail

lab_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
versions_env="$lab_dir/versions.env"
# shellcheck source=versions.env
. "$versions_env"
export TAG

oai_dir="$lab_dir/upstream/openairinterface5g"
runs_dir="$lab_dir/runs"
ext_dn_ip=192.168.72.135
core_services=(mysql oai-amf oai-smf oai-upf oai-ext-dn)

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'lỗi: %s\n' "$*" >&2; exit 1; }

# Lab chỉ chạy chế độ tách: một gNB gồm CU-CP, CU-UP và hai DU (oai-du PCI 0, oai-du2 PCI 1), mỗi khối một container.
compose_dir="$oai_dir/ci-scripts/yaml_files/5g_rfsimulator_e1"
overlay="$lab_dir/compose.split.yaml"
du_services=(oai-du oai-du2)
gnb_services=(oai-cucp oai-cuup "${du_services[@]}")
ran_services=("${gnb_services[@]}" oai-nr-ue)
# Tên file log mỗi lần chạy: cucp.log, cuup.log, du.log, du2.log.
log_name() { # service
  case "$1" in oai-cucp) echo cucp ;; oai-cuup) echo cuup ;; oai-du) echo du ;; oai-du2) echo du2 ;; esac
}
# Model kênh rfsim ở UE ứng với mỗi DU (thứ tự DU nối vào UE, xem compose.split.yaml).
du_model() { # service
  case "$1" in oai-du) echo 0 ;; oai-du2) echo 1 ;; esac
}

# Mức kênh của lab (path loss của chanmod rfsim, dB): bình thường và mức fade / mức đỗ DU không phục vụ. Phải khớp
# compose.split.yaml (oai-du2 đỗ ở 65 dB lúc up) và giá trị mặc định của fade.py (--nominal, --loss).
NOMINAL_DB=10
LOSS_DB=65

# Danh mục kịch bản, nguồn duy nhất cho việc kiểm tên, "help" và lời nhắc khi gõ sai.
# Mỗi dòng: nhóm|tên|tiêu đề|cách gây|kết quả đã thấy trên lab. Web (tools/reest_oai/web/server.py) đọc tiêu đề và
# cách gây từ đây; sửa danh mục thì "./lab.sh web restart".
# Thời gian tính bằng giây ảo của rfsim. Mọi fade là hai chiều khi FADE_UL=1 (mặc định), trừ ul-only.
catalog() {
  cat <<'EOF'
scenario|reestab|Ép re-establish từ DU|DU "ci force_reestab" reset RLC SRB1/DRB1 của UE, không fade|UE tự re-establish, cùng cell
scenario|fallback|Fallback: CU-CP xóa context giữa chừng|fade 2 s; khi UE bắt đầu re-establish, CU-CP "rrc ctx_rel_req" xin AMF release UE cũ|CU-CP mất context cũ, fallback RRCSetup; nếu sau đó ping không qua thì down + up
scenario|du-lost|DU xóa UE cũ giữa chừng|fade 2 s; khi UE bắt đầu re-establish, DU "ci force_ue_release <RNTI cũ>" xóa UE chỉ ở DU|DU bỏ UE Context Modification, UE kẹt CONNECTED chỉ có SRB1 (dừng ở bước 15); chạy xong phải down + up
scenario|idle|Fade dài: T311 hết, UE về IDLE|fade 6 s|T311 (3 s) hết trước khi UE tìm lại cell, UE về IDLE; gNB không thấy re-establishment
scenario|cell-change|Chuyển sang cell của DU kia|kênh DU đang phục vụ xuống 65 dB, kênh DU kia lên 10 dB, giữ nguyên (một bước)|re-establish ở cell của DU kia; chạy lại lần nữa để quay về
scenario|ul-only|Chỉ mất đường lên|đường lên của DU đang phục vụ 65 dB trong 2 s, đường xuống giữ nguyên|UE vẫn nghe DU, DU không nghe UE; re-establish cùng cell
scenario|short|Mất sóng ngắn|fade 0,5 s|ngắn hơn T310, có thể không có RLF (lab 4/12: vẫn re-establish cùng cell)
scenario|ramp|Sóng yếu dần rồi mạnh lại|yếu dần 0,75 s, giữ 0,5 s, mạnh dần 0,75 s|re-establish cùng cell; ramp dài hơn (rlf 1 --ramp 1.5) làm T311 hết, UE về IDLE
scenario|crossfade|Chuyển cell dần|như cell-change nhưng hai DU đổi vai dần trong 2 s|re-establish ở cell của DU kia
scenario|double|Hai lần RLF liên tiếp|fade 2 s; 15 s sau khi UE bắt đầu re-establish, fade 2 s lần nữa ở DU lúc đó|hai phiên cùng cell
scenario|ping-pong|Qua lại giữa hai cell|cell-change; 15 s sau khi UE bắt đầu re-establish, cell-change về DU cũ|hai phiên khác DU
fault|rel-old-du|Gây lỗi: DU cũ đã tự xóa UE|cell-change, rồi DU cũ "ci force_ue_release <RNTI cũ>" mà không báo CU-CP|lệnh release của CU-CP tới DU cũ gặp RNTI lạ (#21, cảnh báo)
fault|msg4|Gây lỗi: Msg4 không tới UE|DU "ci force_reestab"; fade 2 s ngay khi DU nhận Msg3 (CCCH)|hết lần phát lại Msg4 (#30)
fault|msg4-fb|Gây lỗi: Msg4 RRCSetup hỏng|như scenario fallback; fade thêm 2 s khi DU gửi Msg2, trễ FAULT_DELAY giây|Msg4 RRCSetup hỏng (#17, 3/3 với fade hai chiều); UE về IDLE, chạy xong phải down + up
fault|no-complete|Gây lỗi: thiếu RRCReestablishmentComplete|DU "ci force_reestab"; fade 2 s ngay khi DU nhận ACK Msg4|UE không gửi RRCReestablishmentComplete (#32)
fault|no-reconf|Gây lỗi: thiếu RRCReconfigurationComplete|DU "ci force_reestab"; fade 2 s ngay khi CU-CP sinh RRCReconfiguration|không có RRCReconfigurationComplete (#50), UE re-establish lần nữa (#26)
fault|e1-pause|Tạm dừng CU-UP để làm trễ E1|docker pause oai-cuup, DU "ci force_reestab", 20 s sau unpause|Kiểm tra CU-UP xử lý muộn (#45) và phản hồi E1 (#47)
EOF
}
catalog_names() { catalog | awk -F'|' -v g="$1" '$1 == g { print $2 }'; } # nhóm
catalog_list() { catalog_names "$1" | paste -sd'|' | sed 's/|/ | /g'; } # nhóm -> "a | b | c"
catalog_has() { catalog_names "$1" | grep -Fx -- "$2" > /dev/null; } # nhóm, tên (so khớp nguyên văn, không regex)
catalog_help() { # nhóm: mỗi tên một khối "tên  tiêu đề / cách gây / kết quả"
  catalog | awk -F'|' -v g="$1" '$1 == g {
    printf "  %-12s %s\n  %-12s   cách gây: %s\n  %-12s   kết quả:  %s\n", $2, $3, "", $4, "", $5 }'
}

# Fade đường xuống (model của DU ở UE) và, khi FADE_UL=1 (mặc định), đường lên (model 0 ở DU đó) cùng lúc. Hai bản
# fade.py tự đếm thời gian ảo của rfsim nên cùng hết; lệch lúc bắt đầu là độ trễ docker exec (cỡ 0,1 s đồng hồ máy).
# Không ngắt fade.py giữa chừng (CLAUDE.md mục 7): mọi client fade.py chạy qua dcs (session riêng, Ctrl-C không tới);
# fade_now và switch_cov chạy trong subshell bỏ qua INT, HUP nên chờ đủ mọi client và gộp log đường lên; trap INT của
# lab.sh chạy khi subshell xong (xem run_cleanup).
# Fade chạy nền mà run_cleanup phải chờ (fade_bg, fade_pid, fade_ul_pid) khởi động bằng { trap '' HUP; …; } &: PID lưu
# lại là của chính tiến trình đó. Tiến trình nền tự bỏ qua INT (bash không bật job control) nhưng không bỏ qua HUP:
# đóng terminal gửi HUP cho cả nhóm tiến trình, lớp bọc ngoài chết ngay dù fade bên trong còn chạy, run_cleanup thấy
# PID đã mất nên không chờ.
FADE_UL="${FADE_UL:-1}"
need_ul_switch() { # tên kịch bản: dừng trước khi động vào lab nếu kịch bản đổi vùng phủ mà FADE_UL=0
  [ "$FADE_UL" = 1 ] || die "$1 đổi vùng phủ sang DU kia, cần FADE_UL=1: với FADE_UL=0 đường lên của DU mới vẫn đỗ ở" \
    "$LOSS_DB dB nên DU mới không nghe được UE"
}
fade_now() { # out, du, model, giây, [tham số thêm cho fade.py]: chờ xong; out = log (đường lên thêm tiền tố "UL")
  local out=$1 du=$2 model=$3 sec=$4
  shift 4
  (
    trap '' INT HUP
    rc=0 ul_pid=""
    if [ "$FADE_UL" = 1 ]; then
      dcs exec -T "$du" python3 - "$sec" --model 0 "$@" < "$lab_dir/fade.py" > "$out.ul" 2>&1 &
      ul_pid=$!
    fi
    dcs exec -T oai-nr-ue python3 - "$sec" --model "$model" "$@" < "$lab_dir/fade.py" > "$out" 2>&1 || rc=$?
    if [ -n "$ul_pid" ]; then
      wait "$ul_pid" || rc=$?
      sed "s/^/UL $du: /" "$out.ul" >> "$out"
      rm -f "$out.ul"
    fi
    exit "$rc"
  )
}

# UE sang vùng phủ của DU kia: đường xuống đổi vai hai model ở UE (fade.py --switch); FADE_UL=1 thì đường lên ở DU cũ
# xuống mức đỗ, ở DU mới lên mức bình thường, cùng lúc. Lab chạy với FADE_UL=0 thì đường lên của oai-du2 vẫn đỗ ở
# LOSS_DB từ lúc up (compose.split.yaml), DU mới không nghe được UE: các kịch bản đổi vùng phủ cần FADE_UL=1
# (need_ul_switch).
switch_cov() { # out, du, other, [tham số thêm cho fade.py, ví dụ --ramp 2]
  local out=$1 du=$2 other=$3
  shift 3
  ( # như fade_now: subshell bỏ qua INT, HUP
    trap '' INT HUP
    rc=0 p1="" p2=""
    if [ "$FADE_UL" = 1 ]; then
      dcs exec -T "$du" python3 - --set "$LOSS_DB" --model 0 "$@" < "$lab_dir/fade.py" > "$out.ul1" 2>&1 &
      p1=$!
      dcs exec -T "$other" python3 - --set "$NOMINAL_DB" --model 0 "$@" < "$lab_dir/fade.py" > "$out.ul2" 2>&1 &
      p2=$!
    fi
    dcs exec -T oai-nr-ue python3 - --switch "$(du_model "$du")" "$(du_model "$other")" "$@" < "$lab_dir/fade.py" \
      > "$out" 2>&1 || rc=$?
    if [ -n "$p1" ]; then
      wait "$p1" || rc=$?
      wait "$p2" || rc=$?
      { sed "s/^/UL $du: /" "$out.ul1"; sed "s/^/UL $other: /" "$out.ul2"; } >> "$out"
      rm -f "$out.ul1" "$out.ul2"
    fi
    exit "$rc"
  )
}

# File OAI nạp trước, compose.split.yaml nạp sau để ghi đè. --project-directory giữ cho các đường dẫn
# tương đối trong file OAI (../../conf_files/...) được hiểu từ thư mục 5g_rfsimulator_e1.
# dc_setsid khác rỗng (dcs, run_cleanup): client chạy trong session riêng (setsid), Ctrl-C và đóng terminal không tới
# nó. Shell bỏ qua SIGINT (trap '') thì chưa đủ: Docker Compose (Go) tự bắt lại SIGINT và thoát 130.
dc_setsid=""
dc() {
  set -- docker compose --project-directory "$compose_dir" --env-file "$versions_env" \
    -f "$compose_dir/docker-compose.yaml" -f "$overlay" "$@"
  if [ -n "$dc_setsid" ]; then setsid -w "$@"; else "$@"; fi
}
dcs() { local dc_setsid=1; dc "$@"; }

need_checkout() {
  [ -f "$compose_dir/docker-compose.yaml" ] || die "chưa có checkout OAI, chạy: $0 setup"
}

wait_for_log() { # service, regex, timeout(s)
  local svc=$1 pattern=$2 timeout=$3 t=0
  # grep đọc hết đầu vào (không -q): grep -q thoát sớm làm "docker compose logs" nhận SIGPIPE, pipefail báo lỗi.
  until dc logs --no-color "$svc" 2>/dev/null | grep -E "$pattern" > /dev/null; do
    ((t += 2)) && ((t <= timeout)) || die "$svc: không thấy '$pattern' sau ${timeout}s (xem: $0 logs)"
    sleep 2
  done
  echo "$svc: thấy '$pattern'"
}

ue_ip() {
  dc exec -T oai-nr-ue ip -4 -o addr show oaitun_ue1 2>/dev/null | awk '{print $4}'
}

wait_for_ue_ip() { # timeout(s)
  local t=0 ip
  until ip="$(ue_ip)" && [ -n "$ip" ]; do
    ((t += 2)) && ((t <= $1)) || die "UE chưa có IP trên oaitun_ue1 sau $1s"
    sleep 2
  done
  echo "oaitun_ue1: $ip"
}

new_run_dir() { # nhãn
  local dir
  dir="$runs_dir/$(date -u +%Y%m%dT%H%M%SZ)-$1"
  mkdir -p "$runs_dir" && mkdir "$dir" || return 1
  echo "$dir"
}

write_versions() { # file
  local svc cid
  {
    echo "oai_ref=$OAI_REF"
    echo "oai_commit=$(git -C "$oai_dir" rev-parse HEAD)"
    echo "docker_compose=$(docker compose version --short)"
    echo "docker_server=$(docker version --format '{{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}')"
    echo "OAI_LAB_CPUSET=${OAI_LAB_CPUSET:-1-3}"
    echo "# image: tag digest arch"
    dc images -q | sort -u | xargs -r docker image inspect \
      --format '{{index .RepoTags 0}} {{index .RepoDigests 0}} {{.Architecture}}'
    echo "# CPU và revision từng dịch vụ (log khởi động có thể đã xoay vòng)"
    for svc in "${ran_services[@]}"; do
      cid="$(dc ps -q "$svc" 2>/dev/null || true)"
      if [ -n "$cid" ]; then
        docker inspect --format "cpuset_${svc//-/_}={{.HostConfig.CpusetCpus}} nano_cpus_${svc//-/_}={{.HostConfig.NanoCpus}}" \
          "$cid" || echo "# không đọc được CPU của $svc"
      fi
      dc logs --no-color "$svc" 2>/dev/null | grep -m 1 -E 'Version:|Abrev. Hash' || true
    done
  } > "$1"
}

cmd_setup() {
  local v
  v="$(docker compose version --short)"
  [ "$(printf '%s\n' 2.36.0 "$v" | sort -V | head -1)" = 2.36.0 ] \
    || die "cần Docker Compose >= 2.36.0 (đang có $v) vì Compose của OAI dùng interface_name"
  [ -c /dev/net/tun ] || die "host không có /dev/net/tun, UE không tạo được oaitun_ue1"
  grep -qw sctp /proc/modules || [ -d /proc/sys/net/sctp ] \
    || echo "cảnh báo: chưa thấy module sctp trên host; N2 (gNB-AMF) cần SCTP. Thử: sudo modprobe sctp"
  if [ -d "$oai_dir/.git" ]; then
    echo "đã có checkout tại $oai_dir"
  else
    git clone --depth 1 --branch "$OAI_REF" "$OAI_REPO" "$oai_dir"
  fi
  [ "$(git -C "$oai_dir" rev-parse HEAD)" = "$OAI_COMMIT" ] \
    || die "checkout không ở $OAI_COMMIT ($OAI_REF); xóa $oai_dir rồi chạy lại setup"
  dc config --quiet
  echo "OAI $OAI_REF ($OAI_COMMIT), image tag $TAG: sẵn sàng"
}

cmd_pull() {
  need_checkout
  dc pull "${core_services[@]}" "${ran_services[@]}"
}

# Thứ tự theo README OAI mục 2: Core healthy -> gNB (NG Setup với AMF) -> UE.
cmd_up() {
  need_checkout
  say "5G Core: ${core_services[*]}"
  dc up -d --wait --wait-timeout 180 "${core_services[@]}"
  say "CU-CP"
  dc up -d --no-deps --wait --wait-timeout 120 oai-cucp
  wait_for_log oai-cucp 'Received NGSetupResponse' 90
  say "CU-UP (E1 Setup với CU-CP)"
  dc up -d --no-deps --wait --wait-timeout 120 oai-cuup
  # UE là server rfsim nên lên trước; oai-du nối vào trước (model 0), oai-du2 sau (model 1, đỗ ở 65 dB).
  say "NR-UE (server rfsim)"
  dc up -d --no-deps --wait --wait-timeout 120 oai-nr-ue
  say "DU PCI 0 (F1 Setup với CU-CP)"
  dc up -d --no-deps --wait --wait-timeout 120 oai-du
  wait_for_log oai-du 'received F1 Setup Response' 90
  wait_for_ue_ip 120
  say "DU2 PCI 1 (F1 Setup với CU-CP)"
  dc up -d --no-deps --wait --wait-timeout 120 oai-du2
  wait_for_log oai-du2 'received F1 Setup Response' 90
  cmd_status
}

cmd_status() {
  need_checkout
  dc ps -a --format 'table {{.Name}}\t{{.Image}}\t{{.Status}}'
  echo "oaitun_ue1: $(ue_ip || true)"
  echo "DU đang phục vụ UE: $(serving_du || echo 'không xác định')"
  dc exec -T oai-nr-ue ping -n -I oaitun_ue1 -c 5 -W 2 "$ext_dn_ip"
}

cmd_baseline() {
  need_checkout
  local dir
  dir="$(new_run_dir baseline)"
  dc ps -a > "$dir/compose-ps.txt"
  dc logs --no-color --timestamps "${core_services[@]}" > "$dir/core.log"
  for svc in "${gnb_services[@]}"; do dc logs --no-color --timestamps "$svc" > "$dir/$(log_name "$svc").log"; done
  dc logs --no-color --timestamps oai-nr-ue > "$dir/ue.log"
  dc exec -T oai-nr-ue ip -4 addr show oaitun_ue1 > "$dir/ue-tun.txt"
  dc exec -T oai-nr-ue ping -n -I oaitun_ue1 -c 10 -W 2 "$ext_dn_ip" | tee "$dir/ping.txt"
  write_versions "$dir/versions.txt"
  echo "đã lưu: $dir"
}

# Chép log của mọi container trong cùng một cửa sổ [since, until] (UTC ISO; until rỗng = tới hiện tại).
snapshot_logs() { # dir, since, until
  local dir=$1 since=$2 until=$3 svc win=(--since "$2")
  [ -n "$until" ] && win+=(--until "$until")
  for svc in "${gnb_services[@]}"; do
    dc logs --no-color --timestamps "${win[@]}" "$svc" > "$dir/$(log_name "$svc").log"
  done
  dc logs --no-color --timestamps "${win[@]}" oai-nr-ue > "$dir/ue.log"
  dc logs --no-color --timestamps "${win[@]}" "${core_services[@]}" > "$dir/core.log"
}

# Chỉ lưu dữ liệu thu và điều kiện chạy. Phần xem nhanh chỉ in trên terminal.
collect_run() { # dir, since, until (UTC ISO)
  local dir=$1 since=$2 until=$3 gnb_logs=() svc
  snapshot_logs "$dir" "$since" "$until"
  for svc in "${gnb_services[@]}"; do gnb_logs+=("$dir/$(log_name "$svc").log"); done
  write_versions "$dir/versions.txt"
  echo "# gNB"
  grep -nE 'Reestablishment RNTI|RRCReestablishment|Received RRC(Reestablishment|Reconfiguration)Complete|RRCSetup|Release' \
    "${gnb_logs[@]}" || true
  if [ -f "$dir/ping.txt" ]; then
    echo "# ping"
    python3 -B "$lab_dir/../tools/reest_oai/run_info.py" "$dir"
    tail -2 "$dir/ping.txt"
  fi
  echo "đã lưu: $dir"
}

# Ping 4 gói/giây suốt lượt chạy để có gói DRB cho bước 15 và thấy đoạn mất (chạy nền). stop_ping dừng nó
# khi thu xong; -w chỉ là giới hạn an toàn nếu lab.sh bị ngắt.
start_ping() { # dir
  ping_dir=$1  # biến toàn cục cho trap EXIT khi biến local dir đã bị gỡ
  dc exec -T oai-nr-ue ping -D -n -I oaitun_ue1 -i 0.25 -W 1 -w "$((capture_max + 60))" "$ext_dn_ip" \
    < /dev/null > "$1/ping.txt" 2>&1 &
  ping_pid=$!
}

stop_ping() {
  # SIGINT để ping in dòng thống kê cuối.
  dc exec -T oai-nr-ue pkill -INT -f "^ping -D -n -I oaitun_ue1" > /dev/null 2>&1 || true
  wait "$ping_pid" 2>/dev/null || true
  ping_pid=""
  echo "ping_end=$(date -u +%FT%T.%NZ)" >> "$1/params.txt"
}

# ---- Cắt log theo sự kiện (dùng chung cho rlf và scenario) ----------------------------------------
# Đầu: mốc gây sự cố trừ CAPTURE_PRE giây (Docker còn giữ log cũ nên lấy lùi được).
# Cuối: mọi phiên re-establishment đã có kết luận cuối (tool --check), chờ thêm CAPTURE_POST giây cho bản tin
#   đến muộn; không có phiên nào sau CAPTURE_IDLE giây kể từ lúc gây sự cố -> dừng, "không xảy ra
#   re-establishment"; quá CAPTURE_MAX giây -> dừng, phiên dở dang là "Chưa đủ log".
# Khi đang thu, tool chỉ chấp nhận kết luận "chặn" sau khi log đã chạy quá bằng chứng cuối CAPTURE_WAIT giây.
# Mọi container dùng chung một cặp --since/--until.
capture_pre="${CAPTURE_PRE:-10}"
capture_post="${CAPTURE_POST:-5}"
capture_max="${CAPTURE_MAX:-90}"
capture_idle="${CAPTURE_IDLE:-20}"
capture_wait="${CAPTURE_WAIT:-5}"
reest_py="$lab_dir/../tools/reest_oai/reest_oai.py"

utc_iso() { # epoch (giây, có phần lẻ) -> UTC ISO tới nano giây
  date -u -d "@$1" +%Y-%m-%dT%H:%M:%S.%NZ
}

capture_begin() { # dir: ghi mốc gây sự cố; đặt trigger_epoch, trigger_iso, since_iso, capture_open
  trigger_epoch="$(date +%s.%N)"
  trigger_iso="$(utc_iso "$trigger_epoch")"
  since_iso="$(utc_iso "$(echo "$trigger_epoch - $capture_pre" | bc)")"
  {
    echo "trigger=$trigger_iso since=$since_iso"
    echo "capture_pre=$capture_pre capture_post=$capture_post capture_max=$capture_max" \
      "capture_idle=$capture_idle capture_wait=$capture_wait"
  } >> "$1/params.txt"
  # Đã có trigger= mà chưa có until=: web coi là đang thu. run_cleanup ghi until= stop=aborted nếu dừng giữa chừng.
  capture_open=$1 capture_since=$since_iso
}

capture_status() { # thư mục log tạm -> "sessions=N final=0|1 outcomes=..."
  python3 -B "$reest_py" "$1" --check --gap "$capture_wait" 2>/dev/null | tail -1
}

# Chờ tới khi đủ điều kiện dừng, rồi dừng ping và chép log cuối vào thư mục run.
capture_end() { # dir, mã thoát của thao tác gây sự cố
  local dir=$1 action_rc=$2 st="" elapsed reason="" final_at=""
  capture_tmp="$(mktemp -d)" # toàn cục: run_cleanup xóa nếu dừng giữa chừng
  say "chờ kết luận (tối đa ${capture_max}s từ lúc gây sự cố)"
  if [ "$action_rc" != 0 ]; then reason=trigger_error; fi
  while [ -z "$reason" ]; do
    snapshot_logs "$capture_tmp" "$since_iso" ""
    st="$(capture_status "$capture_tmp")" || st=""
    if ! [[ "$st" =~ ^sessions=[0-9]+\ final=[01]\ outcomes=[A-Z0-9_,-]+$ ]]; then
      st="sessions=0 final=0 outcomes=ANALYSIS_ERROR"
    fi
    elapsed="$(echo "$(date +%s.%N) - $trigger_epoch" | bc)"
    printf '  +%5.1fs  %s\n' "$elapsed" "${st:-tool không trả kết quả}"
    if [[ "$st" == *ANALYSIS_ERROR* ]]; then
      final_at=""
    elif [[ "$st" == *"final=1"* ]]; then
      if [ -n "$final_at" ] && (($(echo "$elapsed - $final_at >= $capture_post" | bc))); then
        reason="final"
        break
      fi
      [ -n "$final_at" ] || final_at="$elapsed"
    else
      final_at=""
      if [[ "$st" == "sessions=0 "* ]] && (($(echo "$elapsed >= $capture_idle" | bc))); then
        reason="no_reestab"
        break
      fi
    fi
    if (($(echo "$elapsed >= $capture_max" | bc))); then
      reason="max"
      if [[ "$st" == *ANALYSIS_ERROR* ]]; then reason=analysis_error; fi
      break
    fi
    sleep 2
  done
  rm -rf "$capture_tmp"
  capture_tmp=""
  stop_ping "$dir"
  until_iso="$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)"
  case "$reason" in
    final) echo "mọi phiên đã có kết luận, đã chờ thêm ${capture_post}s" ;;
    no_reestab) echo "không xảy ra re-establishment trong ${capture_idle}s sau khi gây sự cố" ;;
    max) echo "quá ${capture_max}s: phiên chưa có kết luận sẽ là \"Chưa đủ log\"" ;;
    trigger_error) echo "thao tác gây sự cố lỗi (mã $action_rc), loại lượt này khỏi thống kê" >&2 ;;
    analysis_error) echo "lỗi phân tích khi thu, giữ log để kiểm tra" >&2 ;;
  esac
  collect_run "$dir" "$since_iso" "$until_iso"
  # until= ghi sau cùng, khi log đã chép đủ: tới lúc đó web coi run là đang thu, và dừng giữa lúc chép log thì
  # run_cleanup chép lại rồi ghi stop=aborted.
  echo "until=$until_iso stop=$reason trigger_rc=$action_rc" >> "$dir/params.txt"
  capture_open=""
  [ "$reason" != analysis_error ] || return 1
}

# Chạy lệnh telnet trong container (127.0.0.1:9090 của chính container đó).
telnet_cmd() { # service, lệnh...
  local svc=$1; shift
  dc exec -T "$svc" python3 - "$@" < "$lab_dir/telnet_cmd.py"
}

# DU đang giữ UE (telnet "ci get_single_rnti" chỉ trả RNTI ở DU có đúng một UE).
serving_du() {
  local svc found=()
  for svc in "${du_services[@]}"; do
    telnet_cmd "$svc" "ci get_single_rnti" 2>/dev/null | grep -q "single UE RNTI" && found+=("$svc")
  done
  [ "${#found[@]}" -eq 1 ] || return 1
  echo "${found[0]}"
}

# Chờ UE in dòng bắt đầu re-establishment sau thời điểm cho trước; in RNTI cũ (hex, không 0x).
wait_ue_reestab_start() { # started, timeout(s), [số giây chờ từ dòng log hoặc --during-fade]
  local started=$1 timeout=$2 t=0 line="" ts delay epoch
  if [ "${3:-}" = --during-fade ]; then
    # du-lost: đọc ngay dòng đầu tiên, không đợi Compose chép hết log UE rồi mới kiểm RNTI.
    # grep ngắt luồng sau khi khớp, nên kiểm nội dung thay cho mã SIGPIPE của docker logs.
    line="$(timeout "$timeout" docker logs -f --timestamps --since "$started" rfsim5g-oai-nr-ue 2>&1 \
      | grep -m1 -F 'Initiating RRC re-establishment' || true)"
    [ -n "$line" ] || { echo "không thấy UE bắt đầu re-establishment trong fade" >&2; return 1; }
    set -- "$started" "$timeout"
  fi
  # Không dùng grep -m1: grep thoát sớm làm "docker compose logs" nhận SIGPIPE, pipefail coi là lỗi.
  while [ -z "$line" ]; do
    line="$(dc logs --no-color --timestamps --since "$started" oai-nr-ue 2>/dev/null | grep 'Initiating RRC re-establishment' || true)"
    [ -n "$line" ] && break
    if ((t++ >= timeout)); then
      echo "UE chưa bắt đầu re-establishment sau ${timeout}s" >&2
      return 1
    fi
    sleep 1
  done
  line=${line%%$'\n'*}
  if ! [[ "$line" =~ RNTI\ 0x([0-9a-fA-F]+) ]]; then
    echo "thiếu RNTI trong dòng UE bắt đầu re-establishment" >&2
    return 1
  fi
  local rnti=${BASH_REMATCH[1]}
  if [ $# -ge 3 ]; then
    ts="$(awk '{ for (i=1;i<=NF;i++) if ($i ~ /^[0-9]+-.*T.*Z$/) { print $i; exit } }' <<< "$line")"
    if [ -z "$ts" ] || ! epoch="$(date -d "$ts" +%s.%N)"; then
      echo "thiếu timestamp Docker của lần re-establishment đầu" >&2
      return 1
    fi
    delay="$(echo "$epoch + $3 - $(date +%s.%N)" | bc)"
    if num_cmp "$delay" '>' 0; then sleep "$delay"; fi
  fi
  echo "$rnti"
}

# ---- Khung chung của rlf, scenario, fault ------------------------------------------------------------------
# Mọi lượt gây sự cố đi cùng một trình tự:
#   1. kiểm tên và tham số (chưa động vào lab), 2. run_begin: UE phải có IP, đúng một DU đang giữ UE, tạo
#   lab/runs/<UTC>-<nhãn>/, ghi dòng đầu params.txt, ping nền, ghi mốc gây sự cố, 3. gây sự cố,
#   4. capture_end: chờ kết luận rồi chép log. Dừng giữa chừng (lỗi, Ctrl-C) thì run_cleanup dọn tiến trình nền.
# Dòng đầu params.txt luôn có: mode kind name serving_du fade_ul nominal_db loss_db, cộng khóa riêng của lệnh
# (rlf: seconds extra_args ramp_s; scenario: scenario; fault: fault old_rnti). Các dòng sau do từng bước ghi thêm
# (trigger, since, capture_*, target_du, old_rnti, fire_when, fire, until, stop...).
# Mọi thứ run_cleanup cần (PID nền, thư mục tạm, lượt đang thu) là biến toàn cục, không local: lệnh lỗi dưới set -e
# làm bash gỡ hết hàm đang chạy rồi mới chạy trap EXIT, biến local của cmd_* đã mất. Mỗi biến được xóa ngay khi việc
# của nó đã xong. fade_bg: fade chạy nền trong lúc lệnh chính làm việc khác (scenario fallback, du-lost; fault msg4-fb).
ping_pid="" fire_pid="" fade_pid="" fade_ul_pid="" fade_bg="" unpause_pid="" capture_tmp="" capture_open=""
capture_since="" preflight_dir="" pause_started=""
run_begin() { # nhãn thư mục, kind, name, [key=value của lệnh]; đặt du, model, other, dir của lệnh gọi
  local label=$1 kind=$2 rname=$3
  shift 3
  [ -n "$(ue_ip)" ] || die "UE chưa có IP trên oaitun_ue1: chạy $0 status (nếu vẫn không có: $0 down rồi $0 up)"
  du="$(serving_du)" || die "không xác định được DU đang phục vụ UE (cần đúng một DU giữ UE): chạy $0 status"
  model="$(du_model "$du")"
  other=oai-du; [ "$du" = oai-du ] && other=oai-du2
  dir="$(new_run_dir "$label")"
  # fd 5, 6: stdout, stderr gốc. Trap có thể chạy giữa lúc một hàm đang chuyển stdout/stderr vào file (log, fade.txt);
  # run_cleanup lấy lại hai fd này trước khi in hay chép log.
  exec 5>&1 6>&2
  trap run_cleanup EXIT
  # Tín hiệu đi qua exit để run_cleanup thấy mã khác 0 (ghi rc= vào params.txt). Không có trap riêng thì SIGHUP (đóng
  # terminal) vẫn chạy trap EXIT nhưng $? là mã của lệnh vừa xong (thường 0). Trap INT còn làm một lần Ctrl-C đủ dừng
  # cả khi lệnh con đang chạy tự bắt SIGINT rồi thoát bình thường. run_cleanup gỡ các trap này trước khi dọn.
  trap 'exit 130' INT
  trap 'exit 129' HUP
  trap 'exit 143' TERM
  echo "mode=split kind=$kind name=$rname $* serving_du=$du fade_ul=$FADE_UL nominal_db=$NOMINAL_DB loss_db=${loss_db:-$LOSS_DB}" \
    > "$dir/params.txt"
  echo "==> $kind$([ "$kind" = "$rname" ] || echo " $rname"): $dir (DU đang phục vụ: $du, fade $([ "$FADE_UL" = 1 ] && echo hai chiều || echo chỉ đường xuống))"
  preflight_dir=$dir
  start_ping "$dir"
  sleep 2
  if ! kill -0 "$ping_pid" 2>/dev/null || ! grep -q 'bytes from' "$dir/ping.txt"; then
    stop_ping "$dir"
    echo "until=$(date -u +%FT%T.%NZ) stop=preflight_failed" >> "$dir/params.txt"
    preflight_dir=""
    die "chưa nhận phản hồi ping qua oaitun_ue1, chưa gây sự cố (xem $dir/ping.txt)"
  fi
  capture_begin "$dir"
  preflight_dir=""
}

# Khi lệnh kết thúc (bình thường, die hay Ctrl-C): dọn tiến trình nền còn sót của lượt chạy; lab.sh không bỏ bộ hẹn
# giờ unpause khi CU-UP còn pause (e1-pause); lượt dừng giữa lúc thu vẫn được chép log (như collect_run) và ghi
# until= stop=aborted.
# fade.py không bị ngắt giữa lúc nói với telnet (CLAUDE.md mục 7): client của nó chạy trong session riêng (dcs), Ctrl-C
# không tới. Fade chạy foreground (rlf, phần lớn scenario): bash chỉ chạy trap sau khi lệnh foreground xong, tức là
# Ctrl-C có tác dụng khi fade xong. Fade chạy nền (fade_bg, fade_armed của fault) đã nhận tín hiệu: chờ nó xong (tối
# đa 30 s mỗi tiến trình; tiến trình nền bỏ qua cả INT lẫn HUP nên Ctrl-C hay đóng terminal đều chờ được, xem
# fade_now); fade.py của fault còn chờ tín hiệu: đóng FIFO để nó thấy stdin đóng và tự thoát, không fade.
# Phần dọn chạy với set +e (một lệnh lỗi, kể cả ghi ra terminal đã đóng hay pipe đã đứt, không được dừng phần còn
# lại), bỏ qua INT HUP TERM PIPE, ghi ra stdout/stderr gốc (fd 5, 6 của run_begin, không phải file mà hàm bị ngắt đang
# ghi), và mọi lệnh dc từ đây chạy trong session riêng: Ctrl-C lần nữa không cắt ngang.
# Hành vi với docker thật (session riêng, EOF tới fade.py trong container): cần xác minh trên lab.
run_cleanup() {
  local rc=$? p t up="" until_iso
  set +e
  trap '' INT HUP TERM PIPE
  exec 1>&5 2>&6
  dc_setsid=1
  # Unpause trước mọi việc khác; chỉ bỏ bộ hẹn giờ unpause khi đã thấy oai-cuup chạy lại. Kết thúc bình thường thì
  # CU-UP đã được unpause, lệnh unpause chỉ báo lỗi (bỏ qua).
  if [ -n "$pause_started" ]; then
    for t in 1 2 3; do
      dc unpause oai-cuup > /dev/null 2>&1
      up="$(dc ps -q --status running oai-cuup 2> /dev/null)"
      [ -z "$up" ] || break
      sleep 1
    done
    if [ -z "$up" ]; then
      echo "cảnh báo: chưa thấy oai-cuup chạy lại sau unpause; kiểm: $0 compose ps oai-cuup" >&2
    elif [ -n "${unpause_pid:-}" ]; then
      kill "$unpause_pid" 2> /dev/null
    fi
  fi
  if [ -n "${fire_pid:-}" ]; then fire_stop; fi
  exec 7>&- 8>&-
  for p in ${fade_pid:-} ${fade_ul_pid:-} ${fade_bg:-}; do
    if kill -0 "$p" 2> /dev/null; then echo "chờ fade.py chạy xong (PID $p)" >&2; fi
    for t in $(seq 60); do
      kill -0 "$p" 2> /dev/null || break
      sleep 0.5
    done
  done
  # Không xét client docker trên host còn sống: Ctrl-C giết client nhưng ping trong container UE vẫn chạy (tới -w).
  if [ -n "${ping_pid:-}" ]; then stop_ping "$ping_dir"; fi
  if [ -n "${capture_tmp:-}" ]; then rm -rf "$capture_tmp"; fi
  if [ -n "${capture_open:-}" ]; then
    rm -f "$capture_open/.fire" "$capture_open/.fire-ul"
    if [ -f "$capture_open/fade-ul.txt" ]; then # fire_done chưa chạy: gộp log fade đường lên như nó
      sed "s/^/UL: /" "$capture_open/fade-ul.txt" >> "$capture_open/fade.txt"
      rm -f "$capture_open/fade-ul.txt"
    fi
    until_iso="$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)"
    echo "dừng giữa chừng (mã $rc): chép log tới lúc dừng vào $capture_open" >&2
    collect_run "$capture_open" "$capture_since" "$until_iso"
    echo "until=$until_iso stop=aborted rc=$rc" >> "$capture_open/params.txt"
  elif [ -n "$preflight_dir" ]; then
    echo "until=$(date -u +%FT%T.%NZ) stop=aborted rc=$rc" >> "$preflight_dir/params.txt"
  fi
  true
}

is_number() { [[ $1 =~ ^[0-9]+([.][0-9]+)?$ ]]; }
num_cmp() { awk -v a="$1" -v b="$3" "BEGIN { exit !(a $2 b) }"; } # a, toán tử (< <= > >=), b; số thực

# Giới hạn độ dài fade của rlf, giây ảo (giữ + 2 lần ramp), tính từ CAPTURE_MAX: fade chạy trong khoảng thu (tính từ
# mốc gây sự cố), sau fade còn chừa 20 s cho re-establishment và CAPTURE_POST. wall/ảo lấy 4,5 (đo với fade 2 s hai
# chiều); với fade dài hơn: cần xác minh. CAPTURE_MAX=90 (mặc định): 15 s ảo.
rlf_max_s="$(awk -v m="$capture_max" 'BEGIN { v = int((m - 20) / 4.5); print (v > 0 ? v : 0) }')"

cmd_rlf() {
  need_checkout
  local seconds=2.0 dir fade_rc=0 trigger_epoch trigger_iso since_iso until_iso du model other
  local loss_db=$LOSS_DB ramp_s=0 extra
  # Số giây là tham số đầu nếu không bắt đầu bằng "--"; bỏ trống (kể cả chuỗi rỗng) thì 2.0.
  if [ $# -gt 0 ] && [[ $1 != --* ]]; then seconds=${1:-2.0}; shift; fi
  extra=("$@")
  is_number "$seconds" && num_cmp "$seconds" '>' 0 \
    || die "rlf: số giây phải là số lớn hơn 0 (giây ảo), ví dụ: $0 rlf 2.0 (xem: $0 help rlf)"
  while [ $# -gt 0 ]; do
    case "$1" in
      --loss | --ramp)
        [ $# -ge 2 ] && is_number "$2" || die "rlf: $1 cần một số, ví dụ: --loss 70 hoặc --ramp 1.5"
        if [ "$1" = --loss ]; then loss_db=$2; else ramp_s=$2; fi
        shift 2 ;;
      *) die "rlf: không nhận '$1'; chỉ có --loss DB và --ramp GIÂY (xem: $0 help rlf)" ;;
    esac
  done
  num_cmp "$(echo "$seconds + 2 * $ramp_s" | bc)" '<=' "$rlf_max_s" \
    || die "rlf: giây + 2 × ramp phải ≤ $rlf_max_s s ảo với CAPTURE_MAX=$capture_max; fade dài hơn cần CAPTURE_MAX lớn" \
      "hơn (xem: $0 help rlf)"
  run_begin rlf-split rlf rlf "scenario=fade seconds=$seconds ramp_s=$ramp_s extra_args=${extra[*]}"
  say "fade ${seconds}s (thời gian ảo) kênh từ $du, ${loss_db} dB${extra:+ (${extra[*]})}"
  fade_now "$dir/fade.txt" "$du" "$model" "$seconds" "${extra[@]}" || fade_rc=$?
  cat "$dir/fade.txt"
  capture_end "$dir" "$fade_rc"
  return "$fade_rc"
}

# Kịch bản có tên để thử các nhánh của thủ tục (xem tools/reest_oai). Danh mục và mô tả: catalog() ở đầu file,
# hoặc "./lab.sh help scenario". Ghi chú thêm:
#   cell-change: CU-CP in "Re-establishment on different DU" (rrc_gNB.c:1679).
#   ramp 1,5 + giữ 1 s: UE bắt đầu re-establish ngay lúc yếu dần, T311 (3 s) hết, về IDLE (lab 20261204T092434Z).
#   Fade 3 s đã đủ làm T311 hết (run 20261202T134603Z): chọn cell sau fade mất thêm vài giây.
cmd_scenario() {
  need_checkout
  local name=${1:-} dir rc=0 old_rnti trigger_epoch trigger_iso since_iso until_iso du other model
  catalog_has scenario "$name" || die "scenario: cần tên kịch bản: $(catalog_list scenario) (xem: $0 help scenario)"
  case "$name" in cell-change | crossfade | ping-pong) need_ul_switch "scenario $name" ;; esac
  run_begin "sc-$name" scenario "$name" "scenario=$name"
  case "$name" in
    reestab)
      say "$du: ci force_reestab"
      telnet_cmd "$du" "ci force_reestab" | tee "$dir/action.txt" || rc=$?
      ;;
    idle)
      say "fade 6 s (thời gian ảo) kênh từ $du"
      fade_now "$dir/fade.txt" "$du" "$model" 6 || rc=$?
      cat "$dir/fade.txt"
      ;;
    ul-only)
      say "suy hao đường lên 2 s (thời gian ảo) ở $du, đường xuống giữ nguyên"
      dcs exec -T "$du" python3 - 2 --model 0 < "$lab_dir/fade.py" > "$dir/fade.txt" 2>&1 || rc=$?
      cat "$dir/fade.txt"
      ;;
    short | ramp)
      local args=(0.5)
      [ "$name" = ramp ] && args=(0.5 --ramp 0.75)
      say "fade ${args[*]} (thời gian ảo) kênh từ $du"
      fade_now "$dir/fade.txt" "$du" "$model" "${args[@]}" || rc=$?
      cat "$dir/fade.txt"
      ;;
    double)
      say "fade 2 s kênh từ $du; 15 s sau khi UE bắt đầu re-establish, fade 2 s lần nữa"
      fade_now "$dir/fade.txt" "$du" "$model" 2 || rc=$?
      if [ "$rc" = 0 ]; then wait_ue_reestab_start "$trigger_iso" 60 15 > /dev/null || rc=$?; fi
      if [ "$rc" = 0 ]; then du="$(serving_du)" || rc=$?; fi
      if [ "$rc" = 0 ]; then
        echo "second_fade_du=$du $(date -u +%FT%T.%NZ)" >> "$dir/params.txt"
        fade_now "$dir/fade2.txt" "$du" "$(du_model "$du")" 2 || rc=$?
        cat "$dir/fade.txt" "$dir/fade2.txt"
      fi
      ;;
    crossfade)
      echo "target_du=$other" >> "$dir/params.txt"
      say "chuyển vùng phủ dần trong 2 s: $du -> $other"
      switch_cov "$dir/fade.txt" "$du" "$other" --ramp 2 || rc=$?
      cat "$dir/fade.txt"
      ;;
    ping-pong)
      echo "target_du=$other" >> "$dir/params.txt"
      say "chuyển vùng phủ $du -> $other; 15 s sau khi UE bắt đầu re-establish, chuyển về $du"
      switch_cov "$dir/fade.txt" "$du" "$other" || rc=$?
      if [ "$rc" = 0 ]; then wait_ue_reestab_start "$trigger_iso" 60 15 > /dev/null || rc=$?; fi
      if [ "$rc" = 0 ]; then
        echo "switch_back $(date -u +%FT%T.%NZ)" >> "$dir/params.txt"
        switch_cov "$dir/fade2.txt" "$other" "$du" || rc=$?
        cat "$dir/fade.txt" "$dir/fade2.txt"
      fi
      ;;
    cell-change)
      echo "target_du=$other" >> "$dir/params.txt"
      say "chuyển vùng phủ: $du (model $model) -> $other (model $(du_model "$other"))"
      switch_cov "$dir/fade.txt" "$du" "$other" || rc=$?
      cat "$dir/fade.txt"
      ;;
    du-lost)
      # DU chỉ phục vụ một kết nối telnet. Gửi RNTI vào stdin của chính client UL
      # để lệnh release không phải xếp hàng đến khi đã trả path loss về bình thường.
      say "fade 2 s và kiểm tra RNTI cũ ngay trên kết nối điều khiển $du"
      { trap '' HUP; FADE_UL=0 fade_now "$dir/fade.txt" "$du" "$model" 2; } &
      fade_bg=$!
      (
        trap '' INT HUP
        {
          old_rnti="$(wait_ue_reestab_start "$trigger_iso" 30 --during-fade)" || exit 1
          echo "old_rnti=$old_rnti" >> "$dir/params.txt"
          echo "$old_rnti"
        } | dcs exec -T "$du" python3 -u -c "$(cat "$lab_dir/fade.py")" 2 --du-lost "$FADE_UL" \
              > "$dir/action.txt" 2>&1
      ) || rc=$?
      wait "$fade_bg" || rc=$?
      fade_bg=""
      if [ "$FADE_UL" = 1 ]; then
        sed -n "/^model /p; /^fade virtual=/p; /^path loss after:/p" "$dir/action.txt" | sed "s/^/UL $du: /" >> "$dir/fade.txt"
      fi
      cat "$dir/fade.txt" "$dir/action.txt"
      ;;
    fallback)
      say "fade 2 s (thời gian ảo) kênh từ $du, chạy nền"
      { trap '' HUP; fade_now "$dir/fade.txt" "$du" "$model" 2; } &
      fade_bg=$!
      old_rnti="$(wait_ue_reestab_start "$trigger_iso" 30)" || rc=$?
      echo "old_rnti=$old_rnti" >> "$dir/params.txt"
      if [ "$rc" = 0 ]; then
        say "CU-CP: rrc ctx_rel_req (UE ID duy nhất)"
        telnet_cmd oai-cucp "rrc ctx_rel_req" | tee "$dir/action.txt" || rc=$?
      fi
      wait "$fade_bg" || rc=$?
      fade_bg=""
      cat "$dir/fade.txt"
      ;;
  esac
  capture_end "$dir" "$rc"
  return "$rc"
}

# ---- Kịch bản gây lỗi: nhánh "nhóm 1" của tools/reest_oai/tests/branches.py gây được trên lab ----------------
# Chỉ dùng thứ OAI 2026.w47 có sẵn (telnet ci/rrc, kênh rfsim của UE và DU) và docker; không sửa mã OAI.
#   rel-old-du   như cell-change, rồi DU cũ "ci force_ue_release <RNTI cũ>": DU cũ tự xóa UE, không báo CU-CP
#                (gNB_scheduler_primitives.c:4278); lệnh release DU cũ của CU-CP (#21) gặp RNTI lạ
#                (mac_rrc_dl_handler.c:1109, W)
#   msg4         DU "ci force_reestab"; fade 2 s ngay khi DU nhận Msg3 (CCCH): hết lần phát lại Msg4 (#30)
#   msg4-fb      như scenario fallback; fade thêm 2 s ngay khi DU gửi Msg2: Msg4 RRCSetup hỏng (#17). Fallback gửi
#                RRCSetup nhanh (Msg3 -> Msg4 ~5 ms), ngắn hơn độ trễ nối telnet UE, nên báo từ Msg2, trễ thêm
#                FAULT_DELAY giây (mặc định 0.01) để UE kịp nhận RAR. Fade hai chiều: trúng #17 3/3 (4/12,
#                20261204T090732Z, 091007Z, 091102Z). Chỉ fade đường xuống (FADE_UL=0): chưa trúng lần nào (báo từ
#                Msg3 thì muộn: #18; từ Msg2 thì sớm: mất RAR, Msg3 hỏng: #4); chưa xác minh vì sao hai chiều trúng
#   no-complete  DU "ci force_reestab"; fade 2 s ngay khi DU nhận ACK Msg4: UE không gửi
#                RRCReestablishmentComplete (#32)
#   no-reconf    DU "ci force_reestab"; fade 2 s ngay khi CU-CP sinh RRCReconfiguration sau re-establishment: không
#                có RRCReconfigurationComplete (#50); UE re-establish lần nữa khi DU còn giữ cấu hình chưa áp (#26)
#   e1-pause     docker pause CU-UP, DU "ci force_reestab", 20 s sau unpause để quan sát E1 đến muộn
# Không gây được bằng cách này: fallback khi CU-CP còn context cũ (#9–#17) cần UE không còn DRB, nhưng OAI release
# kết nối RRC ngay khi DRB cuối bị xóa (rrc_gNB_NGAP.c:1888, lab 20261203T175240Z, "ci pdu_session_release 1" của CU-CP).
# msg4-fb để UE về IDLE: chạy xong phải "down" + "up" lại lab (có lúc phải hai lần mới ping qua).
# Fade "đúng lúc": fade.py --wait chờ tín hiệu qua FIFO; fire_when gửi tín hiệu ngay khi docker logs của container in
# dòng khớp (đo trên lab: tín hiệu đi sau dòng log 5–30 ms, cộng một lệnh telnet tới UE).

fade_armed() { # dir, du, model, giây [trễ]: fade.py chờ tín hiệu trên FIFO (fd 7: UE, fd 8: DU khi FADE_UL=1),
  # chạy nền (bỏ qua HUP: xem fade_now); đặt fade_pid, fade_ul_pid. Đầu ghi của FIFO chỉ lab.sh và fire_when giữ (tiến
  # trình chạy nền sau đây đóng fd 7, 8): đóng cả hai thì fade.py đang chờ thấy stdin đóng và thoát, không fade (docker
  # compose exec -T thật có chuyển EOF vào container không: cần xác minh).
  mkfifo "$1/.fire"
  exec 7<> "$1/.fire"
  { trap '' HUP; dcs exec -T oai-nr-ue python3 -u -c "$(cat "$lab_dir/fade.py")" "$4" --model "$3" --wait \
    --delay "${5:-0}"; } < "$1/.fire" > "$1/fade.txt" 2>&1 7>&- &
  fade_pid=$!
  fade_ul_pid=""
  if [ "$FADE_UL" = 1 ]; then
    mkfifo "$1/.fire-ul"
    exec 8<> "$1/.fire-ul"
    { trap '' HUP; dcs exec -T "$2" python3 -u -c "$(cat "$lab_dir/fade.py")" "$4" --model 0 --wait \
      --delay "${5:-0}"; } < "$1/.fire-ul" > "$1/fade-ul.txt" 2>&1 7>&- 8>&- &
    fade_ul_pid=$!
  else
    exec 8> /dev/null
  fi
}

fire_when() { # dir, service, regex: dòng log đầu tiên khớp (từ mốc gây sự cố) -> tín hiệu cho fade_armed
  local dir=$1 svc=$2 rx=$3 cid
  cid="$(docker inspect -f '{{.Id}}' "rfsim5g-$svc")"
  # docker logs thẳng vào container (không qua compose logs): trễ cỡ 1 ms. Chạy trong nhóm tiến trình riêng (setsid,
  # PID = PGID) để fire_stop bỏ được cả timeout, docker logs và grep; gửi tín hiệu xong thì tự bỏ cả nhóm.
  # timeout --foreground: không tách docker logs sang nhóm khác.
  setsid bash -c 'timeout --foreground "$1" docker logs -f --timestamps --since "$2" "$3" 2>&1 \
      | { grep -m1 -E "$4" > "$5/fire.txt" && echo go >&7 && echo go >&8 \
          && date -u +"signal %FT%T.%NZ" >> "$5/fire.txt"; kill 0; }' \
    fire_when "$capture_max" "$trigger_iso" "$cid" "$rx" "$dir" &
  fire_pid=$!
  echo "fire_when: $svc /$rx/" >> "$dir/params.txt"
}

fire_stop() { # bỏ cả nhóm tiến trình của fire_when
  kill -- "-$fire_pid" 2> /dev/null || kill "$fire_pid" 2> /dev/null || true
  wait "$fire_pid" 2> /dev/null || true
  fire_pid=""
}

fire_done() { # dir, [mã lỗi của lệnh gây sự cố]: chờ tín hiệu (tối đa capture_max; lệnh gây sự cố lỗi thì không chờ),
  # đóng FIFO, chờ fade.py, ghi dòng log đã kích hoạt
  local rc=0
  if [ "${2:-0}" = 0 ]; then
    say "chờ dòng log kích hoạt fade (tối đa ${capture_max}s)"
    wait "$fire_pid" 2> /dev/null || true
    fire_pid=""
  else
    fire_stop
  fi
  exec 7>&- 8>&-
  wait "$fade_pid" || rc=$?
  if [ -n "${fade_ul_pid:-}" ]; then
    wait "$fade_ul_pid" || rc=$?
    sed "s/^/UL: /" "$1/fade-ul.txt" >> "$1/fade.txt"
    rm -f "$1/fade-ul.txt"
  fi
  fade_pid="" fade_ul_pid=""
  rm -f "$1/.fire" "$1/.fire-ul"
  echo "fire: $(cut -c1-200 "$1/fire.txt" 2> /dev/null)" >> "$1/params.txt"
  cat "$1/fade.txt"
  return "$rc"
}

cmd_fault() {
  need_checkout
  local name=${1:-} dir rc=0 du model other old_rnti trigger_epoch trigger_iso since_iso until_iso
  catalog_has fault "$name" || die "fault: cần tên lỗi: $(catalog_list fault) (xem: $0 help fault)"
  [ "$name" != rel-old-du ] || need_ul_switch "fault $name"
  # RNTI cũ đọc trước run_begin để ghi vào dòng đầu params.txt; run_begin vẫn kiểm UE có IP và DU phục vụ.
  du="$(serving_du)" || die "không xác định được DU đang phục vụ UE (cần đúng một DU giữ UE): chạy $0 status"
  old_rnti="$(telnet_cmd "$du" "ci get_single_rnti" | sed -nE 's/.*single UE RNTI ([0-9a-f]+).*/\1/p')"
  [ -n "$old_rnti" ] || die "không đọc được RNTI của UE ở $du"
  run_begin "ft-$name" fault "$name" "fault=$name old_rnti=$old_rnti"
  case "$name" in
    rel-old-du)
      echo "target_du=$other" >> "$dir/params.txt"
      say "chuyển vùng phủ: $du -> $other, rồi $du: ci force_ue_release $old_rnti"
      switch_cov "$dir/fade.txt" "$du" "$other" || rc=$?
      cat "$dir/fade.txt"
      if [ "$rc" = 0 ]; then
        telnet_cmd "$du" "ci force_ue_release $old_rnti" | tee -a "$dir/action.txt" || rc=$?
      fi
      ;;
    msg4 | no-complete | no-reconf)
      fade_armed "$dir" "$du" "$model" 2
      case "$name" in
        msg4) fire_when "$dir" "$du" 'Received SDU for CCCH' ;;
        no-complete) fire_when "$dir" "$du" 'Received Ack of Msg4' ;;
        no-reconf) fire_when "$dir" oai-cucp 'Generate RRCReconfiguration after re-establishment' ;;
      esac
      say "$du: ci force_reestab"
      telnet_cmd "$du" "ci force_reestab" | tee -a "$dir/action.txt" || rc=$?
      fire_done "$dir" "$rc" || rc=$?
      ;;
    msg4-fb)
      fade_armed "$dir" "$du" "$model" 2 "${FAULT_DELAY:-0.01}"
      fire_when "$dir" "$du" 'Generating RA-Msg2 DCI'
      say "fade 2 s kênh từ $du, chạy nền; CU-CP rrc ctx_rel_req khi UE bắt đầu re-establish"
      { trap '' HUP; fade_now "$dir/fade-cause.txt" "$du" "$model" 2; } 7>&- 8>&- &
      fade_bg=$!
      wait_ue_reestab_start "$trigger_iso" 30 > /dev/null || rc=$?
      if [ "$rc" = 0 ]; then
        telnet_cmd oai-cucp "rrc ctx_rel_req" | tee -a "$dir/action.txt" || rc=$?
      fi
      wait "$fade_bg" || rc=$?
      fade_bg=""
      fire_done "$dir" "$rc" || rc=$?
      ;;
    e1-pause)
      say "pause oai-cuup, $du: ci force_reestab, unpause sau 20 s"
      pause_started=1
      if dc pause oai-cuup; then
        { sleep 20; dcs unpause oai-cuup && echo "unpause oai-cuup $(date -u +%FT%T.%NZ)" >> "$dir/params.txt"; } &
        unpause_pid=$!
        telnet_cmd "$du" "ci force_reestab" | tee -a "$dir/action.txt" || rc=$?
      else
        rc=$?
      fi
      ;;
  esac
  if [ -n "$unpause_pid" ]; then
    # Không thoát khi CU-UP còn pause: lượt chạy kế tiếp sẽ hỏng E1, đóng terminal thì tiến trình nền chết theo.
    say "chờ unpause oai-cuup (20 s sau lúc pause)"
    if wait "$unpause_pid"; then pause_started=""; else rc=$?; fi
    unpause_pid=""
  fi
  capture_end "$dir" "$rc"
  return "$rc"
}

cmd_logs() { need_checkout; dc logs -f --tail="${1:-50}" "${ran_services[@]}"; }
cmd_down() { need_checkout; dc down; }
cmd_compose() { need_checkout; dc "$@"; }

# Web hiển thị kết quả phân tích (tools/reest_oai/web/server.py). PID và log nằm trong lab/.web/.
# Mặc định nghe 127.0.0.1 và IP Tailscale của máy (nếu có), không nghe IP public.
# Đổi địa chỉ: WEB_HOST="127.0.0.1 10.0.0.5" WEB_PORT=9000 ./lab.sh web start (trang không có đăng nhập).
# Múi giờ hiển thị: REEST_TZ=Asia/Ho_Chi_Minh (tên IANA); không đặt thì theo múi giờ của máy.
web_py="$lab_dir/../tools/reest_oai/web/server.py"
web_state="$lab_dir/.web"
web_pid_file="$web_state/server.pid"
web_log="$web_state/server.log"
web_hosts() { echo "${WEB_HOST:-127.0.0.1 $(tailscale ip -4 2>/dev/null | head -1 || true)}"; }
web_port="${WEB_PORT:-8765}"

web_pid() { # in PID nếu server của lab đang chạy (chỉ nhận đúng tiến trình server.py đã ghi PID)
  local pid cmd
  [ -f "$web_pid_file" ] || return 1
  pid="$(cat "$web_pid_file")"
  [ -r "/proc/$pid/cmdline" ] || return 1
  cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline")"
  [[ $cmd == *" $web_py "* ]] || return 1
  echo "$pid"
}

web_tz() { # múi giờ hiển thị ghi trong log ở lần khởi động gần nhất
  awk '/^--- .* start/ {t = ""} /^reest_oai tz: / {sub(/^reest_oai tz: /, ""); t = $0} END {print t}' "$web_log" 2>/dev/null
}

web_urls() { # các địa chỉ ghi trong log ở lần khởi động gần nhất
  awk '/^--- .* start/ {n = 0; delete u} /^reest_oai web: http/ {u[++n] = $3} END {for (i = 1; i <= n; i++) printf "%s%s", (i > 1 ? " " : ""), u[i]}' \
    "$web_log" 2>/dev/null
}

web_start() {
  local pid t=0 h host_args=() web_hosts
  web_hosts="$(web_hosts)"
  if pid="$(web_pid)"; then
    echo "nạp lại mã phân tích và log của web đang chạy (PID $pid)"
    web_stop
  fi
  for h in $web_hosts; do host_args+=(--host "$h"); done
  [ -f "$web_py" ] || die "không thấy $web_py"
  if ss -ltnH "sport = :$web_port" | grep -q .; then
    die "cổng $web_port đã có tiến trình khác nghe; đặt WEB_PORT=<cổng khác>"
  fi
  mkdir -p "$web_state"
  printf '\n--- %s start %s port %s\n' "$(date -u +%FT%TZ)" "$web_hosts" "$web_port" >> "$web_log"
  echo "đang phân tích lại các lượt trong $runs_dir"
  nohup python3 -B "$web_py" --runs "$runs_dir" "${host_args[@]}" --port "$web_port" >> "$web_log" 2>&1 < /dev/null &
  echo $! > "$web_pid_file"
  h="${host_args[1]}"
  [ "$h" = 0.0.0.0 ] && h=127.0.0.1
  until curl --max-time 2 -fs -o /dev/null "http://$h:$web_port/" 2>/dev/null; do
    web_pid > /dev/null || { tail -5 "$web_log" >&2; rm -f "$web_pid_file"; die "web không khởi động được (log: $web_log)"; }
    ((t += 1)) && ((t <= 600)) || die "web chưa sẵn sàng, xem $web_log"
    sleep 0.5
  done
  echo "web chạy: $(web_urls) (PID $(cat "$web_pid_file"), giờ theo $(web_tz), log: $web_log)"
  [ "$web_hosts" = 127.0.0.1 ] && echo "xem từ máy khác: ssh -L $web_port:127.0.0.1:$web_port <máy lab>"
  return 0
}

web_stop() {
  local pid t=0
  if ! pid="$(web_pid)"; then
    rm -f "$web_pid_file"
    echo "web không chạy"
    return 0
  fi
  kill "$pid"
  while kill -0 "$pid" 2>/dev/null; do
    ((t += 1)) && ((t <= 10)) || { kill -9 "$pid"; break; }
    sleep 0.5
  done
  rm -f "$web_pid_file"
  echo "đã tắt web (PID $pid)"
}

cmd_web() {
  local pid
  case "${1:-status}" in
    start) web_start ;;
    stop) web_stop ;;
    restart) web_stop; web_start ;;
    status)
      if pid="$(web_pid)"; then
        echo "web đang chạy: $(web_urls) (PID $pid, giờ theo $(web_tz), từ $(ps -o lstart= -p "$pid"))"
      else
        echo "web không chạy (bật: $0 web start)"
      fi ;;
    logs) [ -f "$web_log" ] || die "chưa có log web"; tail -f -n "${2:-50}" "$web_log" ;;
    *) die "web: start | stop | restart | status | logs [n]" ;;
  esac
}

# ---- Help -----------------------------------------------------------------------------------------------------
# "./lab.sh help" in tổng quan; "./lab.sh help <chủ đề>" in chi tiết; "./lab.sh help all" in tất cả.
cmd_stats() { python3 -B "$lab_dir/../tools/reest_oai/statistics_report.py" "$@"; }
help_stats() { cmd_stats --help; }
cmd_validate() { python3 -B "$lab_dir/../tools/reest_oai/validation_report.py" "$@"; }
help_validate() { cmd_validate --help; }
help_topics="lab rlf scenario fault capture run env web tool stats validate"

usage() {
  cat <<EOF
Cách dùng: $0 <lệnh> [tham số]
Chi tiết:  $0 help <chủ đề>     chủ đề: ${help_topics// / | } | all

Dựng và kiểm tra lab                                    [help lab]
  setup | pull | up | status | baseline | logs [n] | down
  telnet <container> <lệnh>...
  compose <tham số docker compose>...

Gây sự cố và thu log vào lab/runs/<UTC>-<nhãn>/         [help capture, help run]
  rlf [giây] [--loss DB] [--ramp GIÂY]                  [help rlf]
  scenario <tên>                                        [help scenario]
      $(catalog_list scenario)
  fault <tên>                                           [help fault]
      $(catalog_list fault)

Xem kết quả                                             [help web, help tool]
  web [start | stop | restart | status | logs [n]]
  stats [--scenario rlf] [--loss DB] [--export csv]      [help stats]
  validate [tên-lượt] [--issues]   so log gNB với UE    [help validate]
  python3 tools/reest_oai/reest_oai.py <thư mục run>

Biến môi trường                                         [help env]
  FADE_UL, CAPTURE_PRE, CAPTURE_POST, CAPTURE_IDLE, CAPTURE_MAX, CAPTURE_WAIT, FAULT_DELAY,
  OAI_LAB_CPUSET, WEB_HOST, WEB_PORT, REEST_TZ
EOF
}

help_lab() {
  cat <<EOF
DỰNG VÀ KIỂM TRA LAB
  setup        kiểm Docker Compose >= 2.36.0, /dev/net/tun, module sctp; clone OAI $OAI_REF vào lab/upstream/,
               kiểm commit $OAI_COMMIT, kiểm cú pháp Compose
  pull         tải image Core (OAI CN5G) và gNB/UE tag $TAG
  up           chạy theo thứ tự: Core (mysql, AMF, SMF, UPF, ext-dn) -> CU-CP (NGSetup) -> CU-UP (E1 Setup)
               -> UE (server rfsim) -> oai-du PCI 0 (F1 Setup, UE có IP) -> oai-du2 PCI 1 (đỗ ở $LOSS_DB dB)
  status       trạng thái container, IP oaitun_ue1, DU đang phục vụ UE, ping 5 gói tới oai-ext-dn ($ext_dn_ip)
  baseline     không gây sự cố: lưu log mọi container, ping 10 gói, phiên bản vào lab/runs/<UTC>-baseline/
  logs [n]     theo dõi log gNB (CU-CP, CU-UP, 2 DU) và UE, bắt đầu từ n dòng cuối (mặc định 50)
  down         gỡ toàn bộ container và network của lab (sau du-lost, msg4-fb, hoặc khi ping không qua: down + up)
  telnet <container> <lệnh>...
               gửi lệnh tới telnet server 127.0.0.1:9090 trong container, đọc tới prompt rồi mới đóng.
               Nhiều lệnh thì mỗi lệnh một tham số. Container có telnet và lệnh hay dùng:
                 oai-cucp    module rrc:  "rrc ctx_rel_req" (xin AMF release UE)
                 oai-du      module ci + channelmod:  "ci get_single_rnti", "ci force_reestab",
                 oai-du2       "ci force_ue_release <RNTI>", "channelmod show current" (model 0 = đường lên)
                 oai-nr-ue   channelmod + rfsimu:  "channelmod show current", "rfsimu vtime"
                             (model 0 = đường xuống từ oai-du, model 1 = từ oai-du2)
               Ví dụ: $0 telnet oai-du "ci get_single_rnti"
               Không gửi lệnh telnet tới UE khi đang có rlf/scenario/fault: server UE chỉ phục vụ một kết nối.
  compose ...  chạy docker compose với đúng các file của lab, ví dụ: $0 compose config oai-nr-ue,
               $0 compose exec oai-nr-ue bash
Mức kênh: bình thường $NOMINAL_DB dB, fade và DU không phục vụ $LOSS_DB dB (path loss chanmod rfsim). Lab là một gNB
gồm CU-CP, CU-UP và hai DU, mỗi DU một cell; UE nghe cả hai DU, DU nào ở $NOMINAL_DB dB là DU phục vụ.
EOF
}

help_rlf() {
  cat <<EOF
rlf [giây] [--loss DB] [--ramp GIÂY]     thư mục: lab/runs/<UTC>-rlf-split/, tên trên web: "Thử suy hao kênh"
  Fade kênh của DU đang phục vụ rồi trả lại $NOMINAL_DB dB. Hai chiều (đường xuống ở UE, đường lên ở DU) khi FADE_UL=1.
  giây         thời gian giữ suy hao, giây ảo của rfsim (mặc định 2.0, lớn hơn 0); bỏ trống được, ví dụ: rlf --loss 70
               giây + 2 × ramp tối đa $rlf_max_s s ảo, tính từ CAPTURE_MAX=$capture_max: (CAPTURE_MAX − 20) / 4,5.
               Fade chạy trong khoảng thu log và chừa 20 s sau fade; tăng CAPTURE_MAX để fade dài hơn.
               wall/ảo 4,5 đo với fade 2 s hai chiều; với fade dài: cần xác minh.
  --loss DB    mức suy hao khi fade (mặc định $LOSS_DB)
  --ramp GIÂY  yếu dần trong GIÂY, giữ "giây", mạnh dần trong GIÂY (mặc định 0 = một bước)
  Ví dụ:
    $0 rlf                    $LOSS_DB dB trong 2 s ảo
    $0 rlf 0.3                quá ngắn: lab 2/12 không có re-establishment (n=1, fade chỉ đường xuống)
    $0 rlf 3 --loss 70        70 dB trong 3 s
    $0 rlf 1 --ramp 1.5       yếu dần 1,5 s, giữ 1 s, mạnh dần 1,5 s (lab 4/12: T311 hết, UE về IDLE)
  Thời gian ảo chạy chậm hơn đồng hồ máy (wall/ảo khoảng 4,5 khi fade hai chiều): 2 s ảo mất khoảng 9 s thật.
  Fade 3 s đã đủ làm T311 (3 s) hết (run 20261202T134603Z): chọn lại cell sau fade mất thêm vài giây.
  fade.py (lab/fade.py, chạy trong container) còn các chế độ --switch, --set, --wait, --nominal; lab.sh tự dùng
  chúng trong scenario/fault nên rlf không nhận. Xem: python3 lab/fade.py -h
EOF
}

help_scenario() {
  echo "scenario <tên>     thư mục: lab/runs/<UTC>-sc-<tên>/; cạnh mỗi tên là tiêu đề hiện trên web"
  echo "  Kịch bản có tên, cố định tham số để chạy lại được. Thời gian là giây ảo; mọi fade hai chiều khi FADE_UL=1."
  echo "  'Kết quả' là điều đã thấy trên lab; kết quả thật của từng lượt xem ở web hoặc tool."
  echo
  catalog_help scenario
  cat <<EOF

  Ví dụ: $0 scenario cell-change    (chạy lại lần nữa để quay về DU cũ)
  Các kịch bản dùng lại kênh và lệnh telnet có sẵn của OAI $OAI_REF; không sửa mã OAI.
EOF
}

help_fault() {
  echo "fault <tên>        thư mục: lab/runs/<UTC>-ft-<tên>/; cạnh mỗi tên là tiêu đề hiện trên web"
  echo "  Gây đúng một nhánh lỗi gNB (bảng nhánh trong tools/reest_oai/tests/branches.py, số #N là số bản tin)."
  echo "  Fade 'đúng lúc': fade.py chờ sẵn, lab.sh theo dõi docker logs và báo khi gNB in dòng log khớp"
  echo "  (trễ 5–30 ms sau dòng log, cộng một lệnh telnet). Dòng log đã kích hoạt ghi ở fire.txt."
  echo
  catalog_help fault
  cat <<EOF

  FAULT_DELAY (mặc định 0.01 s, chỉ msg4-fb): chờ thêm sau tín hiệu để UE kịp nhận RAR.
  Không gây được trên lab này: fallback khi CU-CP còn context cũ (#9–#17, cần UE không còn DRB nhưng OAI release
  RRC ngay khi DRB cuối bị xóa); #5.5 (giới hạn 16 UE cố định khi build).
EOF
}

help_capture() {
  cat <<EOF
TRÌNH TỰ MỘT LƯỢT rlf / scenario / fault
  1. Kiểm tên và tham số (sai thì dừng, chưa động vào lab).
  2. Kiểm UE có IP trên oaitun_ue1 và đúng một DU đang giữ UE ("ci get_single_rnti" ở từng DU).
  3. Ping 4 gói/giây tới $ext_dn_ip. Sau 2 s chưa có phản hồi thì dừng trước trigger (preflight_failed).
  4. Ghi mốc gây sự cố (trigger), gây sự cố.
  5. Mỗi 2 s chép log gNB tạm và chạy tool (--check --gap CAPTURE_WAIT) để biết phiên đã có kết luận chưa.
  6. Dừng thu khi một trong ba điều kiện (ghi stop= trong params.txt):
       final       mọi phiên re-establishment đã có kết luận, chờ thêm CAPTURE_POST giây cho bản tin đến muộn
       no_reestab  sau CAPTURE_IDLE giây kể từ mốc gây sự cố vẫn không có phiên nào
       max         quá CAPTURE_MAX giây; phiên còn dở hiện "Chưa đủ log"
     Lỗi thao tác ghi trigger_error, lỗi phân tích kéo dài tới cuối cửa sổ ghi analysis_error.
  7. Chép log mọi container trong cùng cửa sổ [trigger − CAPTURE_PRE, until], ghi versions.txt, rồi
     mới ghi until= stop= vào params.txt (trước đó web coi lượt là đang thu).
  Giá trị hiện tại: CAPTURE_PRE=$capture_pre CAPTURE_POST=$capture_post CAPTURE_IDLE=$capture_idle CAPTURE_MAX=$capture_max CAPTURE_WAIT=$capture_wait (giây, đồng hồ máy)
  Dừng giữa chừng (lỗi, Ctrl-C, đóng terminal) sau bước 4 thì params.txt ghi stop=aborted rc=<mã thoát>, không theo
  ba điều kiện trên: fault e1-pause được unpause CU-UP trước tiên; ping nền bị dừng; log tới lúc dừng được chép như
  bước 7. fade.py không bị ngắt giữa chừng (từng làm UE crash): Ctrl-C hay đóng terminal trong lúc fade chạy thì
  lab.sh chờ fade xong rồi mới dọn; fade.py của fault còn chờ tín hiệu thì tự thoát, không fade. Client docker của
  fade và của phần dọn chạy trong session riêng nên Ctrl-C lần nữa không cắt ngang. Cần xác minh trên lab (mới thử
  bằng docker giả).
  Mỗi lúc chỉ chạy một lượt.
EOF
}

help_run() {
  cat <<EOF
THƯ MỤC MỘT LƯỢT: lab/runs/<UTC>-<nhãn>/     nhãn: baseline, rlf-split, sc-<tên>, ft-<tên>
  params.txt    điều kiện chạy, dạng key=value. Dòng đầu luôn có:
                  mode kind (rlf|scenario|fault) name serving_du fade_ul nominal_db loss_db
                  + rlf: scenario=fade seconds ramp_s extra_args; scenario: scenario; fault: fault old_rnti
                các dòng sau: trigger since capture_*; target_du, old_rnti, second_fade_du, switch_back, fire_when,
                fire, unpause (tùy kịch bản); ping_end until stop trigger_rc (khi thu xong) hoặc until stop=aborted rc
                (khi lab.sh dừng giữa chừng)
  du.log du2.log cucp.log cuup.log   log gNB, đầu vào duy nhất của tool phân tích
  ue.log        chỉ validate dùng log UE để đối chiếu kết luận gNB
  core.log      lưu log mạng lõi để tra cứu
  ping.txt      ping -D suốt lượt chạy
  fade.txt fade2.txt   lệnh kênh đã gửi, thời gian ảo/thật (dòng "UL ..." là đường lên ở DU)
  action.txt    lệnh telnet đã gửi (reestab, fallback, du-lost, fault)
  fire.txt      dòng log gNB đã kích hoạt fade đúng lúc (fault)
  versions.txt  OAI ref/commit, Docker, OAI_LAB_CPUSET, digest image, revision binary in ra
Báo số đo luôn kèm điều kiện lab: tag, cpuset, tham số fade (params.txt), n.
EOF
}

help_env() {
  cat <<EOF
BIẾN MÔI TRƯỜNG (đặt trước lệnh, ví dụ: FADE_UL=0 $0 rlf 2)
  FADE_UL=1        1: fade hai chiều (đường xuống ở UE và đường lên ở DU); 0: chỉ đường xuống   [hiện: $FADE_UL]
                   0 không dùng được với kịch bản đổi vùng phủ (cell-change, crossfade, ping-pong, rel-old-du):
                   đường lên của oai-du2 đỗ ở $LOSS_DB dB từ lúc up, chỉ FADE_UL=1 mới đổi nó
  CAPTURE_PRE=10   giây log lấy trước mốc gây sự cố                                                 [hiện: $capture_pre]
  CAPTURE_POST=5   giây chờ thêm sau khi mọi phiên có kết luận                                      [hiện: $capture_post]
  CAPTURE_IDLE=20  không có re-establishment sau từng ấy giây thì dừng                              [hiện: $capture_idle]
  CAPTURE_MAX=90   giới hạn thời gian thu tính từ mốc gây sự cố; cũng giới hạn độ dài fade của rlf  [hiện: $capture_max]
  CAPTURE_WAIT=5   khi đang thu, bản tin thiếu chỉ coi là chặn sau từng ấy giây log                 [hiện: $capture_wait]
  FAULT_DELAY=0.01 fault msg4-fb: chờ thêm sau tín hiệu Msg2 rồi mới fade                            [hiện: ${FAULT_DELAY:-0.01}]
  OAI_LAB_CPUSET=1-3  tập CPU cho mọi container RAN/Core, áp dụng lúc up; giữ cố định giữa các lần đo
  WEB_HOST, WEB_PORT, REEST_TZ: xem $0 help web
Hằng số trong lab.sh (không đổi bằng biến): NOMINAL_DB=$NOMINAL_DB, LOSS_DB=$LOSS_DB (phải khớp compose.split.yaml).
EOF
}

help_web() {
  cat <<EOF
web [start | stop | restart | status | logs [n]]     mặc định: status
  Trang xem kết quả phân tích mọi lượt trong lab/runs (tools/reest_oai/web/server.py). Mỗi lượt: tên kịch bản,
  kết luận từng phiên, cell, ba số đo từ t_req, sơ đồ 21 bước, bản tin, bằng chứng và đoạn log gốc. Chỉ đọc
  log gNB. Mỗi lần start nạp lại mã và phân tích lại toàn bộ lượt trước khi phục vụ, kể cả khi web đang chạy.
  Kết quả chỉ giữ trong RAM. Tự làm mới khi có lượt mới. Trang không có đăng nhập.
  start / stop / restart / status   PID và log ở lab/.web/
  logs [n]         theo dõi log của web
  WEB_HOST="ip1 ip2"   địa chỉ nghe (mặc định 127.0.0.1 và IP Tailscale nếu có)    [hiện: $(web_hosts)]
  WEB_PORT=8765        cổng                                                       [hiện: $web_port]
  REEST_TZ=Asia/Ho_Chi_Minh   múi giờ hiển thị (IANA); mặc định múi giờ máy. Tên run và log vẫn theo UTC.
EOF
}

help_tool() {
  cat <<EOF
python3 tools/reest_oai/reest_oai.py <thư mục run> [tùy chọn]
  Dựng lại thủ tục RRC re-establishment chỉ từ log gNB (du.log, du2.log nếu có, cucp.log, cuup.log): tìm các
  phiên, xếp 58 bản tin vào 21 bước, kiểm bằng chứng hai phía cho F1AP/E1AP, kết luận mỗi phiên:
    SUCCESS             phục hồi xong                FALLBACK_RRCSETUP   CU-CP chuyển sang RRCSetup
    FAILED              dừng ở một bước (nêu bản tin và thứ thiếu)      DROPPED   CU-CP bỏ yêu cầu
    NO_REESTABLISHMENT  DU mất UE nhưng không có yêu cầu re-establish   INCOMPLETE  log chưa đủ để kết luận
    E1_LATE             CU-UP xử lý muộn, chưa xác nhận DRB            ANALYSIS_ERROR  lỗi công cụ
    RRC_CONFIRMED       CU-CP nhận đủ hai Complete, thiếu log debug để kiểm chứng toàn bộ luồng
  Đo cfg_recovery_ms và drb_recovery_ms tính từ t_req; xếp loại cell (cùng cell / khác DU).
  Tùy chọn:
    --du --du2 --cucp --cuup FILE   chỉ định từng log thay cho thư mục run
    --print            in toàn bộ ra stdout (mặc định ở terminal: giao diện chọn phiên)
    --session N        chỉ in phiên N (với --print)
    -v, --verbose      in bằng chứng, IE, [SRC] mã OAI của từng bản tin
    --log [--out FILE] ghi báo cáo đầy đủ ra file
    --tz TÊN           múi giờ hiển thị (mặc định REEST_TZ hoặc múi giờ máy)
    --check [--gap S]  một dòng "sessions=N final=0|1 outcomes=..." (lab.sh dùng khi đang thu)
  Ví dụ: python3 tools/reest_oai/reest_oai.py lab/runs/<run> --print -v
  Kiểm thử: python3 -m unittest discover -s tools/reest_oai/tests (mỗi nhánh log gNB một test)
EOF
}

cmd_help() {
  local t=${1:-} x
  case "$t" in
    "") usage ;;
    all) usage; for x in $help_topics; do echo; "help_$x"; done ;;
    *)
      [[ " $help_topics " == *" $t "* ]] || die "help: chủ đề $(echo "$help_topics" | sed 's/ / | /g') | all"
      "help_$t" ;;
  esac
}

cmd_telnet() {
  need_checkout
  local svc=${1:-}
  case "$svc" in oai-cucp | oai-du | oai-du2 | oai-nr-ue) ;;
    *) die "telnet: container có telnet: oai-cucp | oai-du | oai-du2 | oai-nr-ue (xem: $0 help lab)" ;; esac
  [ $# -ge 2 ] || die "telnet: cần ít nhất một lệnh, ví dụ: $0 telnet oai-du \"ci get_single_rnti\""
  telnet_cmd "$@"
}

case "${1:-}" in
  rlf | scenario | fault)
    exec 9<"$lab_dir"
    flock -n 9 || die "một lượt khác đang điều khiển lab"
    c=$1; shift; "cmd_$c" "$@" ;;
  setup | pull | up | status | baseline | stats | validate | telnet | web | logs | down | compose | help)
    c=$1; shift; "cmd_$c" "$@" ;;
  -h | --help) usage ;;
  *) usage; exit 1 ;;
esac
