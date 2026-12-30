"use strict";

// ---------------------------------------------------------------- bảng tra
// Một bộ từ cho cả trang: kết luận phiên, trạng thái bước, trạng thái bản tin.
const OUTCOME = {
  SUCCESS: ["Thành công", "ok"],
  FALLBACK_RRCSETUP: ["Fallback RRCSetup", "fb"],
  NO_REESTABLISHMENT: ["Không re-establish", "fail"],
  DROPPED: ["CU-CP bỏ yêu cầu", "fail"],
  FAILED: ["Thất bại", "fail"],
  INCOMPLETE: ["Chưa đủ log", "inc"],
  E1_LATE: ["E1 đến muộn", "warn"],
  RRC_CONFIRMED: ["RRC hoàn tất, thiếu log gNB", "warn"],
  ANALYSIS_ERROR: ["Lỗi phân tích", "fail"],
  ABORTED: ["Dừng giữa chừng", "skip"],
  TRIGGER_ERROR: ["Lỗi gây sự cố", "fail"],
  PREFLIGHT_FAILED: ["Ping ban đầu lỗi", "skip"],
  UL_SELF_RECOVERY: ["UL tự hồi", "ok"],
  NO_UL_FAILURE: ["Chưa thấy UL failure", "skip"],
  PROCESSING: ["Đang xử lý", "proc"],
};
const MSG = {
  SUCCESS: ["đủ log", "ok"], WARN: ["cảnh báo", "warn"], BLOCKED: ["dừng", "fail"], FALLBACK: ["fallback", "fb"],
  SKIPPED: ["bỏ qua", "skip"], NOT_ANALYZED: ["chưa xét", "na"], INCOMPLETE: ["chưa đủ log", "inc"],
  PROCESSING: ["đang xử lý", "proc"],
};
const STEP = {
  PASS: ["đạt", "ok"], WARN: ["cảnh báo", "warn"], FALLBACK: ["fallback", "fb"], FAIL: ["dừng", "fail"],
  SKIPPED: ["bỏ qua", "skip"], INCOMPLETE: ["chưa xét", "inc"], PROCESSING: ["đang xử lý", "proc"],
};
const HEX = { ok: "#3d7a4a", warn: "#a8690f", fail: "#b3362b", fb: "#7356a8", skip: "#aaa497", na: "#aaa497",
  inc: "#aaa497", proc: "#3d6a9c" };   // trùng các biến màu trạng thái trong style.css

// 21 bước: [nhãn trên sơ đồ tuyến ("|" xuống dòng), tên đầy đủ]. Tên bản tin giữ như tool và tài liệu PDF.
const STEPS = {
  1: ["UL|failure", "DU mất UE cũ (UL failure)"],
  2: ["Msg1|Msg2", "Truy nhập ngẫu nhiên: Msg1, Msg2"],
  3: ["Msg3", "Msg3: RRCReestablishmentRequest"],
  4: ["F1 lên|CU-CP", "F1: chuyển yêu cầu lên CU-CP"],
  5: ["Kiểm|yêu cầu", "CU-CP kiểm tra yêu cầu"],
  6: ["Giải phóng|UE cũ", "Fallback: AMF giải phóng UE cũ"],
  7: ["RRC|Setup", "Fallback: RRCSetup, RRCSetupComplete"],
  8: ["Giải phóng|ở DU cũ", "Khác cell: giải phóng UE ở DU cũ"],
  9: ["Tạo|Reest.", "Tạo RRCReestablishment, PDCP SRB1"],
  10: ["F1 xuống|DU", "F1: gửi RRCReestablishment xuống DU"],
  11: ["DU tiếp|quản UE cũ", "Cùng cell: DU tiếp quản UE cũ"],
  12: ["DU mới", "Khác cell: DU mới không có UE cũ"],
  13: ["Msg4", "Msg4: RRCReestablishment tới UE"],
  14: ["Reest.|Complete", "RRCReestablishmentComplete"],
  15: ["F1 UE Ctx|Mod", "Cùng cell: F1 UE Context Modification"],
  16: ["F1 Setup|+ E1", "Khác cell: F1 UE Context Setup, E1 lần 1"],
  17: ["SRB2|+ E1", "PDCP SRB2, E1 khôi phục DRB"],
  18: ["Reconfig", "RRCReconfiguration"],
  19: ["Reconfig|Complete", "RRCReconfigurationComplete"],
  20: ["F1 báo|DU xong", "F1: báo DU cấu hình đã xong"],
  21: ["User|plane", "User plane chạy lại"],
};
const stepName = (st) => STEPS[st.id]?.[1] || st.name;
const CASE = { same: "Cùng cell", other: "Khác cell" };
const CELL = { same_cell: "cùng cell", other_du: "khác cell", other_cell_same_du: "khác cell, cùng DU",
  rollback: "quay về cell nguồn" };
