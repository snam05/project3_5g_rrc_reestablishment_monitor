"""Đọc riêng ue.log của lab một UE. Không nhận phiên, mốc thời gian hay nhãn từ gNB."""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


# Timestamp monotonic OAI sau UTC Docker, hoặc đầu dòng nếu đã bỏ tiền tố.
STAMP = re.compile(r"(?:[\w.-]+\s*\|\s*)?(?:\d{4}-\S+Z\s+)?\s*(\d+\.\d+)\s+\[([A-Z0-9_]+)\]\s+[A-Z]\s+")
RNTI = re.compile(r"\bRNTI\s+(?:0x)?([0-9a-fA-F]{1,4})\b")
EVENT = re.compile(
    r"(?P<start>Initiating RRC re-establishment)"
    r"|(?P<sync>Initial sync successful, PCI: \d+)"
    r"|(?P<request>RRCReestablishmentRequest Encoded)"
    r"|(?P<msg3>RA-Msg3 transmitted)"
    r"|(?P<receive>Received RRCReestablishment\b)"
    r"|(?P<complete>Generating RRCReestablishmentComplete\b)"
    r"|(?P<reconfig>RRCReconfiguration includes radio Bearer Configuration)"
    r"|(?P<cfg>Generating RRCReconfigurationComplete\b)"
    r"|(?P<drb>DRB \d+ re-established)"
    r"|(?P<fallback>Received RRCSetup in response to RRCReestablishment request)"
    r"|(?P<setup>Generating RRCSetupComplete\b)"
    r"|(?P<idle>RRC moved into IDLE state\b)"
    r"|(?P<fresh>Generation of RRCSetupRequest|RRCSetupRequest Encoded)"
    r"|(?P<timer>Timer T3(?:01|10|11) expired)"
    r"|(?P<ra>Received NR_RRC_MAC_RA_IND: RA successful)"
    r"|(?P<rar_timeout>Response window timer expired, RAR reception failed)"
    r"|(?P<ra_failed>Received NR_RRC_MAC_RA_IND: RA failed)"
)


@dataclass(frozen=True)
class Event:
    kind: str
    t: float
    line: int
    msg: str
    rnti: Optional[int]
    value: Optional[int] = None

    @property
    def where(self):
        return f"ue.log:{self.line}"


@dataclass
class Attempt:
    start: Event
    events: dict[str, Event] = field(default_factory=dict)
    end: float = float("inf")

    @property
    def response(self):
        return self.events.get("receive") or self.events.get("fallback")

    @property
    def outcome(self):
        e = self.events
        if "T311" in e:
            return "T311_EXPIRED"
        if "T301" in e:
            return "T301_EXPIRED"
        if "fallback" in e:
            return "SETUP_GENERATED" if "setup" in e else "FALLBACK_RECEIVED"
        if "receive" in e:
            if "complete" in e and "cfg" in e:
                return "CFG_GENERATED"
            return "COMPLETE_GENERATED" if "complete" in e else "REEST_RECEIVED"
        if "ra_failed" in e and "msg3" not in e:
            return "RA_FAILED_NO_MSG3"
        return "REQUEST_ENCODED" if "request" in e else "INITIATED"


@dataclass
class Trace:
    attempts: list[Attempt] = field(default_factory=list)
    ra: list[Event] = field(default_factory=list)
    idle: list[Event] = field(default_factory=list)
    fresh: list[Event] = field(default_factory=list)
    last_connected: dict[int, Event] = field(default_factory=dict)
    unpaired: list[Event] = field(default_factory=list)
    first: Optional[float] = None
    last: Optional[float] = None


