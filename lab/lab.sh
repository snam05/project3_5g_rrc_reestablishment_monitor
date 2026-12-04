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

# Fade đường xuống (model của DU ở UE) và, khi FADE_UL=1 (mặc định), đường lên (model 0 ở DU đó) cùng lúc. Hai bản
# fade.py tự đếm thời gian ảo của rfsim nên cùng hết; lệch lúc bắt đầu là độ trễ docker exec (cỡ 0,1 s đồng hồ máy).
FADE_UL="${FADE_UL:-1}"
fade_now() { # out, du, model, giây, [tham số thêm cho fade.py]: chờ xong; out = log (đường lên thêm tiền tố "UL")
  local out=$1 du=$2 model=$3 sec=$4 rc=0 ul_pid=""
  shift 4
  if [ "$FADE_UL" = 1 ]; then
    dc exec -T "$du" python3 - "$sec" --model 0 "$@" < "$lab_dir/fade.py" > "$out.ul" 2>&1 &
    ul_pid=$!
  fi
  dc exec -T oai-nr-ue python3 - "$sec" --model "$model" "$@" < "$lab_dir/fade.py" > "$out" 2>&1 || rc=$?
  if [ -n "$ul_pid" ]; then
    wait "$ul_pid" || rc=$?
    sed "s/^/UL $du: /" "$out.ul" >> "$out"
    rm -f "$out.ul"
  fi
  return "$rc"
}

# UE sang vùng phủ của DU kia: đường xuống đổi vai hai model ở UE (fade.py --switch); FADE_UL=1 thì đường lên ở DU cũ
# xuống mức đỗ, ở DU mới lên mức bình thường, cùng lúc.
switch_cov() { # out, du, other, [tham số thêm cho fade.py, ví dụ --ramp 2]
  local out=$1 du=$2 other=$3 rc=0 p1="" p2=""
  shift 3
  if [ "$FADE_UL" = 1 ]; then
    dc exec -T "$du" python3 - --set 65 --model 0 "$@" < "$lab_dir/fade.py" > "$out.ul1" 2>&1 &
    p1=$!
    dc exec -T "$other" python3 - --set 10 --model 0 "$@" < "$lab_dir/fade.py" > "$out.ul2" 2>&1 &
    p2=$!
  fi
  dc exec -T oai-nr-ue python3 - --switch "$(du_model "$du")" "$(du_model "$other")" "$@" < "$lab_dir/fade.py" \
    > "$out" 2>&1 || rc=$?
  if [ -n "$p1" ]; then
    wait "$p1" || rc=$?
    wait "$p2" || rc=$?
    { sed "s/^/UL $du: /" "$out.ul1"; sed "s/^/UL $other: /" "$out.ul2"; } >> "$out"
    rm -f "$out.ul1" "$out.ul2"
  fi
  return "$rc"
}

# File OAI nạp trước, compose.split.yaml nạp sau để ghi đè. --project-directory giữ cho các đường dẫn
# tương đối trong file OAI (../../conf_files/...) được hiểu từ thư mục 5g_rfsimulator_e1.
dc() {
  docker compose --project-directory "$compose_dir" --env-file "$versions_env" \
    -f "$compose_dir/docker-compose.yaml" -f "$overlay" "$@"
}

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
  mkdir -p "$dir"
  echo "$dir"
}