const DU_OF = { "du.log": "oai-du", "du2.log": "oai-du2" };
// Chiều fade của run (server.py fade_dir): run trước 4/12 không có fade_ul là chỉ đường xuống.
const FADE = { both: "fade hai chiều", dl: "fade chỉ đường xuống", ul: "fade chỉ đường lên" };
// Tiêu đề run; server cũ (chưa restart sau khi cập nhật) không gửi title thì dùng nhãn thư mục.
const runTitle = (r) => r.title || r.label || r.name;
const ROLE = { SEND: "Gửi", RECV: "Nhận", PROC: "Xử lý" };
const ROLE_SIDE = { SEND: "phía gửi", RECV: "phía nhận", PROC: "xử lý" };
const ENT = {
  UE: ["UE", "UE"], MAC: ["MAC", "DU"], RLC: ["RLC", "DU"], F1_DU: ["F1AP, GTP-U", "DU"],
  F1_CU: ["F1AP", "CU-CP"], RRC: ["RRC", "CU-CP"], PDCP_C: ["PDCP-C", "CU-CP"], NGAP: ["NGAP", "CU-CP"],
  E1_UP: ["E1AP", "CU-UP"], PDCP_U: ["PDCP-U", "CU-UP"],
};

// Sơ đồ tuyến: cột và làn của từng bước. Làn: 0 fallback, 1 cùng cell, 2 chung, 3 khác cell.
const LANE_OF = { 1: [1, 2], 2: [2, 2], 3: [3, 2], 4: [4, 2], 5: [5, 2], 6: [6, 0], 7: [7, 0], 8: [6, 3], 9: [7, 2],
  10: [8, 2], 11: [9, 1], 12: [9, 3], 13: [10, 2], 14: [11, 2], 15: [12, 1], 16: [12, 3], 17: [13, 2], 18: [14, 2],
  19: [15, 2], 20: [16, 2], 21: [17, 2] };
// Làn trên cùng chừa 62 px phía trên cho nhãn hai dòng của bước 6, 7.
const LANES = [["Fallback", 62], ["Cùng cell", 120], ["", 178], ["Khác cell", 236]];
const ROUTES = {
  common: [1, 2, 3, 4, 5],
  fallback: [1, 2, 3, 4, 5, 6, 7],
  same: [1, 2, 3, 4, 5, 9, 10, 11, 13, 14, 15, 17, 18, 19, 20, 21],
  other: [1, 2, 3, 4, 5, 8, 9, 10, 12, 13, 14, 16, 17, 18, 19, 20, 21],
};
// Vẽ theo bề rộng thật của khung (1 đơn vị SVG = 1 px): cỡ chữ cố định, khoảng cách giữa các cột giãn theo màn hình.
const ROUTE_X0 = 96, ROUTE_R = 36, ROUTE_COLS = 17;
let colW = 62;

