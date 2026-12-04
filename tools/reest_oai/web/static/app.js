"use strict";

// ---------------------------------------------------------------- bảng tra
const OUTCOME = {
  SUCCESS: ["Thành công", "ok"],
  FALLBACK_RRCSETUP: ["Fallback RRCSetup", "fb"],
  NO_REESTABLISHMENT: ["UE không re-establish", "fail"],
  DROPPED: ["CU-CP bỏ yêu cầu", "fail"],
  FAILED: ["Thất bại", "fail"],
  INCOMPLETE: ["Chưa đủ log", "inc"],
  PROCESSING: ["Đang xử lý", "proc"],
};
const MSG = {
  SUCCESS: ["đủ bằng chứng", "ok"], WARN: ["cảnh báo", "warn"], BLOCKED: ["chặn", "fail"],
  FALLBACK: ["fallback", "fb"], SKIPPED: ["bỏ qua", "skip"], NOT_ANALYZED: ["chưa xét", "na"],
  INCOMPLETE: ["log hết", "inc"], PROCESSING: ["đang xử lý", "proc"],
};
const STEP = {
  PASS: ["đạt", "ok"], WARN: ["cảnh báo", "warn"], FALLBACK: ["fallback", "fb"], FAIL: ["thất bại", "fail"],
  SKIPPED: ["bỏ qua", "skip"], INCOMPLETE: ["chưa xét", "inc"], PROCESSING: ["đang xử lý", "proc"],
};
const HEX = { ok: "#1d7f62", warn: "#b26f12", fail: "#c2352a", fb: "#6a4cb8", skip: "#a3adb5", na: "#a3adb5",
  inc: "#a3adb5", proc: "#2b67c9" };
// Mỗi loại lượt chạy (đuôi tên thư mục run): [tiêu đề, cách gây, có fade không]. Theo chú thích trong lab/lab.sh.
const KINDS = {
  "rlf-split": ["RLF do fade", "Suy hao kênh {seconds} s rồi trả lại", true],
  rlf: ["RLF do fade", "Suy hao kênh {seconds} s rồi trả lại", true],
  "sc-reestab": ["Ép re-establish từ DU", "DU reset RLC của UE (ci force_reestab), không fade", false],
  "sc-fallback": ["Fallback: CU-CP xóa context giữa chừng", "Fade 2 s; khi UE bắt đầu re-establish, CU-CP xin AMF release UE", true],
  "sc-fallback-t311": ["Fallback, fade 3 s", "Fade 3 s; khi UE bắt đầu re-establish, CU-CP xin AMF release UE", true],
  "sc-du-lost": ["DU xóa UE cũ giữa chừng", "Fade 2 s; khi UE bắt đầu re-establish, DU tự xóa UE cũ", true],
  "sc-idle": ["Fade dài: T311 hết, UE về IDLE", "Fade 6 s", true],
  "sc-cell-change": ["Chuyển sang cell của DU kia", "Kênh của DU đang phục vụ xuống 65 dB, kênh DU kia lên 10 dB, giữ nguyên", true],
  "sc-ul-only": ["Chỉ mất đường lên", "Suy hao đường lên 2 s, đường xuống giữ nguyên", true],
  "sc-short": ["Mất sóng ngắn", "Fade 0,5 s", true],
  "sc-ramp": ["Sóng yếu dần rồi mạnh lại", "Yếu dần 0,75 s, giữ 0,5 s, mạnh dần 0,75 s", true],
  "sc-crossfade": ["Chuyển cell dần", "Hai DU đổi vai dần trong 2 s", true],
  "sc-double": ["Hai lần RLF liên tiếp", "Fade 2 s; phục hồi xong thì fade 2 s lần nữa", true],
  "sc-ping-pong": ["Qua lại giữa hai cell", "Sang DU kia; phục hồi xong thì quay về DU cũ", true],
  "ft-rel-old-du": ["Gây lỗi: DU cũ đã tự xóa UE", "Chuyển cell, rồi DU cũ tự xóa UE mà không báo CU-CP", true],
  "ft-msg4": ["Gây lỗi: Msg4 không tới UE", "Ép re-establish; fade 2 s ngay khi DU nhận Msg3", true],
  "ft-msg4-fb": ["Gây lỗi: Msg4 RRCSetup hỏng", "Như fallback; fade thêm 2 s ngay khi DU gửi Msg2", true],
  "ft-no-complete": ["Gây lỗi: thiếu RRCReestablishment\u00adComplete", "Ép re-establish; fade 2 s ngay khi DU nhận ACK Msg4", true],
  "ft-no-reconf": ["Gây lỗi: thiếu RRCReconfiguration\u00adComplete", "Ép re-establish; fade 2 s ngay khi CU-CP sinh RRCReconfiguration", true],
  "ft-e1-pause": ["Gây lỗi: CU-UP không trả lời E1", "Tạm dừng CU-UP 20 s, ép re-establish", false],
  "ft-no-drb": ["Thử: UE không còn DRB", "CU-CP release PDU session rồi ép re-establish (kịch bản đã bỏ)", false],
};
// Tên 21 bước bằng tiếng Việt; tên bản tin giữ như tool và tài liệu PDF.
const STEP_VI = {
  1: "DU mất UE cũ (UL failure)", 2: "Truy nhập ngẫu nhiên: Msg1, Msg2", 3: "Msg3: RRCReestablishmentRequest",
  4: "F1: chuyển bản tin RRC đầu tiên lên CU-CP", 5: "CU-CP kiểm tra yêu cầu", 6: "Fallback: AMF giải phóng UE cũ",
  7: "Fallback: RRCSetup và RRCSetupComplete", 8: "Khác cell: giải phóng UE ở DU cũ", 9: "Sinh RRCReestablishment, PDCP SRB1",
  10: "F1: gửi RRCReestablishment xuống DU", 11: "Cùng cell: DU tiếp quản UE cũ", 12: "Khác cell: DU mới không có UE cũ",
  13: "Msg4: RRCReestablishment tới UE", 14: "RRCReestablishmentComplete", 15: "Cùng cell: F1 UE Context Modification",
  16: "Khác cell: F1 UE Context Setup và E1 lần 1", 17: "PDCP SRB2, E1 khôi phục DRB", 18: "RRCReconfiguration",
  19: "RRCReconfigurationComplete", 20: "F1: báo DU cấu hình đã xong", 21: "User plane chạy lại",
};
const stepName = (st) => STEP_VI[st.id] || st.name;
const CASE = { fallback: "Fallback RRCSetup", same: "Cùng cell", other: "Khác cell" };
const CELL = { same_cell: "cùng cell", other_du: "khác cell, khác DU", other_cell_same_du: "khác cell, cùng DU",
  rollback: "quay về cell nguồn" };