write_versions() { # file
  {
    echo "oai_ref=$OAI_REF"
    echo "oai_commit=$(git -C "$oai_dir" rev-parse HEAD)"
    echo "docker_compose=$(docker compose version --short)"
    echo "docker_server=$(docker version --format '{{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}')"
    echo "OAI_LAB_CPUSET=${OAI_LAB_CPUSET:-1-3}"
    echo "# image: tag digest arch"
    dc images -q | sort -u | xargs -r docker image inspect \
      --format '{{index .RepoTags 0}} {{index .RepoDigests 0}} {{.Architecture}}'
    echo "# revision mà binary gNB/UE in ra khi khởi động"
    dc logs --no-color "${gnb_services[@]}" oai-nr-ue 2>/dev/null | grep -m 4 -E 'Version:|Hash' || true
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

# Khoảng lớn nhất giữa hai phản hồi ping liên tiếp (ping -D in epoch ở đầu mỗi dòng).
ping_gap() { # ping.txt
  awk -F'[][]' '/bytes from/ { t = $2 + 0; if (prev && t - prev > gap) { gap = t - prev; a = prev; b = t } prev = t; n++ }
    END { if (n) printf "replies=%d max_gap=%.3fs (%.3f -> %.3f)\n", n, gap, a, b; else print "replies=0" }' "$1"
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

# Thu log của một lần chạy vào thư mục run: 4 log RAN, core.log, versions.txt, summary.txt.
collect_run() { # dir, since, until (UTC ISO)
  local dir=$1 since=$2 until=$3 gnb_logs=() svc
  snapshot_logs "$dir" "$since" "$until"
  for svc in "${gnb_services[@]}"; do gnb_logs+=("$dir/$(log_name "$svc").log"); done
  write_versions "$dir/versions.txt"
  {
    echo "# UE"
    grep -nE 'RLF|T310|T311|T301|re-establishment|Reestablishment|re-established|RRCSetup' "$dir/ue.log" || true
    echo "# gNB"
    grep -nE 'Reestablishment RNTI|RRCReestablishment|Received RRC(Reestablishment|Reconfiguration)Complete|RRCSetup|Release' \
      "${gnb_logs[@]}" || true
    if [ -f "$dir/ping.txt" ]; then
      echo "# ping"
      ping_gap "$dir/ping.txt"
      tail -2 "$dir/ping.txt"
    fi
  } > "$dir/summary.txt"
  cat "$dir/summary.txt"
  echo "đã lưu: $dir"
}

# Ping 4 gói/giây suốt lượt chạy để có gói DRB cho bước 15 và thấy đoạn mất (chạy nền). stop_ping dừng nó
# khi thu xong; -w chỉ là giới hạn an toàn nếu lab.sh bị ngắt.
start_ping() { # dir
  dc exec -T oai-nr-ue ping -D -n -I oaitun_ue1 -i 0.25 -W 1 -w "$((capture_max + 60))" "$ext_dn_ip" \
    < /dev/null > "$1/ping.txt" 2>&1 &
  ping_pid=$!
}

stop_ping() {
  # SIGINT để ping in dòng thống kê cuối.
  dc exec -T oai-nr-ue pkill -INT -f "^ping -D -n -I oaitun_ue1" > /dev/null 2>&1 || true
  wait "$ping_pid" 2>/dev/null || true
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

capture_begin() { # dir: ghi mốc gây sự cố; đặt trigger_epoch, trigger_iso, since_iso
  trigger_epoch="$(date +%s.%N)"
  trigger_iso="$(utc_iso "$trigger_epoch")"
  since_iso="$(utc_iso "$(echo "$trigger_epoch - $capture_pre" | bc)")"
  {
    echo "trigger=$trigger_iso since=$since_iso"
    echo "capture_pre=$capture_pre capture_post=$capture_post capture_max=$capture_max" \
      "capture_idle=$capture_idle capture_wait=$capture_wait"
  } >> "$1/params.txt"
}

capture_status() { # thư mục log tạm -> "sessions=N final=0|1 outcomes=..."
  python3 "$reest_py" "$1" --check --gap "$capture_wait" 2>/dev/null | tail -1
}

# Chờ tới khi đủ điều kiện dừng, rồi dừng ping và chép log cuối vào thư mục run.
capture_end() { # dir
  local dir=$1 tmp st elapsed reason="" final_at=""
  tmp="$(mktemp -d)"
  say "chờ kết luận (tối đa ${capture_max}s từ lúc gây sự cố)"
  while :; do
    snapshot_logs "$tmp" "$since_iso" ""
    st="$(capture_status "$tmp")"
    elapsed="$(echo "$(date +%s.%N) - $trigger_epoch" | bc)"
    printf '  +%5.1fs  %s\n' "$elapsed" "${st:-tool không trả kết quả}"
    if [[ "$st" == *"final=1"* ]]; then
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
      break
    fi
    sleep 2
  done
  rm -rf "$tmp"
  stop_ping
  until_iso="$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)"
  echo "until=$until_iso stop=$reason last_check=${st// /,}" >> "$dir/params.txt"
  case "$reason" in
    final) echo "mọi phiên đã có kết luận, đã chờ thêm ${capture_post}s" ;;
    no_reestab) echo "không xảy ra re-establishment trong ${capture_idle}s sau khi gây sự cố" ;;
    max) echo "quá ${capture_max}s: phiên chưa có kết luận sẽ là \"Chưa đủ log\"" ;;
  esac
  collect_run "$dir" "$since_iso" "$until_iso"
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
wait_ue_reestab_start() { # started, timeout(s)
  local started=$1 timeout=$2 t=0 line
  # Không dùng grep -m1: grep thoát sớm làm "docker compose logs" nhận SIGPIPE, pipefail coi là lỗi.
  while :; do
    line="$(dc logs --no-color --since "$started" oai-nr-ue 2>/dev/null | grep 'Initiating RRC re-establishment' || true)"
    [ -n "$line" ] && break
    ((t += 1)) && ((t <= timeout)) || die "UE chưa bắt đầu re-establishment sau ${timeout}s"
    sleep 1
  done
  sed -E '1!d; s/.*RNTI 0x([0-9a-f]+).*/\1/' <<< "$line"
}

cmd_rlf() {
  need_checkout
  local seconds="${1:-2.0}" dir fade_rc=0 ping_pid trigger_epoch trigger_iso since_iso until_iso du
  shift || true
  [ -n "$(ue_ip)" ] || die "UE chưa có IP, chạy $0 status trước"
  du="$(serving_du)" || die "không xác định được DU đang phục vụ UE"
  dir="$(new_run_dir rlf-split)"
  echo "mode=split scenario=fade seconds=$seconds extra_args=$* serving_du=$du fade_ul=$FADE_UL" > "$dir/params.txt"
  start_ping "$dir"
  sleep 2
  capture_begin "$dir"
  say "fade ${seconds}s (thời gian ảo) kênh từ $du"
  fade_now "$dir/fade.txt" "$du" "$(du_model "$du")" "$seconds" "$@" || fade_rc=$?
  cat "$dir/fade.txt"
  capture_end "$dir"
  return "$fade_rc"
}

# Kịch bản có tên để thử các nhánh của thủ tục (xem tools/reest_oai):
#   reestab   DU "ci force_reestab": reset RLC SRB1/DRB1, UE tự re-establish (không fade)
#   fallback  fade 2 s; khi UE bắt đầu re-establishment, CU-CP gửi NGAP UE Context Release Request
#             ("rrc ctx_rel_req") nên context cũ bị xóa: CU-CP fallback sang RRCSetup
#   du-lost   fade 2 s; khi UE bắt đầu re-establishment, DU "ci force_ue_release" xóa UE cũ chỉ ở DU
#   idle      fade 6 s: T311 (3 s mặc định của SIB1) hết trước khi UE tìm lại cell, UE về IDLE
#   cell-change  UE đi sang vùng phủ của DU kia: kênh từ DU đang phục vụ xuống mức đỗ (65 dB), kênh từ DU kia
#             lên mức bình thường, giữ nguyên. UE mất sóng rồi re-establish ở cell khác cùng gNB (CU-CP:
#             "Re-establishment on different DU", rrc_gNB.c:1679). Chạy lại lần nữa để quay về DU cũ.
#   ul-only   chỉ đường lên của DU đang phục vụ suy hao 2 s (UE vẫn nghe DU, DU không nghe UE)
#   short     fade 0,5 s hai chiều: ngắn hơn T310, có thể không có RLF
#   ramp      yếu dần 0,75 s, giữ 0,5 s, mạnh dần 0,75 s (hai chiều). Ramp 1,5 + giữ 1 s: UE bắt đầu
#             re-establish ngay lúc yếu dần, T311 (3 s) hết, về IDLE (lab 20261204T092434Z)
#   crossfade như cell-change nhưng hai DU đổi vai dần trong 2 s
#   double    fade 2 s; UE re-establish xong (15 s sau khi bắt đầu) thì fade 2 s lần nữa: hai phiên
#   ping-pong cell-change; UE re-establish xong ở DU kia (15 s) thì cell-change về DU cũ: hai phiên
# Mọi fade ở trên là hai chiều khi FADE_UL=1 (mặc định), trừ ul-only. Thời gian tính bằng giây ảo của rfsim.
# Fade 3 s đã đủ làm T311 hết (run 20261202T134603Z): chọn cell sau fade mất thêm vài giây.
cmd_scenario() {
  need_checkout
  local name=${1:-} dir ping_pid rc=0 old_rnti trigger_epoch trigger_iso since_iso until_iso du other model
  [ -n "$(ue_ip)" ] || die "UE chưa có IP, chạy $0 status trước"
  case "$name" in reestab | fallback | du-lost | idle | cell-change | ul-only | short | ramp | crossfade | double | ping-pong) ;;
    *) die "kịch bản: reestab | fallback | du-lost | idle | cell-change | ul-only | short | ramp | crossfade | double | ping-pong" ;;
  esac
  du="$(serving_du)" || die "không xác định được DU đang phục vụ UE"
  model="$(du_model "$du")"
  other=oai-du; [ "$du" = oai-du ] && other=oai-du2
  dir="$(new_run_dir "sc-$name")"
  echo "mode=split scenario=$name serving_du=$du fade_ul=$FADE_UL" > "$dir/params.txt"
  start_ping "$dir"
  sleep 2
  capture_begin "$dir"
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
      dc exec -T "$du" python3 - 2 --model 0 < "$lab_dir/fade.py" > "$dir/fade.txt" 2>&1 || rc=$?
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
      wait_ue_reestab_start "$trigger_iso" 60 > /dev/null
      sleep 15
      du="$(serving_du)" || die "không xác định được DU đang phục vụ UE sau lần fade đầu"
      echo "second_fade_du=$du $(date -u +%FT%T.%NZ)" >> "$dir/params.txt"
      fade_now "$dir/fade2.txt" "$du" "$(du_model "$du")" 2 || rc=$?
      cat "$dir/fade.txt" "$dir/fade2.txt"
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
      wait_ue_reestab_start "$trigger_iso" 60 > /dev/null
      sleep 15
      echo "switch_back $(date -u +%FT%T.%NZ)" >> "$dir/params.txt"
      switch_cov "$dir/fade2.txt" "$other" "$du" || rc=$?
      cat "$dir/fade.txt" "$dir/fade2.txt"
      ;;
    cell-change)
      echo "target_du=$other" >> "$dir/params.txt"
      say "chuyển vùng phủ: $du (model $model) -> $other (model $(du_model "$other"))"
      switch_cov "$dir/fade.txt" "$du" "$other" || rc=$?
      cat "$dir/fade.txt"
      ;;
    fallback | du-lost)
      say "fade 2 s (thời gian ảo) kênh từ $du, chạy nền"
      fade_now "$dir/fade.txt" "$du" "$model" 2 &
      local fade_pid=$!
      old_rnti="$(wait_ue_reestab_start "$trigger_iso" 30)"
      echo "old_rnti=$old_rnti" >> "$dir/params.txt"
      if [ "$name" = fallback ]; then
        say "CU-CP: rrc ctx_rel_req (UE ID duy nhất)"
        telnet_cmd oai-cucp "rrc ctx_rel_req" | tee "$dir/action.txt" || rc=$?
      else
        # Run 20261202T140419Z: DU bỏ UE Context Modification "only one LCID" (mac_rrc_dl_handler.c:894), CU-CP chờ
        # Response mãi, UE kẹt ở CONNECTED chỉ có SRB1. Sau kịch bản này phải "down" + "up" lại lab.
        say "$du: ci force_ue_release $old_rnti"
        telnet_cmd "$du" "ci force_ue_release $old_rnti" | tee "$dir/action.txt" || rc=$?
      fi
      wait "$fade_pid" || rc=$?
      cat "$dir/fade.txt"
      ;;
  esac
  capture_end "$dir"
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
#   e1-pause     docker pause CU-UP, DU "ci force_reestab", 20 s sau unpause: CU-UP không nhận E1 (#45/#46)
# Không gây được bằng cách này: fallback khi CU-CP còn context cũ (#9–#17) cần UE không còn DRB, nhưng OAI release
# kết nối RRC ngay khi DRB cuối bị xóa (rrc_gNB_NGAP.c:1888, lab 20261203T175240Z, "ci pdu_session_release 1" của CU-CP).
# msg4-fb để UE về IDLE: chạy xong phải "down" + "up" lại lab (có lúc phải hai lần mới ping qua).
# Fade "đúng lúc": fade.py --wait chờ tín hiệu qua FIFO; fire_when gửi tín hiệu ngay khi docker logs của container in
# dòng khớp (đo trên lab: tín hiệu đi sau dòng log 5–30 ms, cộng một lệnh telnet tới UE).