// ---------------------------------------------------------------- tiện ích
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const chip = (text, cls) => `<span class="chip s-${cls}">${esc(text)}</span>`;
const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
// Cho phép xuống dòng trước "Complete" trong tên bản tin dài (RRCReconfigurationComplete) thay vì cắt giữa chữ.
const wrapName = (s) => esc(s).replace(/([a-z])(Complete|Request|Response)/g, "$1<wbr>$2");
const noGnb = (s) => (s || "").replace(/^gNB: /, "");
function fmtMs(ms) {
  if (ms == null) return "";
  const a = Math.abs(ms), s = ms < 0 ? "−" : "+";
  return a >= 1000 ? `${s}${(a / 1000).toFixed(2)} s` : `${s}${a.toFixed(0)} ms`;
}
function dur(ms) {
  if (ms == null) return null;
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${ms.toFixed(0)} ms`;
}
function localClock(iso) {
  const d = iso ? new Date(iso.replace(/(\.\d{3})\d*Z$/, "$1Z")) : null;
  return d && !isNaN(d) ? d.toLocaleTimeString("vi-VN", { timeZone: state.tz || undefined, hour12: false }) : "?";
}
async function getJSON(url) {
  const res = await fetch(url, { cache: "no-store" });
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || res.statusText);
  return body;
}

// ---------------------------------------------------------------- trạng thái
const state = { runs: [], run: null, runJSON: "", runName: null, sid: null, step: null, sel: null, view: "step", tz: "" };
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
    $("tz").textContent = `giờ ${data.tz_abbr}`;
    renderRunList();
  } catch (e) {
    $("run-list").innerHTML = `<p class="notice error">Không đọc được danh sách run: ${esc(e.message)}</p>`;
  }
}

function runOutcome(r) {
  if (r.capturing) return ["Đang thu log", "proc"];
  if (r.params?.stop === "aborted") return OUTCOME.ABORTED;
  if (r.status && OUTCOME[r.status]) return OUTCOME[r.status];
  if (r.error) return ["Lỗi phân tích", "skip"];
  if (!r.sessions.length) return [OUTCOME.NO_REESTABLISHMENT[0], "skip"];
  const order = ["PROCESSING", "ANALYSIS_ERROR", "FAILED", "DROPPED", "NO_REESTABLISHMENT", "INCOMPLETE", "E1_LATE", "RRC_CONFIRMED", "FALLBACK_RRCSETUP", "SUCCESS"];
  const worst = order.find((o) => r.sessions.some((s) => s.outcome === o)) || r.sessions[0].outcome;
  return OUTCOME[worst] || [worst, "skip"];
}

function renderRunList() {
  const q = $("filter").value.trim().toLowerCase();
  const list = $("run-list");
  if (!state.runs.length) {
    list.innerHTML = `<p class="run-day">Chưa có lượt chạy nào. Chạy <code>./lab.sh rlf</code> để tạo lượt đầu tiên.</p>`;
    return;
  }
  let html = "", lastDay = null, shown = 0;
  for (const r of state.runs) {
    const [olabel, ocls] = runOutcome(r);
    const cells = [...new Set(r.sessions.map((s) => CELL[s.cell_change]).filter(Boolean))];
    if (q && !`${r.name} ${runTitle(r)} ${r.how || ""} ${olabel} ${cells.join(" ")}`.toLowerCase().includes(q)) continue;
    shown++;
    const day = r.day || "Không rõ ngày";
    if (day !== lastDay) { html += `<p class="run-day">${esc(day)}</p>`; lastDay = day; }
    const extra = [cells.join(", "), r.sessions.length > 1 ? `${r.sessions.length} phiên` : "",
      r.params?.timers_overlay || r.params?.du_t310_ms || r.params?.du_n310 ? "timer tùy chỉnh" : ""].filter(Boolean).join(", ");
    html += `<button class="run-item s-${ocls}" data-run="${esc(r.name)}" aria-current="${r.name === state.runName}">
      <span class="name">${wrapName(runTitle(r))}</span><span class="time">${esc(r.time || "")}</span>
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
// refresh: làm mới do SSE; run không đổi thì giữ nguyên trang (cuộn, đoạn log đang mở), đổi thì vẽ lại giữ cuộn.
async function openRun(name, sid = null, step = null, msg = null, refresh = false) {
  state.runName = name;
  renderRunList();
  let run, text;
  try {
    run = await getJSON(`/api/runs/${encodeURIComponent(name)}`);
    text = JSON.stringify(run);
  } catch (e) {
    if (state.runName !== name) return;   // đã bấm sang run khác trong lúc chờ
    $("empty").hidden = false;
    $("run-view").hidden = true;
    $("empty").innerHTML = `<h2>Không mở được lượt chạy này</h2><p>${esc(e.message)}</p>`;
    return;
  }
  if (state.runName !== name) return;     // đã bấm sang run khác trong lúc chờ: bỏ kết quả muộn
  if (refresh && text === state.runJSON && !$("run-view").hidden) return;
  state.run = run;
  state.runJSON = text;
  const ids = run.sessions.map((s) => s.id);
  state.sid = ids.includes(sid) ? sid : ids[0] ?? null;
  state.step = step;
  state.sel = msg;
  $("empty").hidden = true;
  $("run-view").hidden = false;
  renderRun(refresh);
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
  $("run-label").innerHTML = wrapName(runTitle(r));
  // Dòng phụ: cách gây (catalog() của lab.sh), giờ, DU, chiều fade (điều kiện lab đi kèm số đo), tên thư mục run.
  const du = p.serving_du ? `${p.serving_du}${p.target_du ? ` → ${p.target_du}` : ""}` : "";
  const bits = [`${r.day || ""} ${r.time || ""}`, du, FADE[r.fade] || ""].filter((b) => b.trim()).map(esc);
  if (r.cpuset) bits.push(`CPU ${esc(r.cpuset)} (${r.cpu_source === "docker" ? "Docker" : "biến môi trường"})`);
  if (p.du_t310_ms) bits.push(`T310 ${esc(p.du_t310_ms)} ms`);
  if (p.du_n310) bits.push(`N310 ${esc(p.du_n310)}`);
  if (p.timers_overlay) bits.push(esc(p.timers_overlay));
  bits.push(`<code>${esc(r.name)}</code>`);
  $("run-meta").innerHTML = (r.how ? `<span class="how">${esc(r.how)}</span>` : "")
    + `<span class="when">${bits.join(" · ")}</span>`;
  $("session-tabs").innerHTML = r.sessions.length > 1
    ? r.sessions.map((s) => `<button role="tab" data-sid="${s.id}" aria-selected="${s.id === state.sid}">Phiên ${s.id}, ${esc(s.time.slice(0, 8))}</button>`).join("")
    : "";

  let notes = "";
  if (r.status === "PREFLIGHT_FAILED") notes += "<p>Chưa nhận được ping ban đầu. Lab dừng trước khi gây sự cố.</p>";
  if (r.status === "TRIGGER_ERROR") notes += `<p>Gây sự cố lỗi (mã ${esc(p.trigger_rc)}). Lượt này bị loại khỏi thống kê.</p>`;
  if (r.status === "ANALYSIS_ERROR") notes += "<p>Lỗi công cụ phân tích. Lượt này bị loại khỏi thống kê.</p>";
  if (r.status === "NO_UL_FAILURE") notes += "<p>Không thấy UL failure hoặc yêu cầu re-establishment trong cửa sổ thu.</p>";
  if (r.ping?.transmitted != null) {
    const q = r.ping;
    const before = q.replies_before == null ? "" : ` · phản hồi trước/sau trigger ${q.replies_before}/${q.replies_after}`;
    const gap = q.max_gap_ms == null ? "" : ` · khoảng lớn nhất giữa hai phản hồi ${(q.max_gap_ms / 1000).toFixed(3)} s`;
    notes += `<p>Ping nhận ${q.replies}/${q.transmitted} · mất ${q.packet_loss_percent}%${before}${gap}.</p>`;
    if (q.ping_recovered === false) notes += `<p><strong>Chưa thấy ping phục hồi.</strong> ${q.trailing_unanswered} gói cuối chưa có phản hồi, khoảng ${(q.trailing_outage_ms / 1000).toFixed(3)} s từ phản hồi cuối tới lúc dừng.</p>`;
    if (q.ping_recovered === true) notes += "<p>Đã thấy phản hồi ping sau khoảng mất gói.</p>";
  }
  if (r.capturing && !p.trigger) notes += "<p>Lab đang kiểm tra ping trước khi gây sự cố.</p>";
  else if (r.capturing) notes += `<p>lab.sh đang thu log (từ ${esc(localClock(p.since))}), kết quả hiện khi thu xong.</p>`;
  if (p.stop === "aborted") notes += `<p>lab.sh dừng giữa chừng (lỗi hoặc Ctrl-C, mã ${esc(p.rc ?? "?")}); log chép tới lúc dừng, có thể chưa đủ.</p>`;
  if (p.stop === "max") notes += `<p>Dừng thu log sau ${esc(p.capture_max)} s; phiên chưa có kết luận lúc đó ghi là Chưa đủ log.</p>`;
  if (r.notes?.length) notes += r.notes.map((n) => `<p>${esc(n)}</p>`).join("");
  $("run-notes").innerHTML = (r.error ? `<div class="notice error"><p>${esc(r.error)}</p></div>` : "")
    + (notes ? `<div class="notice">${notes}</div>` : "");

  $("run-files").innerHTML = Object.entries(r.extra || {})
    .map(([f, t]) => `<h5>${esc(f)}</h5><pre>${esc(t.trim())}</pre>`).join("") +
    (r.stats ? `<h5>Số dòng log đã đọc</h5><pre>${esc(Object.entries(r.stats).map(([k, v]) => `${k}: ${v}`).join("\n"))}</pre>` : "");
  $("run-files-box").hidden = !Object.keys(r.extra || {}).length && !r.stats;

  const S = session();
  $("session-view").hidden = !S;
  if (!S) return writeHash();
  if (!stepOf(S, state.step)) state.step = state.sel && msgOf(S, state.sel) ? msgOf(S, state.sel).step : defaultStep(S);
  const st = stepOf(S, state.step);
  if (!st.msg_ids.includes(state.sel) && !(state.view === "all" && msgOf(S, state.sel))) state.sel = defaultMsg(S, st);
  renderVerdict(S);
  renderRoute(S);
  renderDetail(S, keepScroll);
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
// Vì sao: dựng từ bản tin dừng và thứ thiếu trong log (dữ liệu có cấu trúc của tool).
function missingText(list) {
  return list.map((x) => `thiếu trong ${x.file} (${ROLE_SIDE[x.role] || x.role}): ${x.label}`).join("; ");
}
function why(S) {
  const b = S.blocked_at != null ? msgOf(S, S.blocked_at) : null;
  if (S.outcome === "RRC_CONFIRMED") return { head: "", msgs: b ? [b] : [], text: S.reason };
  if (b) {
    const st = stepOf(S, b.step);
    return { head: `Dừng ở bước ${b.step}: ${st ? stepName(st) : ""}`, msgs: [b],
      text: b.missing.length ? missingText(b.missing) : noGnb(b.reason) };
  }
  if (S.outcome === "FALLBACK_RRCSETUP") return { head: "", msgs: [], text: S.reason };
  const warns = S.messages.filter((m) => m.status === "WARN");
  if (S.outcome === "SUCCESS") return { head: warns.length ? `${warns.length} cảnh báo` : "", msgs: warns, text: "" };
  return { head: "", msgs: [], text: S.reason };
}

function renderVerdict(S) {
  const [olabel, ocls] = OUTCOME[S.outcome] || [S.outcome, "skip"];
  const c = S.ctx, mk = S.marks || {};
  const since = (k) => (mk[k] != null && mk.t_req != null ? (mk[k] - mk.t_req) * 1000 : null);
  const figs = [
    ["RRCReestablishmentComplete", "t_rrc − t_req", since("t_rrc")],
    ["RRCReconfigurationComplete", "cfg_recovery_ms", since("t_cfg")],
    ["PDCP giao DRB cho SDAP tại CU-UP", "drb_recovery_ms", since("t_drb")],
  ];
  const facts = [];
  if (c.old_rnti && c.new_rnti) facts.push(["C-RNTI cũ → mới", `${c.old_rnti} → ${c.new_rnti}`]);
  else if (c.old_rnti || c.new_rnti) facts.push([c.old_rnti ? "C-RNTI cũ" : "C-RNTI mới", c.old_rnti || c.new_rnti]);
  if (c.pci != null) {
    const a = `PCI ${c.pci} (${DU_OF[c.du_old] || c.du_old})`, b = `PCI ${c.pci_new} (${DU_OF[c.du_new] || c.du_new})`;
    facts.push(["Cell", c.pci_new != null && (c.pci_new !== c.pci || c.du_new !== c.du_old) ? `${a} → ${b}` : a]);
  }
  if (c.cause) facts.push(["Nguyên nhân UE ghi trong Msg3", c.cause]);
  const w = why(S);
  const jumps = w.msgs.map((m) => {
    const [, mc] = MSG[m.status] || [m.status, "skip"];
    return `<button type="button" class="jump s-${mc}" data-id="${m.id}">#${m.id}</button> ${esc(m.name)}`;
  });
  const notes = (S.context_notes || []).map((n) => `<li>${esc(n.text)} <span class="soft">(${esc(n.where)})</span></li>`).join("");
  const hasFig = figs.some((f) => f[2] != null);
  const v = $("verdict");
  v.className = `verdict s-${ocls}`;
  v.innerHTML = `<div class="v-main">
      <p class="outcome">${esc(olabel)}${CASE[S.case] ? ` <span class="where">${esc(CASE[S.case])}</span>` : ""}</p>
      ${w.head ? `<p class="why-head">${esc(w.head)}</p>` : ""}
      ${jumps.length ? `<ul class="why-msgs">${jumps.map((j) => `<li>${j}</li>`).join("")}</ul>` : ""}
      ${w.text ? `<p class="why-text">${esc(w.text)}</p>` : ""}
      <dl class="facts">${facts.map(([k, x]) => `<div><dt>${esc(k)}</dt><dd>${esc(x)}</dd></div>`).join("")}</dl>
      ${notes ? `<div class="ctx-notes"><p>Ghi chú (không phải bằng chứng):</p><ul>${notes}</ul></div>` : ""}
    </div>
    ${mk.t_req != null && !hasFig && S.case !== "fallback" ? `<p class="figs-none">Không có số đo: phiên dừng trước RRCReestablishmentComplete.</p>` : ""}
    ${hasFig ? `<div class="v-figs"><p class="figs-cap">Thời gian từ t_req (CU-CP nhận RRCReestablishmentRequest) tới, đồng hồ máy lab</p>
      <dl class="figs">${figs.map(([lab, key, ms]) =>
      `<div${ms == null ? ' class="none"' : ""}><dt>${wrapName(lab)} <i>${esc(key)}</i></dt><dd>${ms == null ? "không có" : esc(dur(ms))}</dd></div>`).join("")}</dl></div>` : ""}`;
}
$("verdict").addEventListener("click", (ev) => {
  const j = ev.target.closest(".jump");
  if (j) {
    select(+j.dataset.id, false);   // cuộn tới đầu phần chi tiết; đầu cột bằng chứng nằm trong màn hình ngay dưới sơ đồ
    document.querySelector(".detail").scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "start" });
  }
});