const ROLE = { SEND: "Gửi", RECV: "Nhận", PROC: "Xử lý" };
const KIND = {
  inter: "Giữa hai node gNB: cần log ở cả phía gửi và phía nhận.",
  uu_ul: "Uu, UE gửi lên: UE không có log, chỉ cần DU nhận.",
  uu_dl: "Uu, DU gửi xuống: UE không có log, cần DU gửi và bản tin UE trả về ở sau.",
  ngap_out: "NGAP, CU-CP gửi AMF: chỉ cần phía CU-CP.",
  ngap_in: "NGAP, AMF gửi CU-CP: chỉ cần CU-CP nhận.",
  intra: "Giữa hai khối trong cùng một node.",
  self: "Xử lý bên trong một khối.",
};
const ENT = {
  UE: ["UE", "UE"], MAC: ["MAC", "DU"], RLC: ["RLC", "DU"], F1_DU: ["F1AP, GTP-U", "DU"],
  F1_CU: ["F1AP", "CU-CP"], RRC: ["RRC", "CU-CP"], PDCP_C: ["PDCP-C", "CU-CP"], NGAP: ["NGAP", "CU-CP"],
  E1_UP: ["E1AP", "CU-UP"], PDCP_U: ["PDCP-U", "CU-UP"],
};

// Sơ đồ tuyến: cột và làn của từng bước. Làn: 0 fallback, 1 cùng cell, 2 chung, 3 khác cell.
const STATION = {
  1: [1, 2, "UL|failure"], 2: [2, 2, "Msg1|Msg2"], 3: [3, 2, "Msg3"], 4: [4, 2, "F1 Initial|UL"],
  5: [5, 2, "Kiểm|request"], 6: [6, 0, "AMF release|UE cũ"], 7: [7, 0, "RRCSetup"],
  8: [6, 3, "Release|DU cũ"], 9: [7, 2, "RRC|Reest."], 10: [8, 2, "F1 DL|RRC"], 11: [9, 1, "DU gộp|UE cũ"],
  12: [9, 3, "DU mới"], 13: [10, 2, "Msg4"], 14: [11, 2, "Reest|Complete"], 15: [12, 1, "F1 UE Ctx|Mod"],
  16: [12, 3, "F1 Setup|+ E1"], 17: [13, 2, "SRB2|+ E1"], 18: [14, 2, "Reconfig"], 19: [15, 2, "Reconfig|Complete"],
  20: [16, 2, "Complete|indicator"], 21: [17, 2, "User|plane"],
};
const LANES = [["Fallback", 46], ["Cùng cell", 104], ["Chung", 162], ["Khác cell", 220]];
const ROUTES = {
  common: [1, 2, 3, 4, 5],
  fallback: [1, 2, 3, 4, 5, 6, 7],
  same: [1, 2, 3, 4, 5, 9, 10, 11, 13, 14, 15, 17, 18, 19, 20, 21],
  other: [1, 2, 3, 4, 5, 8, 9, 10, 12, 13, 14, 16, 17, 18, 19, 20, 21],
};
const COLW = 62, COL0 = 118 - COLW;