fade_armed() { # dir, du, model, giây [trễ]: fade.py chờ tín hiệu trên FIFO (fd 7: UE, fd 8: DU khi FADE_UL=1),
  # chạy nền; đặt fade_pid, fade_ul_pid
  mkfifo "$1/.fire"
  exec 7<> "$1/.fire"
  dc exec -T oai-nr-ue python3 -u -c "$(cat "$lab_dir/fade.py")" "$4" --model "$3" --wait --delay "${5:-0}" \
    < "$1/.fire" > "$1/fade.txt" 2>&1 &
  fade_pid=$!
  fade_ul_pid=""
  if [ "$FADE_UL" = 1 ]; then
    mkfifo "$1/.fire-ul"
    exec 8<> "$1/.fire-ul"
    dc exec -T "$2" python3 -u -c "$(cat "$lab_dir/fade.py")" "$4" --model 0 --wait --delay "${5:-0}" \
      < "$1/.fire-ul" > "$1/fade-ul.txt" 2>&1 &
    fade_ul_pid=$!
  else
    exec 8> /dev/null
  fi
}

fire_when() { # dir, service, regex: dòng log đầu tiên khớp (từ mốc gây sự cố) -> tín hiệu cho fade_armed
  local dir=$1 svc=$2 rx=$3 cid
  cid="$(docker inspect -f '{{.Id}}' "rfsim5g-$svc")"
  # docker logs thẳng vào container (không qua compose logs): trễ cỡ 1 ms
  { timeout "$capture_max" docker logs -f --timestamps --since "$trigger_iso" "$cid" 2>&1 \
      | { grep -m1 -E "$rx" > "$dir/fire.txt" && echo go >&7 && echo go >&8 && date -u +"signal %FT%T.%NZ" >> "$dir/fire.txt"; } \
      || true; } &
  fire_pid=$!
  echo "fire_when: $svc /$rx/" >> "$dir/params.txt"
}

