"""Tạo một lần suy hao downlink trong RFsimulator để gây RLF cho NR-UE.

Script chạy bên trong container oai-nr-ue hoặc oai-du/oai-du2 (lab.sh đẩy nó qua stdin vào python3) và nói chuyện
với telnet server của softmodem ở 127.0.0.1:9090. Ở UE (server rfsim), model N (rfsimu_channel_ueN) là kênh AWGN
áp lên đường xuống từ DU nối vào thứ N (0 = oai-du, 1 = oai-du2). Ở DU (client), model 0 (rfsimu_channel_enB0)
là kênh áp lên đường lên từ UE. Xem compose.split.yaml. lab.sh chạy một bản ở UE và một bản ở DU cùng lúc để fade
cả hai chiều.

Ba cách dùng:
  fade.py 2.0 --model 0          suy hao model 0 trong 2 s ảo rồi trả về mức bình thường (RLF, cùng cell)
  fade.py 2.0 --model 0 --wait   như trên, nhưng chờ một dòng trên stdin mới bắt đầu (lab.sh gửi dòng đó khi thấy
                                 một dòng log của gNB, để fade đúng lúc một bản tin; chạy bằng python3 -c vì stdin
                                 dùng để báo). Telnet server của UE chỉ phục vụ một kết nối mỗi lúc nên chỉ nối sau
                                 khi nhận tín hiệu, và đặt suy hao ngay, không kiểm mức trước (mỗi lệnh telnet mất
                                 hàng chục ms, dài hơn khoảng Msg3 -> Msg4)
  fade.py --switch 0 1           model 0 -> mức đỗ, model 1 -> mức bình thường, giữ nguyên (UE sang vùng
                                 phủ của DU kia: re-establishment ở cell khác)
  fade.py --set 65 --model 0     đặt path loss của một model rồi giữ nguyên (đường lên ở DU khi đổi vùng phủ)
  --ramp T                       với ba cách trên (trừ --wait): đổi path loss dần trong T giây ảo thay vì một bước
                                 (fade: yếu dần T, giữ "seconds", mạnh dần T; --switch/--set: chuyển dần trong T)

Thời gian giữ suy hao tính theo đồng hồ mẫu của RFsimulator (lệnh "rfsimu vtime"), không theo
đồng hồ máy, vì RFsimulator có thể chạy chậm hoặc nhanh hơn thời gian thực tùy CPU.
"""

import re
import select
import socket
import sys
import time
from argparse import ArgumentParser

TELNET = ("127.0.0.1", 9090)
WALL_TIMEOUT_S = 60


def wall_limit(virtual_s):
    """Giới hạn đồng hồ máy cho một đoạn virtual_s giây ảo: rfsim chậm hơn thời gian thực (wall/ảo khoảng 4,5, đo với
    fade 2 s hai chiều), nên 60 s cố định có thể cắt mất fade dài hơn khoảng 12 s ảo (ngoại suy; tỉ số với fade dài:
    cần xác minh). Quá giới hạn này mới coi là rfsim đứng."""
    return WALL_TIMEOUT_S + 10 * virtual_s


def model_names(model):
    # rfsimu_channel_enB0: tên cũ khi UE là client (trước khi lab có 2 DU)
    return (f"rfsimu_channel_ue{model}",) + (("rfsimu_channel_enB0",) if model == 0 else ())


def command(conn, text):
    """Gửi một lệnh telnet và đọc đến prompt "softmodem_5Gue> " mà server gửi sau mỗi lệnh.

    Luôn đọc hết tới prompt: đóng socket sớm đã làm nr-uesoftmodem abort (buffer overflow detected).
    """
    conn.sendall((text + "\n").encode())
    reply = b""
    while not reply.endswith(b"> "):
        chunk = conn.recv(8192)
        if not chunk:
            raise RuntimeError("telnet server của UE đã đóng kết nối")
        reply += chunk
    out = reply.decode(errors="replace")
    if "is not a softmodem command" in out:
        raise RuntimeError(f"lệnh không được hỗ trợ: {text}\n{out}")
    return out


def virtual_time(conn):
    """Trả về (số mẫu, tốc độ lấy mẫu) hiện tại của RFsimulator."""
    out = command(conn, "rfsimu vtime")
    m = re.search(r"TS (\d+) sample_rate ([\d.]+)", out)
    if not m:
        raise RuntimeError(f"RFsimulator không trả về thời gian ảo\n{out}")
    return int(m[1]), float(m[2])