// ---------------------------------------------------------------- tiện ích
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const chip = (text, cls) => `<span class="chip s-${cls}">${esc(text)}</span>`;
const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
function fmtMs(ms) {
  if (ms == null) return "";
  const a = Math.abs(ms), s = ms < 0 ? "−" : "+";
  return a >= 1000 ? `${s}${(a / 1000).toFixed(2)} s` : `${s}${a.toFixed(0)} ms`;
}
function dur(ms) {
  if (ms == null) return null;
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${ms.toFixed(0)} ms`;
}
const STOP = {
  final: (p) => `thu tới khi có kết luận + ${esc(p.capture_post)} s`,
  no_reestab: (p) => `dừng thu: không có re-establishment sau ${esc(p.capture_idle)} s`,
  max: (p) => `dừng thu: quá ${esc(p.capture_max)} s`,
};
function localClock(iso) {
  const d = iso ? new Date(iso.replace(/(\.\d{3})\d*Z$/, "$1Z")) : null;
  return d && !isNaN(d) ? d.toLocaleTimeString("vi-VN", { timeZone: state.tz || undefined, hour12: false }) : "?";
}
const kindOf = (r) => KINDS[r.label];
const runTitle = (r) => kindOf(r)?.[0] || r.label;
function runHow(r) {
  const k = kindOf(r), p = r.params || {};
  return k ? k[1].replace("{seconds}", String(p.seconds || "2.0").replace(".", ",")) : "";
}
// Điều kiện chạy: chiều fade (lượt trước 4/12 chưa có fade_ul: chỉ downlink), DU phục vụ, DU đích
function runConds(r) {
  const k = kindOf(r), p = r.params || {}, out = [];
  if (r.label === "sc-ul-only") out.push("Fade chỉ uplink");
  else if (k?.[2]) out.push(p.fade_ul === "1" ? "Fade hai chiều" : "Fade chỉ downlink");
  if (p.serving_du) out.push(`Bắt đầu ở ${p.serving_du}`);
  if (p.target_du) out.push(`Sang ${p.target_du}`);
  return out;
}
async function getJSON(url) {
  const res = await fetch(url, { cache: "no-store" });
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || res.statusText);
  return body;
}

// ---------------------------------------------------------------- trạng thái
const state = { runs: [], run: null, runName: null, sid: null, step: null, sel: null, view: "step", tz: "", tzAbbr: "" };
const session = () => state.run?.sessions.find((s) => s.id === state.sid);
const msgOf = (S, id) => S.messages.find((m) => m.id === id);
const stepOf = (S, id) => S.steps.find((s) => s.id === id);

function readHash() {
  const p = new URLSearchParams(location.hash.slice(1));
  const n = (k) => (p.get(k) ? +p.get(k) : null);
  return { run: p.get("run"), s: n("s"), st: n("st"), m: n("m"), v: p.get("v") };
}
function writeHash() {
  const p = new URLSearchParams();
  if (state.runName) p.set("run", state.runName);
  if (state.sid) p.set("s", state.sid);
  if (state.step) p.set("st", state.step);
  if (state.sel) p.set("m", state.sel);
  if (state.view !== "step") p.set("v", state.view);
  history.replaceState(null, "", "#" + p.toString());
}

// ---------------------------------------------------------------- danh sách run
async function loadRuns() {
  try {
    const data = await getJSON("/api/runs");
    state.runs = data.runs;
    state.tz = data.tz;
    state.tzAbbr = data.tz_abbr;
    $("tz").textContent = `Giờ theo ${data.tz} (${data.tz_abbr}).`;
    renderRunList();
  } catch (e) {
    $("run-list").innerHTML = `<p class="notice error">Không đọc được danh sách run: ${esc(e.message)}</p>`;
  }
}

function runOutcome(r) {
  if (r.capturing) return ["Đang thu log", "proc"];
  if (r.error) return ["Không phân tích được", "skip"];
  if (!r.sessions.length) return ["Không có re-establishment", "skip"];
  const order = ["PROCESSING", "FAILED", "DROPPED", "NO_REESTABLISHMENT", "INCOMPLETE", "FALLBACK_RRCSETUP", "SUCCESS"];
  const worst = order.find((o) => r.sessions.some((s) => s.outcome === o)) || r.sessions[0].outcome;
  return OUTCOME[worst] || [worst, "skip"];
}

function renderRunList() {
  const q = $("filter").value.trim().toLowerCase();
  const list = $("run-list");
  if (!state.runs.length) {
    list.innerHTML = `<p class="run-day">Chưa có lượt chạy nào. Chạy <code>./lab.sh rlf 2.0</code> để tạo lượt đầu tiên.</p>`;
    return;
  }
  let html = "", lastDay = null, shown = 0;
  for (const r of state.runs) {
    const [olabel, ocls] = runOutcome(r);
    const title = runTitle(r);
    const cells = [...new Set(r.sessions.map((s) => CELL[s.cell_change]).filter(Boolean))];
    if (q && !`${r.name} ${title} ${runHow(r)} ${olabel} ${cells.join(" ")}`.toLowerCase().includes(q)) continue;
    shown++;
    const day = r.day || "Không rõ ngày";
    if (day !== lastDay) { html += `<p class="run-day">${esc(day)}</p>`; lastDay = day; }
    const extra = [cells.join(", "), r.sessions.length > 1 ? `${r.sessions.length} phiên` : ""].filter(Boolean).join(", ");
    html += `<button class="run-item s-${ocls}" data-run="${esc(r.name)}" aria-current="${r.name === state.runName}">
      <span class="name">${esc(title)}</span><span class="time">${esc(r.time || "")}</span>
      <span class="res"><b>${esc(olabel)}</b>${extra ? ` ${esc(extra)}` : ""}</span></button>`;
  }
  list.innerHTML = shown ? html : `<p class="run-day">Không có lượt chạy nào khớp “${esc(q)}”.</p>`;
}
$("run-list").addEventListener("click", (ev) => {
  const b = ev.target.closest(".run-item");
  if (b) openRun(b.dataset.run);
});
$("filter").addEventListener("input", renderRunList);

// ---------------------------------------------------------------- mở một run
async function openRun(name, sid = null, step = null, msg = null, keepScroll = false) {
  state.runName = name;
  renderRunList();
  let run;
  try {
    run = await getJSON(`/api/runs/${encodeURIComponent(name)}`);
  } catch (e) {
    $("empty").hidden = false;
    $("run-view").hidden = true;
    $("empty").innerHTML = `<h2>Không mở được lượt chạy này</h2><p>${esc(e.message)}</p>`;
    return;
  }
  state.run = run;
  const ids = run.sessions.map((s) => s.id);
  state.sid = ids.includes(sid) ? sid : ids[0] ?? null;
  state.step = step;
  state.sel = msg;
  $("empty").hidden = true;
  $("run-view").hidden = false;
  renderRun(keepScroll);
}

function defaultStep(S) {
  if (S.blocked_at) return msgOf(S, S.blocked_at).step;
  const warn = S.steps.find((s) => s.status === "WARN" || s.status === "FAIL");
  return warn ? warn.id : 1;
}
function defaultMsg(S, st) {
  const ids = st.msg_ids;
  return (S.blocked_at && ids.includes(S.blocked_at) && S.blocked_at)
    || ids.find((id) => ["WARN", "BLOCKED"].includes(msgOf(S, id).status))
    || ids.find((id) => msgOf(S, id).status !== "SKIPPED") || ids[0];
}

function renderRun(keepScroll) {
  const r = state.run, p = r.params || {};
  $("run-label").textContent = runTitle(r);
  const how = runHow(r);
  const bits = [`${esc(r.day || "")} ${esc(r.time || "")} (${esc(state.tzAbbr)})`];
  if (STOP[p.stop]) bits.push(STOP[p.stop](p));
  bits.push(`<code>${esc(r.name)}</code>`);
  $("run-meta").innerHTML = (how ? `<span class="how">${esc(how)}</span>` : "")
    + `<span class="conds">${runConds(r).map((c) => `<span class="cond">${esc(c)}</span>`).join("")}</span>`
    + `<span class="when">${bits.join(" · ")}</span>`;
  $("session-tabs").innerHTML = r.sessions.length > 1
    ? r.sessions.map((s) => `<button role="tab" data-sid="${s.id}" aria-selected="${s.id === state.sid}">Phiên ${s.id}, ${esc(s.time.slice(0, 8))}</button>`).join("")
    : "";

  let notes = "";
  if (r.capturing) notes += `<p>lab.sh đang thu log cho lượt chạy này (từ ${esc(localClock(p.since))}). Kết quả hiện khi thu xong.</p>`;
  if (p.stop === "max") notes += `<p>Lượt thu dừng vì quá ${esc(p.capture_max)} s. Phiên chưa có kết luận lúc đó được ghi là chưa đủ log.</p>`;
  if (r.notes?.length) notes += r.notes.map((n) => `<p>${esc(n)}</p>`).join("");
  if (!r.error && !r.capturing && !r.sessions.length) notes += `<p>Không thấy CU-CP nhận RRCReestablishmentRequest, cũng không có đợt UL failure ở DU mà UE không tự hồi.</p>`;
  $("run-notes").innerHTML = (r.error ? `<div class="notice error"><p>${esc(r.error)}</p></div>` : "")
    + (notes ? `<div class="notice">${notes}</div>` : "");

  $("run-files").innerHTML = Object.entries(r.extra || {})
    .map(([f, t]) => `<h5>${esc(f)}</h5><pre>${esc(t.trim())}</pre>`).join("") +
    (r.stats ? `<h5>Số dòng log đã đọc</h5><pre>${esc(Object.entries(r.stats).map(([k, v]) => `${k}: ${v}`).join("\n"))}</pre>` : "");

  const S = session();
  $("session-view").hidden = !S;
  if (!S) return writeHash();
  if (!stepOf(S, state.step)) state.step = state.sel && msgOf(S, state.sel) ? msgOf(S, state.sel).step : defaultStep(S);
  const st = stepOf(S, state.step);
  if (!st.msg_ids.includes(state.sel) && !(state.view === "all" && msgOf(S, state.sel))) state.sel = defaultMsg(S, st);
  renderVerdict(S);
  renderRoute(S);
  renderDetail(S);
  writeHash();
  if (!keepScroll) window.scrollTo({ top: 0 });
}
$("session-tabs").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-sid]");
  if (!b) return;
  state.sid = +b.dataset.sid;
  state.step = state.sel = null;
  renderRun();
});

// ---------------------------------------------------------------- kết luận
const ROLE_VERB = { SEND: "phía gửi", RECV: "phía nhận", PROC: "xử lý" };
// Câu "vì sao" dựng từ dữ liệu có cấu trúc (bản tin dừng, thứ thiếu trong log), không dùng chuỗi kết luận nội bộ.
function why(S) {
  const b = S.blocked_at != null ? msgOf(S, S.blocked_at) : null;
  if (b) {
    const st = stepOf(S, b.step);
    const what = b.missing.length
      ? `không thấy trong log ${b.missing.map((x) => `${ROLE_VERB[x.role] || x.role} (${x.file}): ${x.label}`).join("; ")}`
      : (b.reason || "").replace(/^gNB: /, "log gNB: ");
    return { head: `Dừng ở bước ${b.step}: ${st ? stepName(st) : ""}`, msgs: [b], text: what };
  }
  const warns = S.messages.filter((m) => m.status === "WARN");
  if (S.outcome === "FALLBACK_RRCSETUP") return { head: "CU-CP chuyển sang RRCSetup", msgs: S.messages.filter((m) => m.status === "FALLBACK"), text: S.reason };
  if (S.outcome === "SUCCESS") return warns.length
    ? { head: `Đủ bằng chứng, ${warns.length} cảnh báo`, msgs: warns, text: "" }
    : { head: "Đủ bằng chứng cho mọi bản tin", msgs: [], text: "" };
  return { head: "", msgs: [], text: S.reason };
}

function renderVerdict(S) {
  const [olabel, ocls] = OUTCOME[S.outcome] || [S.outcome, "skip"];
  const c = S.ctx, mk = S.marks || {};
  const since = (k) => (mk[k] != null && mk.t_req != null ? (mk[k] - mk.t_req) * 1000 : null);
  const where = S.case === "fallback" ? "" : CASE[S.case] || "";
  const figs = [
    ["Hoàn tất re-establishment", "t_rrc − t_req", since("t_rrc")],
    ["Khôi phục cấu hình", "cfg_recovery_ms", since("t_cfg")],
    ["DRB thông lại", "drb_recovery_ms", since("t_drb")],
  ];
  const facts = [];
  if (c.old_rnti || c.new_rnti) facts.push(["C-RNTI", `${c.old_rnti ?? "?"} → ${c.new_rnti ?? "?"}`]);
  if (c.cell_text) facts.push(["Cell", c.cell_text]);
  else if (c.pci != null) facts.push(["Cell", `PCI ${c.pci}`]);
  if (c.cause) facts.push(["Nguyên nhân UE báo", c.cause]);
  if (mk.t_ul_fail != null && mk.t_req != null) facts.push(["DU mất UE trước yêu cầu", dur((mk.t_req - mk.t_ul_fail) * 1000)]);
  if (c.cu_ue_id != null) facts.push(["UE ID ở CU-CP", c.cu_ue_id]);
  const w = why(S);
  const jumps = w.msgs.map((m) => {
    const [, mc] = MSG[m.status] || [m.status, "skip"];
    return `<button type="button" class="jump s-${mc}" data-id="${m.id}">#${m.id}</button> ${esc(m.name)}`;
  });
  const notes = (S.context_notes || []).map((n) => `<li>${esc(n.text)} <span class="soft">(${esc(n.where)})</span></li>`).join("");
  const v = $("verdict");
  v.className = `verdict s-${ocls}`;
  v.innerHTML = `<div class="v-main">
      <p class="outcome">${esc(olabel)}${where ? ` <span class="where">${esc(where)}</span>` : ""}</p>
      ${w.head ? `<p class="why-head">${esc(w.head)}</p>` : ""}
      ${jumps.length ? `<ul class="why-msgs">${jumps.map((j) => `<li>${j}</li>`).join("")}</ul>` : ""}
      ${w.text ? `<p class="why-text">${esc(w.text)}</p>` : ""}
      <dl class="facts">${facts.map(([k, x]) => `<div><dt>${esc(k)}</dt><dd>${esc(x)}</dd></div>`).join("")}</dl>
      ${notes ? `<div class="ctx-notes"><p>Ghi chú thêm (không phải bằng chứng):</p><ul>${notes}</ul></div>` : ""}
    </div>
    ${mk.t_req != null && figs.every((f) => f[2] == null) ? `<p class="figs-none">Không có số đo: phiên dừng trước RRCReestablishmentComplete.</p>` : ""}
    ${mk.t_req != null && figs.some((f) => f[2] != null) ? `<div class="v-figs"><p class="figs-cap">Tính từ lúc CU-CP nhận yêu cầu (t_req), đồng hồ máy lab</p>
      <dl class="figs">${figs.map(([lab, key, ms]) =>
      `<div${ms == null ? ' class="none"' : ""}><dt>${esc(lab)} <i>${esc(key)}</i></dt><dd>${ms == null ? "không có" : esc(dur(ms))}</dd></div>`).join("")}</dl></div>` : ""}`;
}
$("verdict").addEventListener("click", (ev) => {
  const j = ev.target.closest(".jump");
  if (j) {
    select(+j.dataset.id);
    document.querySelector(".detail").scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "start" });
  }
});