fire_done() { # dir: đóng FIFO, chờ fade.py, ghi dòng log đã kích hoạt
  local rc=0
  kill "$fire_pid" 2> /dev/null || true
  exec 7>&- 8>&-
  wait "$fade_pid" || rc=$?
  if [ -n "${fade_ul_pid:-}" ]; then
    wait "$fade_ul_pid" || rc=$?
    sed "s/^/UL: /" "$1/fade-ul.txt" >> "$1/fade.txt"
    rm -f "$1/fade-ul.txt"
  fi
  rm -f "$1/.fire" "$1/.fire-ul"
  echo "fire: $(cut -c1-200 "$1/fire.txt" 2> /dev/null)" >> "$1/params.txt"
  cat "$1/fade.txt"
  return "$rc"
}

# Dừng giữa chừng (die, Ctrl-C): bỏ tiến trình nền của kịch bản, trả CU-UP về chạy.
fault_cleanup() {
  [ -n "${fire_pid:-}" ] && kill "$fire_pid" 2> /dev/null
  [ -n "${fade_pid:-}" ] && kill "$fade_pid" 2> /dev/null
  [ -n "${fade_ul_pid:-}" ] && kill "$fade_ul_pid" 2> /dev/null
  [ -n "${ping_pid:-}" ] && kill -0 "$ping_pid" 2> /dev/null && stop_ping
  [ "${name:-}" = e1-pause ] && dc unpause oai-cuup > /dev/null 2>&1
  true
}