def path_loss(conn, model):
    """Đọc path loss hiện tại của một model từ "channelmod show current"."""
    out = command(conn, "channelmod show current")
    blocks = re.split(r"(?=^model \d+ )", out, flags=re.M)
    block = next((b for b in blocks for n in model_names(model) if b.startswith(f"model {model} {n} ")), None)
    if block is None:
        raise RuntimeError(f"không thấy model {model} {'/'.join(model_names(model))}; chanmod đã bật chưa?\n{out}")
    m = re.search(r"path loss: (-?[\d.]+)", block)
    if not m:
        raise RuntimeError(f"không đọc được path loss\n{block}")
    return float(m[1])


def set_path_loss(conn, model, db):
    command(conn, f"channelmod modify {model} ploss {db:g}")
    print(f"model {model} ploss={db:g} dB", flush=True)


def ramp(conn, moves, seconds):
    """Đổi path loss tuyến tính theo thời gian ảo: moves = [(model, từ dB, tới dB)], trong `seconds` giây ảo.

    Bước 0,5 dB, chỉ gửi lệnh khi giá trị đổi; mỗi vòng đọc lại "rfsimu vtime" (cỡ vài ms ảo một lệnh)."""
    if seconds <= 0:
        for m, _, b in moves:
            set_path_loss(conn, m, b)
        return
    ts0, rate = virtual_time(conn)
    wall0 = time.monotonic()
    cur = {m: a for m, a, _ in moves}
    while True:
        ts, _ = virtual_time(conn)
        frac = min(1.0, (ts - ts0) / (seconds * rate))
        for m, a, b in moves:
            v = round((a + (b - a) * frac) * 2) / 2
            if v != cur[m]:
                command(conn, f"channelmod modify {m} ploss {v:g}")
                cur[m] = v
        if frac >= 1.0:
            break
        if time.monotonic() - wall0 > wall_limit(seconds):
            raise TimeoutError("RFsimulator không chạy tới thời điểm ảo mong muốn")
        time.sleep(0.02)
    for m, _, b in moves:
        set_path_loss(conn, m, b)
    print(f"ramp virtual={(ts - ts0) / rate:.3f}s wall={time.monotonic() - wall0:.3f}s", flush=True)


def switch(conn, src, dst, loss, nominal, ramp_s=0.0):
    """Đổi vai hai model: src (đang phục vụ) -> loss, dst (đang đỗ) -> nominal. Không trả lại."""
    a, b = path_loss(conn, src), path_loss(conn, dst)
    if abs(a - nominal) > 1e-6 or abs(b - loss) > 1e-6:
        raise SystemExit(f"model {src}={a} dB, model {dst}={b} dB; cần {src}={nominal}, {dst}={loss}: dừng")
    ramp(conn, [(src, nominal, loss), (dst, loss, nominal)], ramp_s)
    ts, rate = virtual_time(conn)
    print(f"switch {src}->{dst} at virtual {ts / rate:.3f}s", flush=True)
    print(f"path loss after: model {src}={path_loss(conn, src):g} model {dst}={path_loss(conn, dst):g}", flush=True)


def release_current_ue(conn, rnti, deadline):
    """du-lost dùng chính kết nối đang giữ fade. DU chỉ phục vụ một client telnet mỗi lần."""
    if not re.fullmatch(r"[0-9a-fA-F]{1,4}", rnti):
        raise SystemExit("du-lost: thiếu RNTI hợp lệ, bỏ lệnh release")
    current = command(conn, "ci get_single_rnti")
    print(f"$ ci get_single_rnti\n{current.strip()}", flush=True)
    match = re.search(r"\bsingle UE RNTI ([0-9a-fA-F]{1,4})\b", current)
    if not match or int(match[1], 16) != int(rnti, 16) or virtual_time(conn)[0] >= deadline:
        raise SystemExit("du-lost: đã hết fade hoặc DU không còn giữ duy nhất RNTI cũ, bỏ lệnh release")
    text = f"ci force_ue_release {rnti}"
    print(f"$ {text}\n{command(conn, text).strip()}", flush=True)