// ---------------------------------------------------------------- sơ đồ tuyến
const sx = (id) => COL0 + STATION[id][0] * COLW;
const sy = (id) => LANES[STATION[id][1]][1];
function routePath(ids) {
  let d = `M${sx(ids[0])},${sy(ids[0])}`;
  for (let i = 1; i < ids.length; i++) {
    const [x0, y0, x1, y1] = [sx(ids[i - 1]), sy(ids[i - 1]), sx(ids[i]), sy(ids[i])];
    if (y0 === y1) { d += ` L${x1},${y1}`; continue; }
    const k = 34, mid = (x0 + x1) / 2;   // đoạn chéo ngắn giữa hai cột, kiểu sơ đồ tuyến
    d += ` L${mid - k / 2},${y0} L${mid + k / 2},${y1} L${x1},${y1}`;
  }
  return d;
}
function renderRoute(S) {
  const W = COL0 + 18 * COLW + 40, H = 276;
  const active = S.case ? ROUTES[S.case] : ROUTES.common;
  const reach = new Set(active);
  const ghost = ["fallback", "same", "other"].filter((k) => k !== S.case)
    .map((k) => `<path class="track ghost" d="${routePath(ROUTES[k])}"/>`).join("");
  const lanes = LANES.map(([n, y]) => `<text class="lane" x="10" y="${y + 4}">${esc(n)}</text>
      <line class="guide" x1="78" y1="${y}" x2="${W - 10}" y2="${y}"/>`).join("");
  const ends = S.case === "fallback"
    ? `<text class="term" x="${sx(7) + 22}" y="${sy(7) + 4}">UE kết nối lại từ đầu</text>` : "";
  const stations = S.steps.map((st) => {
    const [lab, cls] = STEP[st.status] || [st.status, "skip"];
    const x = sx(st.id), y = sy(st.id), lane = STATION[st.id][1];
    const lines = STATION[st.id][2].split("|");
    const below = lane >= 2;
    const ty = below ? y + 30 : y - 22 - (lines.length - 1) * 13;
    const off = reach.has(st.id) ? "" : " off";
    return `<g class="stn s-${cls}${off}${st.id === state.step ? " cur" : ""}" data-step="${st.id}" tabindex="0" role="button"
        aria-label="Bước ${st.id}: ${esc(stepName(st))}, ${esc(lab)}" aria-pressed="${st.id === state.step}">
      <title>Bước ${st.id}: ${esc(stepName(st))} (${esc(lab)})</title>
      <circle class="halo" cx="${x}" cy="${y}" r="19"/><circle class="dot" cx="${x}" cy="${y}" r="13"/>
      <text class="num" x="${x}" y="${y + 4.5}">${st.id}</text>
      <text class="lab" x="${x}" y="${ty}">${lines.map((l, i) => `<tspan x="${x}" dy="${i ? 13 : 0}">${esc(l)}</tspan>`).join("")}</text>
    </g>`;
  }).join("");
  $("route").innerHTML = `<svg viewBox="0 0 ${W} ${H}" style="max-width:${W}px" role="group" aria-label="Sơ đồ tuyến 21 bước của phiên ${S.id}">
    ${lanes}${ghost}<path class="track on" d="${routePath(active)}"/>${ends}${stations}</svg>`;
}
function pickStep(id, focus = false) {
  const S = session();
  if (!stepOf(S, id)) return;
  state.step = id;
  state.sel = defaultMsg(S, stepOf(S, id));
  renderRoute(S);
  renderDetail(S);
  writeHash();
  if (focus) $("route").querySelector(`.stn[data-step="${id}"]`)?.focus();
}
$("route").addEventListener("click", (ev) => {
  const g = ev.target.closest(".stn");
  if (g) pickStep(+g.dataset.step);
});
$("route").addEventListener("keydown", (ev) => {
  const g = ev.target.closest(".stn");
  if (!g) return;
  const id = +g.dataset.step;
  if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); pickStep(id, true); }
  else if (ev.key === "ArrowRight" && id < 21) { ev.preventDefault(); pickStep(id + 1, true); }
  else if (ev.key === "ArrowLeft" && id > 1) { ev.preventDefault(); pickStep(id - 1, true); }
});
$("prev-step").addEventListener("click", () => state.step > 1 && pickStep(state.step - 1));
$("next-step").addEventListener("click", () => state.step < 21 && pickStep(state.step + 1));
document.querySelector(".seg").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-view]");
  if (!b || b.dataset.view === state.view) return;
  state.view = b.dataset.view;
  renderDetail(session());
  writeHash();
});