cmd_fault() {
  need_checkout
  local name=${1:-} dir rc=0 du model other old_rnti fade_pid="" fade_ul_pid="" fire_pid="" ping_pid trigger_epoch trigger_iso \
    since_iso until_iso
  case "$name" in rel-old-du | msg4 | msg4-fb | no-complete | no-reconf | e1-pause) ;;
    *) die "fault: rel-old-du | msg4 | msg4-fb | no-complete | no-reconf | e1-pause" ;; esac
  [ -n "$(ue_ip)" ] || die "UE chưa có IP, chạy $0 status trước"
  du="$(serving_du)" || die "không xác định được DU đang phục vụ UE"
  model="$(du_model "$du")"
  other=oai-du; [ "$du" = oai-du ] && other=oai-du2
  old_rnti="$(telnet_cmd "$du" "ci get_single_rnti" | sed -nE 's/.*single UE RNTI ([0-9a-f]+).*/\1/p')"
  [ -n "$old_rnti" ] || die "không đọc được RNTI của UE ở $du"
  dir="$(new_run_dir "ft-$name")"
  trap fault_cleanup EXIT
  echo "mode=split fault=$name serving_du=$du old_rnti=$old_rnti fade_ul=$FADE_UL" > "$dir/params.txt"
  start_ping "$dir"
  sleep 2
  capture_begin "$dir"
  case "$name" in
    rel-old-du)
      echo "target_du=$other" >> "$dir/params.txt"
      say "chuyển vùng phủ: $du -> $other, rồi $du: ci force_ue_release $old_rnti"
      switch_cov "$dir/fade.txt" "$du" "$other" || rc=$?
      cat "$dir/fade.txt"
      telnet_cmd "$du" "ci force_ue_release $old_rnti" | tee -a "$dir/action.txt" || rc=$?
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
      fire_done "$dir" || rc=$?
      ;;
    msg4-fb)
      fade_armed "$dir" "$du" "$model" 2 "${FAULT_DELAY:-0.01}"
      fire_when "$dir" "$du" 'Generating RA-Msg2 DCI'
      say "fade 2 s kênh từ $du, chạy nền; CU-CP rrc ctx_rel_req khi UE bắt đầu re-establish"
      fade_now "$dir/fade-cause.txt" "$du" "$model" 2 &
      local cause_pid=$!
      wait_ue_reestab_start "$trigger_iso" 30 > /dev/null
      telnet_cmd oai-cucp "rrc ctx_rel_req" | tee -a "$dir/action.txt" || rc=$?
      wait "$cause_pid" || rc=$?
      fire_done "$dir" || rc=$?
      ;;
    e1-pause)
      say "pause oai-cuup, $du: ci force_reestab, unpause sau 20 s"
      dc pause oai-cuup
      telnet_cmd "$du" "ci force_reestab" | tee -a "$dir/action.txt" || rc=$?
      { sleep 20; dc unpause oai-cuup; echo "unpause oai-cuup $(date -u +%FT%T.%NZ)" >> "$dir/params.txt"; } &
      ;;
  esac
  capture_end "$dir"
  return "$rc"
}