// ---------------------------------------------------------------- sơ đồ tuyến
const sx = (id) => ROUTE_X0 + (LANE_OF[id][0] - 1) * colW;
const sy = (id) => LANES[LANE_OF[id][1]][1];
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
function renderRoute(S, again = true) {
  // cột rộng 53–96 px (dưới 60 px thì chữ nhỏ hơn 0,5 px cho nhãn khỏi chạm nhau; 53 px vừa khung 989 px của màn
  // 1280 px có thanh cuộn); hẹp hơn nữa thì cuộn ngang
  const avail = $("route").clientWidth || 1100;
  lastW = avail;
  colW = Math.max(53, Math.min(96, (avail - ROUTE_X0 - ROUTE_R) / (ROUTE_COLS - 1)));
  const W = Math.round(ROUTE_X0 + (ROUTE_COLS - 1) * colW + ROUTE_R), H = 300;
  const active = S.case ? ROUTES[S.case] : ROUTES.common;
  const reach = new Set(active);
  const ghost = ["fallback", "same", "other"].filter((k) => k !== S.case)
    .map((k) => `<path class="track ghost" d="${routePath(ROUTES[k])}"/>`).join("");
  const lanes = LANES.map(([n, y]) => `<text class="lane" x="10" y="${y + 4}">${esc(n)}</text>
      <line class="guide" x1="76" y1="${y}" x2="${W - 10}" y2="${y}"/>`).join("");
  const ends = S.case === "fallback"
    ? `<text class="term" x="${sx(7) + 22}" y="${sy(7) + 4}">UE kết nối lại từ đầu</text>` : "";
  const stations = S.steps.map((st) => {
    const [lab, cls] = STEP[st.status] || [st.status, "skip"];
    const x = sx(st.id), y = sy(st.id), lane = LANE_OF[st.id][1];
    const lines = (STEPS[st.id]?.[0] || String(st.id)).split("|");
    const ty = lane >= 2 ? y + 32 : y - 24 - (lines.length - 1) * 14;
    const off = reach.has(st.id) ? "" : " off";
    return `<g class="stn s-${cls}${off}${st.id === state.step ? " cur" : ""}" data-step="${st.id}" tabindex="0" role="button"
        aria-label="Bước ${st.id}: ${esc(stepName(st))}, ${esc(lab)}" aria-pressed="${st.id === state.step}">
      <title>Bước ${st.id}: ${esc(stepName(st))} (${esc(lab)})</title>
      <circle class="halo" cx="${x}" cy="${y}" r="20"/><circle class="dot" cx="${x}" cy="${y}" r="14"/>
      <text class="num" x="${x}" y="${y + 4.5}">${st.id}</text>
      <text class="lab" x="${x}" y="${ty}">${lines.map((l, i) => `<tspan x="${x}" dy="${i ? 14 : 0}">${esc(l)}</tspan>`).join("")}</text>
    </g>`;
  }).join("");
  $("route").innerHTML = `<svg class="${colW < 60 ? "tight" : ""}" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="group" aria-label="Sơ đồ 21 bước của phiên ${S.id}">
    ${lanes}${ghost}<path class="track on" d="${routePath(active)}"/>${ends}${stations}</svg>`;
  // Nội dung vừa vẽ có thể làm hiện thanh cuộn dọc của trang (thanh cuộn thường, không overlay): khung hẹp lại thì
  // vẽ lại một lần theo bề rộng mới.
  if (again && $("route").clientWidth && Math.abs($("route").clientWidth - avail) >= 1) renderRoute(S, false);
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
function renderDetail(S, keepScroll = false) {
  const st = stepOf(S, state.step);
  const [lab, cls] = STEP[st.status] || [st.status, "skip"];
  $("step-title").innerHTML = `<span class="no">Bước ${st.id}</span> ${esc(stepName(st))} ${chip(lab, cls)}`;
  document.querySelectorAll(".seg button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.view === state.view));
  $("prev-step").disabled = st.id <= 1;
  $("next-step").disabled = st.id >= S.steps.length;
  const note = $("skip-note");
  note.hidden = !(st.status === "SKIPPED" && state.view === "step");
  if (!note.hidden) note.innerHTML = `<p><b>Bỏ qua:</b> ${esc(msgOf(S, st.msg_ids[0]).reason || "")}</p>`;
  renderLadder(S, keepScroll);
  renderInspector(S);
}

// ---------------------------------------------------------------- sơ đồ bản tin
const X = { UE: 112, MAC: 222, RLC: 292, F1_DU: 364, F1_CU: 476, RRC: 546, PDCP_C: 616, NGAP: 690, E1_UP: 796, PDCP_U: 866 };
const GROUPS = [["UE", 84, 140], ["DU", 186, 408], ["CU-CP", 440, 728], ["CU-UP", 760, 900]];
// Bề rộng thật của nhãn bản tin (đậm 13px, font --ui) để nhãn không tràn mép phải sơ đồ.
const textW = (() => {
  const c = document.createElement("canvas").getContext("2d");
  return (t) => {
    c.font = `600 13px ${getComputedStyle(document.documentElement).getPropertyValue("--ui")}`;
    return c.measureText(t).width + 2;
  };
})();
const BASE_W = 912, HEAD_H = 62;
// Bề rộng vẽ (px) và hệ số giãn lifeline so với BASE_W; đặt lại mỗi lần vẽ theo khung.
let W = BASE_W, kx = 1;
const lx = (k) => Math.round(X[k] * kx);

function renderLadder(S, keepScroll = false) {
  const full = state.view === "all";
  const box = $("ladder"), oldTop = box.scrollTop;
  lastLadderW = box.clientWidth;
  W = Math.round(Math.max(680, Math.min(1180, box.clientWidth || BASE_W)));
  kx = W / BASE_W;
  const st = stepOf(S, state.step);
  const rows = [];
  let y = 6;
  const tRef = S.t_ref;
  for (const s of full ? S.steps : [st]) {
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
          <text x="${W / 2}" y="${y + 18}" text-anchor="middle">Dừng ở #${m.id}; các bản tin sau chưa xét.</text></g>`);
        y += 30;
      }
    }
  }
  const H = y + 8;
  const markers = Object.entries(HEX).map(([k, c]) =>
    `<marker id="mk-${k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="${c}"/></marker>`).join("");
  const twoDu = S.ctx.du_new !== S.ctx.du_old;
  const head = GROUPS.map(([n, x1, x2]) => {
    const name = n === "DU" && twoDu ? `DU (${DU_OF[S.ctx.du_old] || S.ctx.du_old} → ${DU_OF[S.ctx.du_new] || S.ctx.du_new})` : n;
    const a = Math.round(x1 * kx), b = Math.round(x2 * kx);
    return `<g class="grp"><rect x="${a}" y="6" width="${b - a}" height="24" rx="3"/>
      <text x="${(a + b) / 2}" y="23" text-anchor="middle">${esc(name)}</text></g>`;
  }).join("") + (S.t_ref_name ? `<text class="ent nolog" x="8" y="23">từ ${esc(S.t_ref_name)}</text>` : "") + Object.keys(X).map((k) =>
    `<text class="ent${k === "UE" ? " nolog" : ""}" x="${lx(k)}" y="50" text-anchor="middle">${k === "UE" ? "không có log" : esc(ENT[k][0])}</text>`).join("");
  const lifes = Object.keys(X).map((k) => `<line class="life" x1="${lx(k)}" y1="0" x2="${lx(k)}" y2="${H}"/>`).join("");
  $("ladder").innerHTML = `<div class="ladder-head"><svg width="${W}" height="${HEAD_H}" viewBox="0 0 ${W} ${HEAD_H}" aria-hidden="true">${head}</svg></div>
    <svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="group" aria-label="${full ? "Bản tin cả phiên" : `Bản tin của bước ${st.id}`}">
    <defs>${markers}</defs>${lifes}${rows.join("")}</svg>`;
  if (keepScroll) box.scrollTop = oldTop;
  else if (full) {       // cuộn khung sơ đồ (không cuộn cả trang) tới dải của bước đang chọn
    const band = box.querySelector(`.band[data-step="${state.step}"]`);
    if (band) box.scrollTop += band.getBoundingClientRect().top - box.getBoundingClientRect().top
      - box.querySelector(".ladder-head").offsetHeight - 4;
  } else box.scrollTop = 0;
}