def read_ue(path: Path) -> Trace:
    """Tách lần thử theo Initiating, kết thúc trước lần thử hoặc thủ tục Setup mới."""
    trace = Trace()
    events = []
    with path.open(errors="replace") as file:
        for line, raw in enumerate(file, 1):
            stamp = STAMP.match(raw)
            if not stamp:
                continue
            t = float(stamp[1])
            trace.first = t if trace.first is None else min(trace.first, t)
            trace.last = t if trace.last is None else max(trace.last, t)
            # Rrc_State_NR_e trong NR_UE/rrc_defs.h của OAI 2026.w47. Chỉ giữ mẫu cuối của
            # mỗi RNTI. CONNECTED không chứng minh PDCP đã giao dữ liệu.
            if stamp[2] == "NR_RRC" and raw.rstrip().endswith("RRC Status 2"):
                match = RNTI.search(raw, stamp.end())
                if match:
                    rnti = int(match[1], 16)
                    prev = trace.last_connected.get(rnti)
                    if not prev or prev.t < t:
                        trace.last_connected[rnti] = Event("connected", t, line, raw[stamp.end():].strip(), rnti)
                continue
            # Các dòng debug RRC lặp mỗi frame chiếm hầu hết dung lượng ue.log.
            if stamp[2] == "NR_RRC" and not ("RRCRe" in raw or "RRCSetup" in raw or "RRC re-" in raw
                                             or "Timer T3" in raw or "Received NR_RRC_MAC_RA_IND" in raw
                                             or "RRC moved into IDLE" in raw):
                continue
            if stamp[2] == "MAC" and "RAR reception failed" not in raw:
                continue
            if stamp[2] == "NR_MAC" and "RA-Msg3" not in raw:
                continue
            if stamp[2] == "PDCP" and "re-established" not in raw:
                continue
            if stamp[2] == "PHY" and "Initial sync" not in raw:
                continue
            if stamp[2] not in ("NR_RRC", "NR_MAC", "PDCP", "PHY", "MAC"):
                continue
            m = EVENT.search(raw, stamp.end())
            if not m:
                continue
            kind = m.lastgroup
            if kind == "timer":
                kind = m[0].split()[1]
            value = int(re.search(r"\d+", m[0])[0]) if kind in ("sync", "drb") else None
            rnti = RNTI.search(raw, stamp.end())
            events.append(Event(kind, t, line, raw[stamp.end():].strip(),
                                int(rnti[1], 16) if rnti else None, value))

    current = t310 = None
    for ev in sorted(events, key=lambda x: (x.t, x.line)):
        k = ev.kind
        if k == "ra":
            trace.ra.append(ev)
            continue
        if k == "idle":
            trace.idle.append(ev)
            if current:
                current.end = ev.t
            current = t310 = None
            continue
        if k == "T310":
            t310 = ev
            continue
        if k in ("start", "fresh"):
            if current:
                current.end = ev.t
            current = None
            if k == "start":
                current = Attempt(ev)
                trace.attempts.append(current)
                if t310 and t310.rnti == ev.rnti:
                    current.events["T310"] = t310
            else:
                trace.fresh.append(ev)
            t310 = None
            continue
        if not current:
            # UE cũng có thể nhận cấu hình mới hoặc Setup bình thường khi chưa xảy ra RLF.
            if k in ("request", "receive", "fallback", "complete", "T301", "T311"):
                trace.unpaired.append(ev)
            continue
        e = current.events
        if "T301" in e or "T311" in e:
            continue
        if k == "sync" and "request" not in e:
            e[k] = ev  # lần đồng bộ cuối trước Request
        elif k in ("rar_timeout", "ra_failed"):
            # Mất một RAR vẫn có thể thử preamble lại. Chỉ kết luận khi RRC nhận RA failed
            # cho đúng C-RNTI sau khi tạo Request và chưa có Msg3 hay phản hồi.
            if "request" not in e or "msg3" in e or current.response:
                continue
            if k == "rar_timeout":
                e[k] = ev
            elif "rar_timeout" in e and ev.rnti is not None and ev.rnti == current.start.rnti:
                e[k] = ev
        elif k == "msg3" and ("request" not in e or current.response):
            continue  # một RA C-RNTI sau Msg4 cũng có Msg3
        elif k == "sync":
            continue
        elif k == "setup" and "fallback" not in e:
            continue
        elif k in ("reconfig", "drb", "cfg") and ("receive" not in e or "cfg" in e):
            continue
        elif k == "complete" and "receive" not in e:
            continue
        else:
            e.setdefault(k, ev)
    return trace