// ---------------------------------------------------------------- chi tiết bước
function renderDetail(S) {
  const st = stepOf(S, state.step);
  const [lab, cls] = STEP[st.status] || [st.status, "skip"];
  $("step-title").innerHTML = `<span class="no">Bước ${st.id}</span> ${esc(stepName(st))} ${chip(lab, cls)}`;
  $("step-desc").textContent = st.desc;
  document.querySelectorAll(".seg button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.view === state.view));
  $("prev-step").disabled = st.id <= 1;
  $("next-step").disabled = st.id >= S.steps.length;
  const skipped = st.status === "SKIPPED";
  const note = $("skip-note");
  note.hidden = !(skipped && state.view === "step");
  if (!note.hidden) note.innerHTML = `<p><b>Bỏ qua.</b> ${esc(msgOf(S, st.msg_ids[0]).reason || "")}</p>
    <p class="soft">Các bản tin của bước này vẫn vẽ mờ bên dưới để biết trường hợp đó gồm những gì.</p>`;
  renderLadder(S);
  renderInspector(S);
}

// ---------------------------------------------------------------- sơ đồ bản tin
const X = { UE: 112, MAC: 222, RLC: 292, F1_DU: 364, F1_CU: 476, RRC: 546, PDCP_C: 616, NGAP: 690, E1_UP: 796, PDCP_U: 866 };
const GROUPS = [["UE", 84, 140], ["DU", 186, 408], ["CU-CP", 440, 728], ["CU-UP", 760, 900]];
const W = 912, HEAD_H = 62;

function renderLadder(S) {
  const full = state.view === "all";
  const st = stepOf(S, state.step);
  const rows = [];
  let y = 6;
  const tRef = S.t_ref;
  const steps = full ? S.steps : [st];
  for (const s of steps) {
    const [lab, cls] = STEP[s.status] || [s.status, "skip"];
    if (full) {
      const skip = s.status === "SKIPPED";
      rows.push(`<g class="band s-${cls}${skip ? " skip" : ""}${s.id === state.step ? " cur" : ""}" data-step="${s.id}">
        <rect x="0" y="${y}" width="${W}" height="${skip ? 22 : 28}"/>
        <text x="12" y="${y + (skip ? 15 : 19)}">Bước ${s.id}  ${esc(stepName(s))}</text>
        <text class="st" x="${W - 12}" y="${y + (skip ? 15 : 19)}" text-anchor="end">${esc(lab)}</text></g>`);
      y += skip ? 26 : 32;
      if (skip) continue;
    }
    for (const id of s.msg_ids) {
      const m = msgOf(S, id);
      const h = full ? 36 : 56;
      rows.push(messageRow(m, y, h, tRef, !full));
      y += h;
      if (S.blocked_at === m.id) {
        rows.push(`<g class="halt"><rect x="6" y="${y + 2}" width="${W - 12}" height="24" rx="2"/>
          <text x="${W / 2}" y="${y + 18}" text-anchor="middle">Luồng dừng ở #${m.id}. Các bản tin sau không được xét.</text></g>`);
        y += 30;
      }
    }
  }
  const H = y + 8;
  const markers = Object.entries(HEX).map(([k, c]) =>
    `<marker id="mk-${k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="${c}"/></marker>`).join("");
  const twoDu = S.ctx.du_new !== S.ctx.du_old;
  const head = GROUPS.map(([n, x1, x2]) => {
    const name = n === "DU" && twoDu ? `DU (${S.ctx.du_old} và ${S.ctx.du_new})` : n;
    return `<g class="grp"><rect x="${x1}" y="6" width="${x2 - x1}" height="24" rx="3"/>
      <text x="${(x1 + x2) / 2}" y="23" text-anchor="middle">${esc(name)}</text></g>`;
  }).join("") + Object.entries(X).map(([k, x]) =>
    `<text class="ent${k === "UE" ? " nolog" : ""}" x="${x}" y="50" text-anchor="middle">${k === "UE" ? "không có log" : esc(ENT[k][0])}</text>`).join("");
  const lifes = Object.values(X).map((x) => `<line class="life" x1="${x}" y1="0" x2="${x}" y2="${H}"/>`).join("");
  $("ladder").innerHTML = `<div class="ladder-head"><svg viewBox="0 0 ${W} ${HEAD_H}" aria-hidden="true">${head}</svg></div>
    <svg viewBox="0 0 ${W} ${H}" role="group" aria-label="${full ? "Sơ đồ bản tin cả phiên" : `Bản tin của bước ${st.id}`}">
    <defs>${markers}</defs>${lifes}${rows.join("")}</svg>`;
  if (full) {       // cuộn khung sơ đồ (không cuộn cả trang) tới dải của bước đang chọn
    const box = $("ladder"), band = box.querySelector(`.band[data-step="${state.step}"]`);
    if (band) box.scrollTop += band.getBoundingClientRect().top - box.getBoundingClientRect().top
      - box.querySelector(".ladder-head").offsetHeight - 4;
  } else $("ladder").scrollTop = 0;
}

function messageRow(m, y, h, tRef, withDesc) {
  const [lab, cls] = MSG[m.status] || [m.status, "skip"];
  const dim = ["SKIPPED", "NOT_ANALYZED", "INCOMPLETE"].includes(m.status);
  const ya = y + 24;
  const x1 = X[m.from], x2 = X[m.to];
  const name = esc(m.name);
  const tw = m.name.length * 7.1;          // bề rộng ước lượng của nhãn đậm 12.5px
  const GUT = 96;
  let shape, label;
  if (x1 === x2) {
    shape = `<path class="arrow ${m.kind}" d="M${x1},${ya - 9} h28 v12 h-25" marker-end="url(#mk-${cls})"/>`;
    label = x1 + 36 + tw > W - 4
      ? `<text class="mlabel" x="${x1 - 8}" y="${ya}" text-anchor="end">${name}</text>`
      : `<text class="mlabel" x="${x1 + 36}" y="${ya}">${name}</text>`;
  } else {
    const dir = x2 > x1 ? 1 : -1;
    shape = `<line class="arrow ${m.kind}" x1="${x1 + dir * 2}" y1="${ya}" x2="${x2 - dir * 3}" y2="${ya}" marker-end="url(#mk-${cls})"/>`;
    const cx = Math.min(Math.max((x1 + x2) / 2, GUT + tw / 2), W - 4 - tw / 2);
    label = `<text class="mlabel" x="${cx}" y="${ya - 7}" text-anchor="middle">${name}</text>`;
  }
  const desc = withDesc ? `<text class="mdesc" x="${GUT}" y="${ya + 19}">${esc(clip(m.description, 118))}</text>` : "";
  const t = m.t != null && tRef != null && !dim ? fmtMs((m.t - tRef) * 1000) : "";
  return `<g class="row s-${cls}${dim ? " dim" : ""}${m.id === state.sel ? " sel" : ""}" data-id="${m.id}" tabindex="0" role="button"
      aria-label="#${m.id} ${name}, ${esc(lab)}">
    <rect class="hit" x="0" y="${y}" width="${W}" height="${h}"/>
    <text class="gut num" x="10" y="${ya + 4}">#${m.id}</text>
    <text class="gut" x="${withDesc ? 10 : 38}" y="${ya + (withDesc ? 18 : 4)}">${esc(t)}</text>
    ${shape}${label}${desc}</g>`;
}
const clip = (s, n) => (s && s.length > n ? s.slice(0, n - 1) + "…" : s || "");

$("ladder").addEventListener("click", (ev) => {
  const g = ev.target.closest(".row");
  if (g) return select(+g.dataset.id);
  const b = ev.target.closest(".band");
  if (b) pickStep(+b.dataset.step);
});
$("ladder").addEventListener("keydown", (ev) => {
  const g = ev.target.closest(".row");
  if (!g) return;
  const rows = [...$("ladder").querySelectorAll(".row")];
  const i = rows.indexOf(g);
  let next = null;
  if (ev.key === "ArrowDown") next = rows[i + 1];
  else if (ev.key === "ArrowUp") next = rows[i - 1];
  else if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); return select(+g.dataset.id); }
  if (next) {
    ev.preventDefault();
    select(+next.dataset.id);
    $("ladder").querySelector(`.row[data-id="${next.dataset.id}"]`)?.focus();
  }
});