function messageRow(m, y, h, tRef, withDesc) {
  const [lab, cls] = MSG[m.status] || [m.status, "skip"];
  const dim = ["SKIPPED", "NOT_ANALYZED", "INCOMPLETE"].includes(m.status);
  const ya = y + 24;
  const x1 = lx(m.from), x2 = lx(m.to);
  const name = esc(m.name);
  const tw = textW(m.name);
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
  const desc = withDesc ? `<text class="mdesc" x="${GUT}" y="${ya + 19}">${esc(clip(m.description, Math.floor((W - GUT - 10) / 6.6)))}</text>` : "";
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

function select(id, reveal = true) {
  const S = session();
  const m = msgOf(S, id);
  if (!m) return;
  state.sel = id;
  if (m.step !== state.step) {      // bấm sang bản tin của bước khác (chế độ cả phiên hoặc nút bản tin trả lời)
    state.step = m.step;
    renderRoute(S);
    renderDetail(S);
  } else {
    $("ladder").querySelectorAll(".row").forEach((g) => g.classList.toggle("sel", +g.dataset.id === id));
    renderInspector(S);
  }
  writeHash();
  if (reveal) revealInspector(id);
}

// Màn ≤ 1530 px: cột bằng chứng nằm dưới sơ đồ bản tin (style.css). Chọn bản tin khi đầu cột còn dưới mép màn hình
// thì cuộn trang vừa đủ để thấy đầu cột, nhưng không đẩy hàng vừa chọn khỏi màn hình.
function revealInspector(id) {
  if (!matchMedia("(max-width: 1530px)").matches) return;
  const want = $("inspector").getBoundingClientRect().top - (innerHeight - 200);   // thấy 200 px đầu cột
  if (want <= 0) return;
  const row = $("ladder").querySelector(`.row[data-id="${id}"]`);
  const by = Math.min(want, row ? row.getBoundingClientRect().top - 8 : want);
  if (by > 0) window.scrollBy({ top: by, behavior: reduced() ? "auto" : "smooth" });
}

// ---------------------------------------------------------------- bằng chứng của một bản tin
function renderInspector(S) {
  const m = msgOf(S, state.sel);
  if (!m) { $("inspector").innerHTML = ""; return; }
  const [lab, cls] = MSG[m.status] || [m.status, "skip"];
  const ent = (k) => { const [n, node] = ENT[k]; return n === node ? n : `${node} ${n}`; };
  const path = m.from === m.to
    ? (m.kind === "ngap_out" ? "CU-CP NGAP → AMF" : ent(m.from))
    : m.kind === "ngap_in" ? `AMF → ${ent(m.from)} → ${ent(m.to)}` : `${ent(m.from)} → ${ent(m.to)}`;
  const tRef = S.t_ref;
  let html = `<h4 class="i-title"><span>#${m.id}</span> ${wrapName(m.name)}</h4>
    <p class="i-path">${chip(lab, cls)} ${esc(path)}</p>
    <p class="i-desc">${esc(m.description)}</p>`;
  // lý do "thiếu bằng chứng: [...]" đã có ở mục "Thiếu trong log" bên dưới, không lặp lại
  if (m.reason && m.status !== "SUCCESS" && !(m.missing.length && m.reason.startsWith("thiếu bằng chứng")))
    html += `<p class="i-reason s-${cls}">${esc(noGnb(m.reason))}</p>`;
  if (m.missing.length) {
    html += `<h5>Thiếu trong log</h5><ul class="missing">${m.missing.map((x) =>
      `<li><b>${esc(ROLE[x.role] || x.role)}</b>, <code>${esc(x.file)}</code>: ${esc(x.label)}</li>`).join("")}</ul>`;
  }
  if (m.warnings.length) html += `<h5>Cảnh báo</h5><ul class="warns">${m.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>`;
  if (m.replies?.length) {
    html += `<h5>Bản tin trả lời</h5><ul class="replies">${m.replies.map((r) => {
      const [rl, rc] = MSG[r.status] || [r.status, "skip"];
      return `<li><button class="jump s-${rc}" data-id="${r.id}">#${r.id}</button> ${esc(r.text)} <span class="soft">(${esc(rl)})</span></li>`;
    }).join("")}</ul>`;
  }
  if (m.evidence.length) {
    html += `<h5>Bằng chứng trong log</h5><ul class="ev">${m.evidence.map((e) => `
      <li><span class="role ${e.role}">${esc(ROLE[e.role] || e.role)}</span>
        <span class="label">${esc(e.label)}</span>
        <span class="where"><button class="loc" data-file="${esc(e.file)}" data-line="${e.line}" data-end="${e.line_end}"
          aria-expanded="false">${esc(e.file)}:${e.line}</button>
        ${e.mono != null && tRef != null ? `<span class="t">${esc(fmtMs((e.mono - tRef) * 1000))}</span>` : ""}</span>
      </li>`).join("")}</ul>`;
  } else if (!m.missing.length) {
    html += `<p class="soft">${m.status === "SKIPPED" ? "Phiên này không đi qua bước này." : "Chưa xét bản tin này."}</p>`;
  }
  const det = Object.entries(m.details || {});
  html += `<details class="tech"><summary>Mã OAI</summary>
    <ul class="src">${m.src.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>
    ${m.branch_ref ? `<h6>Nhánh lỗi đã gặp</h6><ul class="src"><li>${esc(m.branch_ref)}</li></ul>` : ""}
    ${m.branches.length ? `<h6>Nhánh lỗi tool kiểm</h6><ul class="src">${m.branches.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>` : ""}
    ${det.length ? `<h6>Giá trị đọc từ log</h6><dl class="kv">${det.map(([k, v]) =>
      `<dt>${esc(k)}</dt><dd>${esc(typeof v === "object" ? JSON.stringify(v) : v)}</dd>`).join("")}</dl>` : ""}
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
    const hl = box.querySelector(".hl"), pre = box.querySelector("pre");
    // vị trí của dòng tô sáng so với khung pre (offsetTop tính từ phần tử định vị gần nhất, không phải pre)
    if (hl) pre.scrollTop += hl.getBoundingClientRect().top - pre.getBoundingClientRect().top - 40;
  } catch (e) {
    box.querySelector("pre").textContent = `Không đọc được log: ${e.message}`;
  }
}

