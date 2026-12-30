#!/usr/bin/env python3
"""
Web server hiển thị kết quả reest_oai.py cho từng run trong lab/runs.

    python3 tools/reest_oai/web/server.py [--runs lab/runs] [--host 127.0.0.1 [--host <IP>]] [--port 8765]

Chỉ dùng thư viện chuẩn. Mặc định chỉ nghe 127.0.0.1; thêm --host <IP Tailscale> để xem qua tailnet,
hoặc dùng SSH tunnel: ssh -L 8765:127.0.0.1:8765 <máy lab>

API (JSON):
    GET /api/runs                         danh sách run + tóm tắt từng phiên
    GET /api/runs/<run>                   kết quả đầy đủ (phiên, bước, bản tin, bằng chứng, số đo)
    GET /api/runs/<run>/log?file=&line=&end=   đoạn log quanh một bằng chứng
    GET /api/events                       Server-Sent Events: "runs" khi thư mục run thay đổi

Trạng thái phiên dùng chung cho chế độ live sau này: ngoài các Outcome của reest_oai còn có PROCESSING
(phiên đã thấy anchor nhưng chưa có kết luận). Nguồn live chỉ cần sinh cùng dạng JSON và đẩy qua /api/events.
"""

import argparse
import json
import re
import sys
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import reest_oai as ro  # noqa: E402
from run_info import capture_metadata, cpu_set, fade_dir, parse_params, ping_stats, read, run_status  # noqa: E402

STATIC = HERE / "static"
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
RUN_NAME = re.compile(r'^[\w.-]+$')
RUN_STAMP = re.compile(r'^(\d{8}T\d{6}Z)-(.+)$')
EXTRA_FILES = ("params.txt", "versions.txt", "action.txt", "fade.txt", "fade-cause.txt", "fade2.txt")
WEB_INPUTS = set(EXTRA_FILES) | set(ro.LOG_FILES.values()) | {"gnb.log", "ping.txt"}
MAX_EXCERPT = 600
# Loại run cũ đã bỏ khỏi catalog() của lab.sh, vẫn còn thư mục trong lab/runs.
LEGACY_KINDS = {
    "sc-fallback-t311": ("Fallback, fade 3 s", "fade 3 s; khi UE bắt đầu re-establish, CU-CP \"rrc ctx_rel_req\""),
    "ft-no-drb": ("Thử: UE không còn DRB", "CU-CP \"ci pdu_session_release 1\" rồi DU \"ci force_reestab\" (đã bỏ)"),
}
# Log của fade.py trong thư mục run; fade-cause.txt: fade gây sự cố của fault msg4-fb (fade.txt là fade đúng lúc).
FADE_LOGS = ("fade.txt", "fade-cause.txt", "fade2.txt")
LOSS_DB_DEFAULT = 65.0  # thay bằng LOSS_DB đọc từ lab.sh nếu đọc được


def load_kinds(lab_sh: Path) -> dict:
    """Tiêu đề và cách gây của từng loại run (đuôi tên thư mục: sc-<tên>, ft-<tên>), đọc từ catalog() của lab.sh.

    Cũng đọc LOSS_DB của lab.sh (mức fade mặc định). Không đọc được thì báo ra stderr và chỉ còn LEGACY_KINDS."""
    global LOSS_DB_DEFAULT
    kinds = dict(LEGACY_KINDS)
    try:
        text = lab_sh.read_text()
    except OSError as exc:
        sys.stderr.write(f"cảnh báo: không đọc được {lab_sh} ({exc}); tiêu đề run chỉ là tên thư mục\n")
        return kinds
    m = re.search(r"^catalog\(\) \{\n  cat <<'EOF'\n(.*?)\nEOF$", text, re.S | re.M)
    if not m:
        sys.stderr.write(f"cảnh báo: không thấy catalog() trong {lab_sh}; tiêu đề run chỉ là tên thư mục\n")
    for line in m.group(1).splitlines() if m else []:
        f = line.split("|")
        if len(f) == 5:
            kinds[("sc-" if f[0] == "scenario" else "ft-") + f[1]] = (f[2], f[3])
    ml = re.search(r"^LOSS_DB=(\d+(?:\.\d+)?)$", text, re.M)
    if ml:
        LOSS_DB_DEFAULT = float(ml.group(1))
    return kinds