def main():
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("seconds", nargs="?", type=float, default=2.0, help="thời gian giữ suy hao, tính bằng giây ảo")
    parser.add_argument("--model", type=int, default=0, help="model kênh của DU đang phục vụ (0 = oai-du, 1 = oai-du2)")
    parser.add_argument("--switch", nargs=2, type=int, metavar=("FROM", "TO"),
                        help="chuyển vùng phủ từ model FROM sang model TO, giữ nguyên")
    parser.add_argument("--loss", type=float, default=65.0, help="path loss khi fade và mức đỗ DU không phục vụ (dB)")
    parser.add_argument("--nominal", type=float, default=10.0, help="path loss bình thường (dB), như nrue.uicc.yaml")
    parser.add_argument("--ramp", type=float, default=0.0, help="đổi dần trong số giây ảo này (0 = một bước)")
    parser.add_argument("--set", type=float, metavar="DB", help="đặt path loss của --model thành DB, giữ nguyên")
    parser.add_argument("--wait", action="store_true", help="chờ một dòng trên stdin rồi mới fade")
    parser.add_argument("--du-lost", choices=("0", "1"), help="nhận RNTI qua stdin trong fade, 1 nếu gây fade UL")
    parser.add_argument("--delay", type=float, default=0.0, help="với --wait: chờ thêm (giây, đồng hồ máy) sau tín hiệu")
    args = parser.parse_args()
    if args.du_lost is not None and (args.wait or args.switch or args.set is not None or args.ramp):
        parser.error("--du-lost chỉ dùng với fade cố định")
    if args.switch:
        with socket.create_connection(TELNET, timeout=5) as conn:
            switch(conn, args.switch[0], args.switch[1], args.loss, args.nominal, args.ramp)
        return
    if args.set is not None:
        with socket.create_connection(TELNET, timeout=5) as conn:
            before = path_loss(conn, args.model)
            ramp(conn, [(args.model, before, args.set)], args.ramp)
            ts, rate = virtual_time(conn)
            print(f"model {args.model}: {before:g} -> {path_loss(conn, args.model):g} dB at virtual {ts / rate:.3f}s",
                  flush=True)
        return
    if not 0 < args.seconds < 600:
        parser.error("seconds phải nằm trong (0, 600)")

    if args.wait:
        print("chờ tín hiệu", flush=True)
        if not sys.stdin.readline():
            raise SystemExit("stdin đóng, không fade")
        if args.delay > 0:
            time.sleep(args.delay)
    with socket.create_connection(TELNET, timeout=5) as conn:
        m = args.model
        before = args.nominal if args.wait else path_loss(conn, m)
        if abs(before - args.nominal) > 1e-6:
            raise SystemExit(f"path loss đang là {before} dB, không phải {args.nominal} dB; dừng để không chồng hai lần fade")
        wall_start = time.monotonic()
        change_loss = args.du_lost != "0"
        pending_release = args.du_lost is not None
        try:
            if args.ramp > 0 and not args.wait:
                ramp(conn, [(m, args.nominal, args.loss)], args.ramp)
            elif change_loss:
                set_path_loss(conn, m, args.loss)
            ts_start, rate = virtual_time(conn)
            ts_target = ts_start + round(args.seconds * rate)
            ts = ts_start
            while ts < ts_target:
                if time.monotonic() - wall_start > wall_limit(args.seconds + max(args.ramp, 0)):
                    raise TimeoutError("RFsimulator không chạy tới thời điểm ảo mong muốn")
                time.sleep(0.02)
                ts, _ = virtual_time(conn)
                if pending_release and ts < ts_target and select.select([sys.stdin], [], [], 0)[0]:
                    release_current_ue(conn, sys.stdin.readline().strip(), ts_target)
                    pending_release = False
            if pending_release:
                raise SystemExit("du-lost: hết fade trước khi nhận RNTI, bỏ lệnh release")
            print(f"fade virtual={(ts - ts_start) / rate:.3f}s wall={time.monotonic() - wall_start:.3f}s", flush=True)
            if args.ramp > 0 and not args.wait:
                ramp(conn, [(m, args.loss, args.nominal)], args.ramp)
        finally:
            if change_loss:
                set_path_loss(conn, m, args.nominal)
        after = path_loss(conn, m)
        print(f"path loss after: {after:.6f}", flush=True)
        if abs(after - args.nominal) > 1e-6:
            raise SystemExit("không trả được path loss về mức bình thường")


if __name__ == "__main__":
    main()
