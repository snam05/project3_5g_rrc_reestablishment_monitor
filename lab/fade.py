"""Tạo một lần suy hao downlink trong RFsimulator để gây RLF cho NR-UE.

Script chạy bên trong container oai-nr-ue (lab.sh đẩy nó qua stdin vào python3) và nói chuyện
với telnet server của nr-uesoftmodem ở 127.0.0.1:9090. UE là server rfsim: model N (rfsimu_channel_ueN)
là kênh AWGN UE áp lên đường xuống từ DU nối vào thứ N (0 = oai-du, 1 = oai-du2; xem compose.split.yaml).

Ba cách dùng:
  fade.py 2.0 --model 0          suy hao model 0 trong 2 s ảo rồi trả về mức bình thường (RLF, cùng cell)
  fade.py 2.0 --model 0 --wait   như trên, nhưng chờ một dòng trên stdin mới bắt đầu (lab.sh gửi dòng đó khi thấy
                                 một dòng log của gNB, để fade đúng lúc một bản tin; chạy bằng python3 -c vì stdin
                                 dùng để báo). Telnet server của UE chỉ phục vụ một kết nối mỗi lúc nên chỉ nối sau
                                 khi nhận tín hiệu, và đặt suy hao ngay, không kiểm mức trước (mỗi lệnh telnet mất
                                 hàng chục ms, dài hơn khoảng Msg3 -> Msg4)
  fade.py --switch 0 1           model 0 -> mức đỗ, model 1 -> mức bình thường, giữ nguyên (UE sang vùng
                                 phủ của DU kia: re-establishment ở cell khác)

Thời gian giữ suy hao tính theo đồng hồ mẫu của RFsimulator (lệnh "rfsimu vtime"), không theo
đồng hồ máy, vì RFsimulator có thể chạy chậm hoặc nhanh hơn thời gian thực tùy CPU.
"""

import re
import socket
import sys
import time
from argparse import ArgumentParser

TELNET = ("127.0.0.1", 9090)
WALL_TIMEOUT_S = 60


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


def switch(conn, src, dst, loss, nominal):
    """Đổi vai hai model: src (đang phục vụ) -> loss, dst (đang đỗ) -> nominal. Không trả lại."""
    a, b = path_loss(conn, src), path_loss(conn, dst)
    if abs(a - nominal) > 1e-6 or abs(b - loss) > 1e-6:
        raise SystemExit(f"model {src}={a} dB, model {dst}={b} dB; cần {src}={nominal}, {dst}={loss}: dừng")
    set_path_loss(conn, src, loss)
    set_path_loss(conn, dst, nominal)
    ts, rate = virtual_time(conn)
    print(f"switch {src}->{dst} at virtual {ts / rate:.3f}s", flush=True)
    print(f"path loss after: model {src}={path_loss(conn, src):g} model {dst}={path_loss(conn, dst):g}", flush=True)


def main():
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("seconds", nargs="?", type=float, default=2.0, help="thời gian giữ suy hao, tính bằng giây ảo")
    parser.add_argument("--model", type=int, default=0, help="model kênh của DU đang phục vụ (0 = oai-du, 1 = oai-du2)")
    parser.add_argument("--switch", nargs=2, type=int, metavar=("FROM", "TO"),
                        help="chuyển vùng phủ từ model FROM sang model TO, giữ nguyên")
    parser.add_argument("--loss", type=float, default=65.0, help="path loss khi fade và mức đỗ DU không phục vụ (dB)")
    parser.add_argument("--nominal", type=float, default=10.0, help="path loss bình thường (dB), như nrue.uicc.yaml")
    parser.add_argument("--wait", action="store_true", help="chờ một dòng trên stdin rồi mới fade")
    parser.add_argument("--delay", type=float, default=0.0, help="với --wait: chờ thêm (giây, đồng hồ máy) sau tín hiệu")
    args = parser.parse_args()
    if args.switch:
        with socket.create_connection(TELNET, timeout=5) as conn:
            switch(conn, args.switch[0], args.switch[1], args.loss, args.nominal)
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
        try:
            set_path_loss(conn, m, args.loss)
            ts_start, rate = virtual_time(conn)
            ts_target = ts_start + round(args.seconds * rate)
            ts = ts_start
            while ts < ts_target:
                if time.monotonic() - wall_start > WALL_TIMEOUT_S:
                    raise TimeoutError("RFsimulator không chạy tới thời điểm ảo mong muốn")
                time.sleep(0.02)
                ts, _ = virtual_time(conn)
            print(f"fade virtual={(ts - ts_start) / rate:.3f}s wall={time.monotonic() - wall_start:.3f}s", flush=True)
        finally:
            set_path_loss(conn, m, args.nominal)
        after = path_loss(conn, m)
        print(f"path loss after: {after:.6f}", flush=True)
        if abs(after - args.nominal) > 1e-6:
            raise SystemExit("không trả được path loss về mức bình thường")


if __name__ == "__main__":
    main()
