"""Gửi lệnh tới telnet server của một softmodem OAI (CU-CP, DU hoặc UE) và in câu trả lời.

Script chạy bên trong container (lab.sh đẩy nó qua stdin vào python3), nói chuyện với 127.0.0.1:9090.
Sau mỗi lệnh, đọc tới prompt "...> " trước khi gửi lệnh tiếp theo hoặc đóng socket.
Đóng socket quá sớm từng khiến nr-uesoftmodem dừng đột ngột.

Ví dụ: python3 - "rrc ctx_rel_req 1"   (CU-CP)
       python3 - "ci force_reestab"     (DU)
"""

import socket
import sys

TELNET = ("127.0.0.1", 9090)


def read_prompt(conn):
    reply = b""
    while not reply.rstrip(b" ").endswith(b">"):
        chunk = conn.recv(8192)
        if not chunk:
            raise RuntimeError("telnet server đã đóng kết nối")
        reply += chunk
    return reply.decode(errors="replace")


def main():
    commands = sys.argv[1:]
    if not commands:
        raise SystemExit("cần ít nhất một lệnh")
    with socket.create_connection(TELNET, timeout=10) as conn:
        # Server không gửi gì khi kết nối, chỉ gửi prompt sau mỗi lệnh (telnetsrv.c).
        for text in commands:
            conn.sendall((text + "\n").encode())
            out = read_prompt(conn)
            print(f"$ {text}\n{out.strip()}", flush=True)
            if "is not a softmodem command" in out:
                raise SystemExit(f"lệnh lỗi: {text}")


if __name__ == "__main__":
    main()