// ---------------------------------------------------------------- tự cập nhật khi có run mới
function watch() {
  const w = $("watch"), t = $("watch-text");
  const es = new EventSource("/api/events");
  es.onopen = () => { w.className = "watch on"; t.textContent = "Cập nhật thời gian thực"; };
  es.onerror = () => { w.className = "watch off"; t.textContent = "Mất kết nối máy chủ, đang kết nối lại"; };
  es.addEventListener("runs", async () => {
    await loadRuns();
    if (state.runName) openRun(state.runName, state.sid, state.step, state.sel, true);
  });
}

// ---------------------------------------------------------------- đổi cỡ cửa sổ: vẽ lại hai sơ đồ theo bề rộng mới
// Xét riêng từng khung: qua điểm ngắt của .work (cột bằng chứng sang bên / xuống dưới) khung sơ đồ bản tin đổi hàng
// trăm px trong khi khung sơ đồ 21 bước gần như không đổi.
let lastW = 0, lastLadderW = 0, resizeQueued = false;
const resizer = new ResizeObserver(() => {
  if (resizeQueued) return;
  resizeQueued = true;
  requestAnimationFrame(() => {
    resizeQueued = false;
    const S = session();
    if (!S || $("session-view").hidden) return;
    // hẹp lại dù 1 px cũng vẽ lại (sơ đồ vẽ đúng bề rộng khung, không thì tràn); rộng ra từ 4 px mới vẽ lại
    const changed = (w, last) => w < last || w - last >= 4;
    if (changed($("route").clientWidth, lastW)) renderRoute(S);
    if (changed($("ladder").clientWidth, lastLadderW)) renderLadder(S, true);
  });
});
resizer.observe($("main"));
resizer.observe($("ladder"));

// ---------------------------------------------------------------- khởi động
(async function init() {
  await loadRuns();
  const h = readHash();
  if (h.v === "all") state.view = "all";
  const name = h.run && state.runs.some((r) => r.name === h.run) ? h.run : state.runs.find((r) => !r.error)?.name;
  if (name) await openRun(name, h.s, h.st, h.m);
  watch();
})();