cmd_logs() { need_checkout; dc logs -f --tail="${1:-50}" "${ran_services[@]}"; }
cmd_down() { need_checkout; dc down; }
cmd_compose() { need_checkout; dc "$@"; }
cmd_telnet() { need_checkout; telnet_cmd "$@"; }

# Web hiển thị kết quả phân tích (tools/reest_oai/web/server.py). PID và log nằm trong lab/.web/.
# Mặc định nghe 127.0.0.1 và IP Tailscale của máy (nếu có), không nghe IP public.
# Đổi địa chỉ: WEB_HOST="127.0.0.1 10.0.0.5" WEB_PORT=9000 ./lab.sh web start (trang không có đăng nhập).
# Múi giờ hiển thị: REEST_TZ=Asia/Ho_Chi_Minh (tên IANA); không đặt thì theo múi giờ của máy.
web_py="$lab_dir/../tools/reest_oai/web/server.py"
web_state="$lab_dir/.web"
web_pid_file="$web_state/server.pid"
web_log="$web_state/server.log"
web_hosts="${WEB_HOST:-127.0.0.1 $(tailscale ip -4 2>/dev/null | head -1 || true)}"
web_port="${WEB_PORT:-8765}"

web_pid() { # in PID nếu server của lab đang chạy (chỉ nhận đúng tiến trình server.py đã ghi PID)
  local pid cmd
  [ -f "$web_pid_file" ] || return 1
  pid="$(cat "$web_pid_file")"
  [ -r "/proc/$pid/cmdline" ] || return 1
  cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline")"
  [[ $cmd == *reest_oai/web/server.py* ]] || return 1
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
  local pid t=0 h host_args=()
  if pid="$(web_pid)"; then
    echo "web đang chạy: $(web_urls) (PID $pid)"
    return 0
  fi
  for h in $web_hosts; do host_args+=(--host "$h"); done
  [ -f "$web_py" ] || die "không thấy $web_py"
  if ss -ltnH "sport = :$web_port" | grep -q .; then
    die "cổng $web_port đã có tiến trình khác nghe; đặt WEB_PORT=<cổng khác>"
  fi
  mkdir -p "$web_state"
  printf '\n--- %s start %s port %s\n' "$(date -u +%FT%TZ)" "$web_hosts" "$web_port" >> "$web_log"
  nohup python3 "$web_py" --runs "$runs_dir" "${host_args[@]}" --port "$web_port" >> "$web_log" 2>&1 < /dev/null &
  echo $! > "$web_pid_file"
  h="${host_args[1]}"
  [ "$h" = 0.0.0.0 ] && h=127.0.0.1
  until curl -s -o /dev/null "http://$h:$web_port/" 2>/dev/null; do
    web_pid > /dev/null || { tail -5 "$web_log" >&2; rm -f "$web_pid_file"; die "web không khởi động được (log: $web_log)"; }
    ((t += 1)) && ((t <= 20)) || die "web chưa trả lời sau 10s (log: $web_log)"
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

usage() {
  cat <<EOF
Cách dùng: $0 <lệnh> [tham số]
  setup              kiểm tra host, clone OAI $OAI_REF vào lab/upstream/
  pull               tải image (Core, gNB, UE tag $TAG)
  up                 chạy Core -> gNB -> UE theo thứ tự OAI, chờ UE có IP
  status             trạng thái container, IP UE, ping 5 gói tới oai-ext-dn
  baseline           lưu log/ping/phiên bản vào lab/runs/<UTC>-baseline/
  rlf [giây] [...]   một lần fade (hai chiều; FADE_UL=0: chỉ downlink) rồi thu log vào lab/runs/<UTC>-rlf-split/
                     tham số thêm chuyển cho fade.py, ví dụ: rlf 3 --loss 70, rlf 1 --ramp 1.5
  scenario <tên>     kịch bản có tên, thu log vào lab/runs/<UTC>-sc-<tên>/:
                     reestab | fallback | du-lost | idle | cell-change (sang cell của DU kia) |
                     ul-only | short | ramp | crossfade | double | ping-pong (xem chú thích cmd_scenario)
                     rlf và scenario cắt log từ lúc gây sự cố - CAPTURE_PRE (10 s) tới khi mọi
                     phiên có kết luận + CAPTURE_POST (5 s); không có re-establishment sau
                     CAPTURE_IDLE (20 s) hoặc quá CAPTURE_MAX (90 s) thì dừng
  fault <tên>        gây một nhánh lỗi gNB, thu log vào lab/runs/<UTC>-ft-<tên>/ (xem chú thích cmd_fault):
                     rel-old-du | msg4 | msg4-fb | no-complete | no-reconf | e1-pause
  telnet <svc> <lệnh>  gửi lệnh telnet, ví dụ: telnet oai-du "ci get_single_rnti"
  web [start|stop|restart|status|logs]
                     web xem kết quả phân tích các run (mặc định cổng 8765 trên 127.0.0.1
                     và IP Tailscale; đổi bằng WEB_HOST="ip1 ip2", WEB_PORT; múi giờ
                     hiển thị: REEST_TZ, mặc định theo máy)
  logs [n]           theo dõi log gNB và UE
  down               gỡ toàn bộ container và network của lab
  compose ...        chạy docker compose với đúng các file của lab
EOF
}

case "${1:-}" in
  setup | pull | up | status | baseline | rlf | scenario | fault | telnet | web | logs | down | compose)
    c=$1; shift; "cmd_$c" "$@" ;;
  *) usage; exit 1 ;;
esac