def _num(v):
    """Số thực từ params.txt, None nếu không phải số (run cũ có thể ghi seconds=--ramp, seconds=2s)."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _fmt(v: float) -> str:
    return f"{v:g}".replace(".", ",")  # 2.0 -> "2", 0.5 -> "0,5" như catalog


def run_kind(kinds: dict, label: str, p: dict):
    """(tiêu đề, cách gây) của một run; rlf dựng từ tham số trong params.txt. Giá trị không phải số hiện nguyên văn."""
    if label in ("rlf", "rlf-split"):
        def show(k, d):
            v = p.get(k, d)
            return v if _num(v) is None else _fmt(_num(v))

        how = f"fade {show('seconds', '2.0')} s"
        ramp = p.get("ramp_s", "0")
        if _num(ramp) != 0:
            how += f", yếu dần/mạnh dần {show('ramp_s', '0')} s"
        loss = p.get("loss_db")
        if loss is not None and _num(loss) != LOSS_DB_DEFAULT:
            how += f", {show('loss_db', loss)} dB"
        return "Thử suy hao kênh", how
    return kinds.get(label, (label, ""))


# ==================================================================================================
# Chuyển kết quả reest_oai sang JSON
# ==================================================================================================

def evidence_dict(e: ro.Evidence) -> dict:
    r = e.rec
    return {"role": e.role, "label": e.label, "file": ro.LOG_FILES[r.source], "line": r.line, "line_end": r.line_end,
            "mono": r.mono, "utc": r.utc, "func": r.func, "code_line": r.code_line, "msg": r.msg.strip(),
            "xer": e.xer.label() if e.xer else None}


def message_dict(S: ro.ProcedureSession, res: ro.MessageResult) -> dict:
    md = res.msg_def
    first = res.first
    step = S.get_step_for_msg(md.msg_id)
    return {
        "id": md.msg_id, "name": res.name, "base_name": md.name, "description": res.description, "step": step.step_id if step else None,
        "from": md.from_entity.value, "to": md.to_entity.value, "kind": md.kind, "path": md.path, "iface": md.iface,
        "replies": [{"id": i, "status": st, "text": t} for i, st, t in res.replies],
        "status": res.status.value, "reason": res.reason, "outcome": res.outcome.value if res.outcome else None,
        "branch_ref": res.branch_ref, "t": res.t, "where": f"{ro.LOG_FILES[first.rec.source]}:{first.rec.line}"
        if first else None,
        "warnings": res.warnings, "details": res.details, "src": res.src, "branches": md.branches,
        "missing": [{"role": m[0], "label": m[1], "file": ro.LOG_FILES[m[2]]} for m in res.missing],
        "evidence": [evidence_dict(e) for e in sorted(res.evidence, key=lambda e: (e.rec.mono or 0, e.rec.line))],
    }


def session_dict(S: ro.ProcedureSession) -> dict:
    c = S.ctx
    t_ref = c.t("t_req") or c.t("t_ul_fail")
    t_ref_name = "t_req" if c.t("t_req") else "t_ul_fail" if t_ref else None
    return {
        "id": S.session_id, "outcome": S.outcome.value, "reason": S.outcome_reason,
        "utc": (S.anchor or S.ul_fail).rec.utc, "time": S.timestamp,
        "mode": S.mode, "t_ref": t_ref, "t_ref_name": t_ref_name,
        "ctx": {"old_rnti": ro.hx(c.old_rnti) if c.old_rnti is not None else None,
                "new_rnti": ro.hx(c.new_rnti) if c.new_rnti is not None else None,
                "old_du_ue_id": c.old_du_ue_id, "du_ue_id": c.du_ue_id, "cu_ue_id": c.cu_ue_id,
                "cuup_ue_id": c.cuup_ue_id, "pci": c.pci, "cause": c.cause, "branch": c.branch,
                "fallback_reason": c.fallback_reason, "pci_new": c.pci_new,
                "cell_change": c.cell_change.value if c.cell_change else None,
                "cell_text": ro.cell_change_text(S),
                "du_old": ro.LOG_FILES[S.du_old], "du_new": ro.LOG_FILES[S.du_new]},
        "marks": c.marks,
        "metrics": [{"name": n, "value": v, "unit": u} for n, v, u in ro.session_metrics(S)],
        "context_notes": [{"text": t, "where": h.rec.where, "msg": h.rec.msg.strip()} for t, h in S.context_notes],
        "blocked_at": S.blocked_at.msg_def.msg_id if S.blocked_at else None,
        "case": ro.session_case(S),
        "steps": [{"id": st.step_id, "name": st.name, "desc": st.desc, "status": st.status.value, "case": st.case,
                   "msg_ids": st.msg_ids, "anchor": st.anchor, "failure_reason": st.failure_reason}
                  for st in S.business_steps],
        "messages": [message_dict(S, r) for r in S.results],
    }


def session_summary(s: dict) -> dict:
    m = {x["name"]: x["value"] for x in s["metrics"]}
    return {"id": s["id"], "outcome": s["outcome"], "reason": s["reason"], "utc": s["utc"], "time": s["time"],
            "old_rnti": s["ctx"]["old_rnti"], "new_rnti": s["ctx"]["new_rnti"],
            "cell_change": s["ctx"]["cell_change"],
            "cfg_ms": m.get("cfg_recovery_ms = t_cfg - t_req"), "drb_ms": m.get("drb_recovery_ms = t_drb - t_req")}


# ==================================================================================================
# Kho run (cache theo mtime của các file log)
# ==================================================================================================

class RunStore:
    def __init__(self, root: Path, kinds: dict):
        self.root = root
        self.kinds = kinds
        self._cache = {}
        self._lock = threading.Lock()
        self._run_locks = {}

    def names(self):
        if not self.root.is_dir():
            return []
        return sorted((p.name for p in self.root.iterdir() if p.is_dir() and not p.is_symlink()
                       and not p.name.startswith(".") and RUN_NAME.match(p.name)), reverse=True)

    def preload(self):
        """Phân tích từng thư mục khi khởi động, trước khi nhận yêu cầu HTTP đầu tiên."""
        for name in self.names():
            try:
                self.get(name)
            except (OSError, ValueError, KeyError) as exc:
                sys.stderr.write(f"không nạp được {name}: {exc}\n")

    def path(self, name: str) -> Path:
        if not RUN_NAME.match(name) or name in (".", ".."):
            raise KeyError(name)
        p = self.root / name
        if not p.is_dir() or p.resolve().parent != self.root.resolve():
            raise KeyError(name)
        return p

    def signature(self, d: Path):
        files = []
        for f in sorted(d.iterdir()):
            if f.name in WEB_INPUTS and f.is_file():
                stat = f.stat()
                files.append((f.name, stat.st_mtime_ns, stat.st_size))
        return tuple(files)

    def dir_signature(self):
        if not self.root.is_dir():
            return ()
        return tuple((n, self.signature(self.root / n)) for n in self.names())

    def get(self, name: str) -> dict:
        d = self.path(name)
        with self._lock:
            lock = self._run_locks.setdefault(name, threading.Lock())
        with lock:
            sig = self.signature(d)
            hit = self._cache.get(name)
            if hit and hit[0] == sig:
                return hit[1]
            result = self._analyze(name, d)
            self._cache[name] = (sig, result)
            return result

    def _analyze(self, name: str, d: Path) -> dict:
        m = RUN_STAMP.match(name)
        day = clock = None
        if m:  # tên thư mục run là giờ UTC; đổi sang múi giờ hiển thị
            started = datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            local = started.astimezone(ro.DISPLAY_TZ)
            day, clock = local.strftime("%d/%m/%Y"), local.strftime("%H:%M:%S")
        info = {"name": name, "stamp": m.group(1) if m else None, "day": day, "time": clock,
                "label": m.group(2) if m else name,
                "files": sorted(f.name for f in d.iterdir() if f.name in WEB_INPUTS and f.is_file()),
                "extra": {}, "params": {},
                "error": None, "notes": [], "stats": None, "sessions": [], "analyzed_at": time.time(),
                "capturing": False}
        for f in EXTRA_FILES:
            p = d / f
            if p.is_file():
                raw = p.read_text(errors="replace")[:20000]
                info["extra"][f] = capture_metadata(raw) if f == "params.txt" else raw
        info["params"] = parse_params(info["extra"].get("params.txt", ""))
        info["title"], info["how"] = run_kind(self.kinds, info["label"], info["params"])
        fade_log = "".join(info["extra"].get(f, "") for f in FADE_LOGS)
        info["fade"] = fade_dir(info["label"], info["params"], fade_log)
        p = info["params"]
        info["status"] = run_status(p)
        info["cpuset"], info["cpu_source"] = cpu_set(parse_params(info["extra"].get("versions.txt", "")))
        if info["status"] == "CAPTURING":
            # lab.sh ghi until= khi chép log xong; trước đó thư mục run chỉ có params.txt, ping.txt.
            info["capturing"] = True
            return info
        info["ping"] = ping_stats(read(d / "ping.txt"), p)
        if info["status"] == "PREFLIGHT_FAILED" or (info["status"] == "ABORTED" and "trigger" not in p):
            return info
        args = SimpleNamespace(run_dir=str(d), du=None, du2=None, cucp=None, cuup=None)
        try:
            paths = ro.resolve_paths(args)
        except SystemExit as exc:
            info["error"] = str(exc).replace("[ERROR] ", "")
            return info
        try:
            az = ro.ReestablishmentFlowAnalyzer(paths)
            az.run_analysis()
        except Exception as exc:  # lỗi tool hiển thị nguyên văn, không che
            info["error"] = f"lỗi khi phân tích: {type(exc).__name__}: {exc}"
            return info
        info["notes"] = az.notes
        info["status"] = run_status(p, az)
        if az.self_recoveries:
            info["notes"].append(f"DU ghi nhận {az.self_recoveries} đợt UL failure tự hồi bằng RA C-RNTI.")
        info["stats"] = {ro.LOG_FILES[s]: len(az.records[s]) for s in ro.Source if s in az.records}
        info["sessions"] = [session_dict(s) for s in az.sessions]
        return info

    def summary(self, name: str) -> dict:
        r = self.get(name)
        return {k: r[k] for k in ("name", "stamp", "day", "time", "label", "title", "how", "fade", "params", "error",
                                  "capturing", "status", "cpuset", "cpu_source")} | {
            "sessions": [session_summary(s) for s in r["sessions"]]}

    def excerpt(self, name: str, fname: str, line: int, end: int, before: int = 6, after: int = 30) -> dict:
        if fname not in ro.LOG_FILES.values():
            raise KeyError(fname)
        p = self.path(name) / fname
        if not p.is_file():
            raise KeyError(fname)
        end = max(end, line)
        lo = max(1, line - before)
        hi = min(end + after, lo + MAX_EXCERPT)
        out = []
        with p.open(errors="replace") as fh:
            for i, raw in enumerate(fh, 1):
                if i < lo:
                    continue
                if i > hi:
                    break
                text = raw.rstrip("\n")
                mm = ro.RE_DOCKER.match(text)
                rest = mm.group("rest") if mm else text
                mu = ro.RE_UTC.match(rest)
                out.append({"n": i, "utc": mu.group("utc") if mu else None, "text": mu.group("rest") if mu else rest})
        return {"file": fname, "line": line, "end": end, "lines": out}


# ==================================================================================================
# HTTP
# ==================================================================================================

class Handler(BaseHTTPRequestHandler):
    store: RunStore = None
    server_version = "reest-oai-web/1"

    def log_message(self, fmt, *args):
        if "/api/events" not in (args[0] if args else ""):
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, code, body: bytes, ctype: str, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=HTTPStatus.OK):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json; charset=utf-8")

    def _error(self, code, text):
        self._json({"error": text}, code)

    def do_GET(self):
        url = urlparse(self.path)
        parts = [unquote(p) for p in url.path.strip("/").split("/") if p]
        try:
            if not parts or parts == ["index.html"]:
                return self._static("index.html")
            if parts[0] == "static" and len(parts) == 2:
                return self._static(parts[1])
            if parts[0] != "api":
                return self._error(HTTPStatus.NOT_FOUND, "không có trang này")
            if parts[1:] == ["runs"]:
                return self._json({"root": str(self.store.root), "tz": ro.DISPLAY_TZ_NAME, "tz_abbr": ro.tz_abbr(),
                                   "runs": [self.store.summary(n) for n in self.store.names()]})
            if len(parts) == 3 and parts[1] == "runs":
                return self._json(self.store.get(parts[2]))
            if len(parts) == 4 and parts[1] == "runs" and parts[3] == "log":
                q = parse_qs(url.query)
                line = int(q.get("line", ["1"])[0])
                end = int(q.get("end", [str(line)])[0])
                return self._json(self.store.excerpt(parts[2], q.get("file", [""])[0], line, end))
            if parts[1:] == ["events"]:
                return self._events()
            return self._error(HTTPStatus.NOT_FOUND, "không có API này")
        except KeyError as exc:
            return self._error(HTTPStatus.NOT_FOUND, f"không thấy: {exc.args[0]}")
        except ValueError as exc:
            return self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return None

    def _static(self, name):
        p = (STATIC / name).resolve()
        if p.parent != STATIC.resolve() or not p.is_file() or p.suffix not in STATIC_TYPES:
            return self._error(HTTPStatus.NOT_FOUND, "không có file này")
        self._send(HTTPStatus.OK, p.read_bytes(), STATIC_TYPES[p.suffix])

    def _events(self):
        """SSE: báo khi danh sách run hoặc file trong run thay đổi. Chế độ live sẽ đẩy thêm sự kiện 'session'."""
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        last = self.store.dir_signature()
        idle = 0
        try:
            self.wfile.write(b"retry: 3000\n\n")
            self.wfile.flush()
            while True:
                time.sleep(2)
                sig = self.store.dir_signature()
                if sig != last:
                    last = sig
                    self.wfile.write(b"event: runs\ndata: {}\n\n")
                    self.wfile.flush()
                    idle = 0
                else:
                    idle += 2
                    if idle >= 20:
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                        idle = 0
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


def main(argv=None):
    root_default = HERE.parents[2] / "lab" / "runs"
    ap = argparse.ArgumentParser(description="Web hiển thị kết quả phân tích RRC re-establishment của OAI.")
    ap.add_argument("--runs", default=str(root_default), help=f"thư mục chứa các run (mặc định {root_default})")
    ap.add_argument("--host", action="append", help="địa chỉ nghe, lặp lại được (mặc định 127.0.0.1); "
                    "ví dụ --host 127.0.0.1 --host <IP Tailscale>")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--tz", help="múi giờ hiển thị (IANA, ví dụ Asia/Ho_Chi_Minh, UTC); mặc định REEST_TZ "
                                 "hoặc múi giờ của máy")
    args = ap.parse_args(argv)
    try:
        tz_name = ro.set_display_tz(args.tz)
    except ValueError as exc:
        raise SystemExit(f"lỗi: {exc}")
    # lab.sh tìm theo vị trí của file này (lab/runs có thể là symlink, --runs có thể trỏ chỗ khác); sửa catalog() thì
    # ./lab.sh web restart.
    store = RunStore(Path(args.runs), load_kinds(HERE.parents[2] / "lab" / "lab.sh"))
    Handler.store = store

    store.preload()
    hosts = list(dict.fromkeys(args.host or ["127.0.0.1"]))
    servers = []
    for host in hosts:
        httpd = ThreadingHTTPServer((host, args.port), Handler)
        httpd.daemon_threads = True
        servers.append(httpd)
    print(f"reest_oai tz: {tz_name} ({ro.tz_abbr()})", flush=True)
    for httpd in servers:
        print(f"reest_oai web: http://{httpd.server_address[0]}:{args.port}/  (runs: {store.root})", flush=True)
    threads = [threading.Thread(target=h.serve_forever, daemon=True) for h in servers]
    for t in threads:
        t.start()
    try:
        while all(t.is_alive() for t in threads):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for h in servers:
            h.shutdown()
            h.server_close()


if __name__ == "__main__":
    main()