function select(id) {
  const S = session();
  const m = msgOf(S, id);
  if (!m) return;
  state.sel = id;
  if (m.step !== state.step) {      // bấm sang bản tin của bước khác (chế độ cả phiên hoặc nút bản tin về)
    state.step = m.step;
    renderRoute(S);
    renderDetail(S);
  } else {
    $("ladder").querySelectorAll(".row").forEach((g) => g.classList.toggle("sel", +g.dataset.id === id));
    renderInspector(S);
  }
  writeHash();
}

// ---------------------------------------------------------------- bằng chứng
function renderInspector(S) {
  const m = msgOf(S, state.sel);
  if (!m) { $("inspector").innerHTML = ""; return; }
  const [lab, cls] = MSG[m.status] || [m.status, "skip"];
  const ent = (k) => { const [n, node] = ENT[k]; return n === node ? n : `${node} ${n}`; };
  const path = m.from === m.to
    ? (m.kind === "ngap_out" ? "CU-CP NGAP → AMF" : ent(m.from))
    : m.kind === "ngap_in" ? `AMF → ${ent(m.from)} → ${ent(m.to)}` : `${ent(m.from)} → ${ent(m.to)}`;
  const tRef = S.t_ref;
  let html = `<h4 class="i-title"><span>#${m.id}</span> ${esc(m.name)}</h4>
    <p class="i-path">${chip(lab, cls)} ${esc(path)}</p>
    <p class="i-desc">${esc(m.description)}</p>`;
  // lý do "thiếu bằng chứng: [...]" đã có ở mục "Thiếu trong log" bên dưới, không lặp lại
  if (m.reason && m.status !== "SUCCESS" && !(m.missing.length && m.reason.startsWith("thiếu bằng chứng")))
    html += `<p class="i-reason s-${cls}">${esc(m.reason.replace(/^gNB: /, "log gNB: "))}</p>`;
  if (m.missing.length) {
    html += `<h5>Thiếu trong log</h5><ul class="missing">${m.missing.map((x) =>
      `<li><b>${esc(ROLE[x.role] || x.role)}</b>, <code>${esc(x.file)}</code>: ${esc(x.label)}</li>`).join("")}</ul>`;
  }
  if (m.warnings.length) html += `<h5>Cảnh báo</h5><ul class="warns">${m.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>`;
  if (m.replies?.length) {
    html += `<h5>Phản hồi</h5><ul class="replies">${m.replies.map((r) => {
      const [rl, rc] = MSG[r.status] || [r.status, "skip"];
      return `<li><button class="jump s-${rc}" data-id="${r.id}">#${r.id}</button> ${esc(r.text)} <span class="soft">(${esc(rl)})</span></li>`;
    }).join("")}</ul>`;
  }
  if (m.evidence.length) {
    html += `<h5>Dòng log làm bằng chứng</h5><ul class="ev">${m.evidence.map((e) => `
      <li><span class="role ${e.role}">${esc(ROLE[e.role] || e.role)}</span>
        <span class="label">${esc(e.label)}</span>
        <span class="where"><button class="loc" data-file="${esc(e.file)}" data-line="${e.line}" data-end="${e.line_end}"
          aria-expanded="false">${esc(e.file)}:${e.line}</button>
        ${e.mono != null && tRef != null ? `<span class="t">${esc(fmtMs((e.mono - tRef) * 1000))}</span>` : ""}</span>
      </li>`).join("")}</ul>`;
  } else if (!m.missing.length) {
    html += `<p class="soft">${m.status === "SKIPPED" ? "Không có log: bước này thuộc trường hợp không xảy ra." : "Chưa xét bản tin này."}</p>`;
  }
  const det = Object.entries(m.details || {});
  html += `<details class="tech"><summary>Chi tiết kỹ thuật</summary>
    <p>${esc(KIND[m.kind] || "")}${m.iface ? ` Phân loại: ${esc(m.iface)}.` : ""}</p>
    ${det.length ? `<h6>Giá trị trích từ log</h6><dl class="kv">${det.map(([k, v]) =>
      `<dt>${esc(k)}</dt><dd>${esc(typeof v === "object" ? JSON.stringify(v) : v)}</dd>`).join("")}</dl>` : ""}
    <h6>Mã OAI xử lý</h6><ul class="src">${m.src.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>
    ${m.branch_ref ? `<p class="soft">Nhánh: ${esc(m.branch_ref)}</p>` : ""}
    ${m.branches.length ? `<h6>Nhánh lỗi tool kiểm</h6><ul class="src">${m.branches.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>` : ""}
  </details>`;
  $("inspector").innerHTML = html;
}

$("inspector").addEventListener("click", (ev) => {
  const j = ev.target.closest(".jump");
  if (j) return select(+j.dataset.id);
  const b = ev.target.closest(".loc");
  if (b) return showLog(b);
  const close = ev.target.closest(".logbox .close");
  if (close) {
    const li = close.closest("li");
    li.querySelector(".loc").setAttribute("aria-expanded", "false");
    close.closest(".logbox").remove();
  }
});

async function showLog(btn) {
  const li = btn.closest("li");
  const old = li.querySelector(".logbox");
  btn.setAttribute("aria-expanded", String(!old));
  if (old) return old.remove();
  const { file, line, end } = btn.dataset;
  const box = document.createElement("div");
  box.className = "logbox";
  box.innerHTML = `<header><span>${esc(file)}, dòng ${line}${end !== line ? `–${end}` : ""}</span><button type="button" class="close">Đóng</button></header><pre>Đang đọc log…</pre>`;
  li.appendChild(box);
  try {
    const d = await getJSON(`/api/runs/${encodeURIComponent(state.runName)}/log?file=${encodeURIComponent(file)}&line=${line}&end=${end}`);
    box.querySelector("pre").innerHTML = d.lines.map((l) =>
      `<span class="ln${l.n >= d.line && l.n <= d.end ? " hl" : ""}"><span>${l.n}</span>${esc(l.text)}</span>`).join("");
    const hl = box.querySelector(".hl");
    if (hl) box.querySelector("pre").scrollTop = hl.offsetTop - 40;
  } catch (e) {
    box.querySelector("pre").textContent = `Không đọc được log: ${e.message}`;
  }
}

// ---------------------------------------------------------------- theo dõi thư mục run
function watch() {
  const w = $("watch"), t = $("watch-text");
  const es = new EventSource("/api/events");
  es.onopen = () => { w.className = "watch on"; t.textContent = "Đang theo dõi thư mục run"; };
  es.onerror = () => { w.className = "watch off"; t.textContent = "Mất kết nối tới server, đang thử lại"; };
  es.addEventListener("runs", async () => {
    await loadRuns();
    if (state.runName) openRun(state.runName, state.sid, state.step, state.sel, true);
  });
}

// ---------------------------------------------------------------- khởi động
(async function init() {
  await loadRuns();
  const h = readHash();
  if (h.v === "all") state.view = "all";
  const name = h.run && state.runs.some((r) => r.name === h.run) ? h.run : state.runs.find((r) => !r.error)?.name;
  if (name) await openRun(name, h.s, h.st, h.m);
  watch();
})();
