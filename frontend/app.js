/* 声阅智脑 · 三视角工作台前端逻辑 */

const state = {
  userToken: "",
  userInfo: null,
  staffToken: "",
  wsUser: null,
  wsStaff: null,
  album: { id: "ALBUM_004", title: "认知觉醒", chapterNo: 3, chapTitle: "第3集 元认知：人类的终极能力", cover: "cover-psych", char: "认" },
  playing: false,
  playTimer: null,
  playSeconds: 0,
  activeHandoffId: null,
  daHistory: [],
  attrLoaded: false,
  lastTraceRaw: null,
  showTraceRaw: false,
  sqlCache: [],
};

const ROLE_LABELS = {
  USER: "我",
  AI: "伴读 AI",
  HUMAN: "人工客服",
};

const REPLY_LABELS = {
  ANSWERER: "已核验回答",
  CLARIFY: "待确认信息",
  DECLINE: "安全拒答",
  REQUEST_HANDOFF: "已转人工",
};

/* ---------------- 通用 UI 工具 ---------------- */

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function showToast(msg, type = "") {
  const wrap = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = "toast " + type;
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => { el.remove(); }, 3200);
}

let modalCallback = null;
function openConfirmModal(title, body, onConfirm) {
  document.getElementById("modal-title").textContent = title;
  document.getElementById("modal-body").textContent = body;
  modalCallback = onConfirm;
  document.getElementById("confirm-modal").classList.add("show");
}
function closeModal() {
  document.getElementById("confirm-modal").classList.remove("show");
  modalCallback = null;
}
document.getElementById("modal-confirm-btn").addEventListener("click", async () => {
  const cb = modalCallback;
  closeModal();
  if (cb) await cb();
});

function formatMMSS(sec) {
  const m = String(Math.floor(sec / 60)).padStart(2, "0");
  const s = String(sec % 60).padStart(2, "0");
  return `${m}:${s}`;
}

/* ---------------- 导航切换 ---------------- */

function switchWorkspace(ws) {
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.ws === ws));
  document.querySelectorAll(".workspace").forEach((w) => w.classList.remove("active"));
  document.getElementById("ws-" + ws).classList.add("active");
  if (ws === "ops") {
    ensureStaffSession().then(() => {
      loadHandoffs();
      loadMonitor();
    });
  } else if (ws === "data" && !state.attrLoaded) {
    // 懒加载归因，不阻塞问数
  }
}

function switchOpsTab(tab) {
  document.querySelectorAll("[data-ops]").forEach((b) => b.classList.toggle("active", b.dataset.ops === tab));
  document.querySelectorAll(".ops-pane").forEach((p) => p.classList.remove("active"));
  document.getElementById("ops-" + tab).classList.add("active");
  if (tab === "monitor") loadMonitor();
  else loadHandoffs();
}

function switchDataTab(tab) {
  document.querySelectorAll("[data-data]").forEach((b) => b.classList.toggle("active", b.dataset.data === tab));
  document.querySelectorAll(".data-pane").forEach((p) => p.classList.remove("active"));
  document.getElementById("data-" + tab).classList.add("active");
  if (tab === "attr" && !state.attrLoaded) runAttribution();
}

/* ---------------- 登录与实时通道 ---------------- */

async function loginApi(username, password) {
  const res = await fetch("/proxy/audiobook/api/v1/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || "登录失败");
  return data;
}

async function switchCUser() {
  const [username, password] = document.getElementById("c-user-select").value.split(":");
  try {
    const data = await loginApi(username, password);
    state.userToken = data.access_token;
    state.userInfo = data.user;
    setServiceOnline(true);
    connectUserWS();
    await Promise.all([loadHistory(), refreshAccount()]);
  } catch (err) {
    setServiceOnline(false);
    showToast("连接后端失败：" + err.message, "err");
  }
}

async function ensureStaffSession() {
  if (state.staffToken) return;
  try {
    const data = await loginApi("staff1", "staff123");
    state.staffToken = data.access_token;
    document.getElementById("staff-badge").textContent = `人工客服：${data.user.nickname}`;
    connectStaffWS();
  } catch (err) {
    showToast("客服会话初始化失败：" + err.message, "err");
  }
}

function setServiceOnline(online) {
  const dot = document.getElementById("ws-status-dot");
  const txt = document.getElementById("ws-status-text");
  dot.classList.toggle("offline", !online);
  txt.textContent = online ? "全部服务运行正常" : "服务连接异常";
}

function connectUserWS() {
  if (state.wsUser) state.wsUser.close();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  state.wsUser = new WebSocket(`${proto}://${location.host}/ws/chat?token=${encodeURIComponent(state.userToken)}`);
  state.wsUser.onmessage = (evt) => {
    const payload = JSON.parse(evt.data);
    if (payload.event_type === "message.created") {
      setConvMode(payload.data.conversation_mode);
      appendChatMessage(payload.data.message);
    }
  };
}

function connectStaffWS() {
  if (state.wsStaff) state.wsStaff.close();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  state.wsStaff = new WebSocket(`${proto}://${location.host}/ws/staff?token=${encodeURIComponent(state.staffToken)}`);
  state.wsStaff.onmessage = () => {
    loadHandoffs();
    if (state.activeHandoffId) loadHandoffMessages(state.activeHandoffId);
  };
}

/* ---------------- Workspace 1: 听书伴读 ---------------- */

function selectBook(el) {
  document.querySelectorAll(".book-item").forEach((i) => i.classList.remove("active"));
  el.classList.add("active");
  state.album = {
    id: el.dataset.album,
    title: el.dataset.title,
    chapterNo: parseInt(el.dataset.chap, 10),
    chapTitle: el.dataset.chapTitle,
    cover: el.dataset.cover,
    char: el.dataset.char,
  };
  updatePlayerUI(0, 18);
}

function updatePlayerUI(sec, pct) {
  state.playSeconds = sec;
  const cover = document.getElementById("player-cover");
  cover.className = "book-cover " + state.album.cover;
  cover.style.width = "42px";
  cover.style.height = "50px";
  cover.textContent = state.album.char;
  document.getElementById("player-title").textContent = `《${state.album.title}》`;
  document.getElementById("player-chap").textContent = state.album.chapTitle;
  document.getElementById("player-ts").textContent = formatMMSS(sec);
  document.getElementById("player-bar").style.width = `${Math.min(100, pct)}%`;
  document.getElementById("chat-album-pill").textContent = `上下文：《${state.album.title}》第${state.album.chapterNo}集`;
}

function togglePlay() {
  state.playing = !state.playing;
  document.getElementById("play-btn").textContent = state.playing ? "❚❚" : "▶";
  if (state.playing) {
    state.playTimer = setInterval(() => {
      state.playSeconds += 1;
      document.getElementById("player-ts").textContent = formatMMSS(state.playSeconds);
      const pct = Math.min(100, (state.playSeconds / 900) * 100);
      document.getElementById("player-bar").style.width = `${pct}%`;
    }, 1000);
  } else if (state.playTimer) {
    clearInterval(state.playTimer);
    state.playTimer = null;
  }
}

function jumpPlayer(jump) {
  if (!jump) return;
  const target = document.querySelector(`.book-item[data-album="${jump.album_id}"]`);
  if (target) selectBook(target);
  const sec = Math.floor((jump.start_ms || 0) / 1000);
  updatePlayerUI(sec, Math.max(20, Math.min(92, (sec / 900) * 100)));
  const card = document.getElementById("player-card");
  card.classList.add("pulse");
  setTimeout(() => card.classList.remove("pulse"), 1400);
  showToast(`已定位到《${jump.book_title || state.album.title}》${formatMMSS(sec)}`, "ok");
}

async function refreshAccount() {
  if (!state.userToken) return;
  const hdr = { Authorization: "Bearer " + state.userToken };
  const [subRes, ordRes] = await Promise.all([
    fetch("/proxy/audiobook/api/v1/subscriptions/me", { headers: hdr }),
    fetch("/proxy/audiobook/api/v1/orders", { headers: hdr }),
  ]);
  const subData = await subRes.json();
  const ordData = await ordRes.json();
  const sub = subData.current;
  const orders = ordData.items || [];
  const card = document.getElementById("account-card");

  const renewBadge = sub
    ? (sub.auto_renew ? `<span class="badge warn">已开启自动续费</span>` : `<span class="badge ok">已关闭续费</span>`)
    : `<span class="badge neutral">无订阅</span>`;

  card.innerHTML = `
    <div class="kv-row"><span class="kv-label">当前等级</span><span class="kv-val">${sub ? escapeHtml(sub.vip_tier) : "免费用户"}</span></div>
    <div class="kv-row"><span class="kv-label">续费状态</span><span>${renewBadge}</span></div>
    <div class="kv-row"><span class="kv-label">月费 / 渠道</span><span class="kv-val">${sub ? `¥${sub.monthly_fee_yuan} · ${sub.pay_channel}` : "-"}</span></div>
    <div class="kv-row"><span class="kv-label">近期订单</span><span class="kv-val">${orders.length} 笔</span></div>
    ${orders.slice(0, 2).map((o) => `
      <div class="kv-row">
        <span class="kv-label" style="font-size:11px;">${escapeHtml(o.order_id)} ${escapeHtml(o.album_title || o.order_type)}</span>
        <span class="badge ${o.status === "paid" ? "primary" : o.status === "refunded" ? "neutral" : "warn"}" style="font-size:11px;">${escapeHtml(o.status_label)}</span>
      </div>
    `).join("")}
  `;
}

function setConvMode(mode) {
  const b = document.getElementById("conv-mode-badge");
  if (mode === "QUEUED") {
    b.className = "badge warn";
    b.textContent = "排队等待人工";
  } else if (mode === "HUMAN") {
    b.className = "badge ok";
    b.textContent = "人工接待中";
  } else {
    b.className = "badge primary";
    b.textContent = "AI 接待中";
  }
}

async function loadHistory() {
  if (!state.userToken) return;
  const res = await fetch("/api/v1/chat/history", { headers: { Authorization: "Bearer " + state.userToken } });
  const data = await res.json();
  setConvMode(data.conversation_mode);
  const box = document.getElementById("chat-messages");
  if (!(data.messages || []).length) {
    box.innerHTML = `
      <div class="empty-state">
        <div class="empty-state-icon">💬</div>
        <div class="empty-state-title">开始你的伴读或咨询</div>
        <div style="font-size:12px;">点击下方快捷提问，体验带音频时间戳的回答、个人听书统计或安全受控的续费/退款引导。</div>
      </div>`;
    return;
  }
  box.innerHTML = "";
  data.messages.forEach(appendChatMessage);
}

function appendChatMessage(m) {
  const box = document.getElementById("chat-messages");
  const empty = box.querySelector(".empty-state");
  if (empty) empty.remove();
  if (box.querySelector(`[data-mid="${m.message_id}"]`)) return;

  const row = document.createElement("div");
  row.dataset.mid = m.message_id;
  row.className = "msg-row " + m.role.toLowerCase();
  const c = m.content || {};

  let actionHtml = "";
  if (c.page_action) {
    const pa = c.page_action;
    if (pa.player_jump) {
      const pj = escapeHtml(JSON.stringify(pa.player_jump));
      actionHtml = `
        <div class="action-card jump">
          <div>
            <div class="action-card-title">定位收听原音频</div>
            <div class="action-card-text">${escapeHtml(pa.description || "")}</div>
          </div>
          <button class="btn primary sm" onclick='jumpPlayer(${pj})'>跳转播放</button>
        </div>`;
    } else if (pa.api_action) {
      const aa = escapeHtml(JSON.stringify(pa.api_action));
      actionHtml = `
        <div class="action-card">
          <div>
            <div class="action-card-title">${escapeHtml(pa.label)}</div>
            <div class="action-card-text">${escapeHtml(pa.description || "需要您手动确认后执行")}</div>
          </div>
          <button class="btn ok sm" onclick='promptApiAction(${aa}, "${escapeHtml(pa.label)}")'>前往确认</button>
        </div>`;
    }
  }

  let techHtml = "";
  if (m.role === "AI" && (c.skill_code || c.trace_id || c.coalesced_count > 1)) {
    const replyTag = REPLY_LABELS[c.reply_type] || c.reply_type || "";
    const coal = c.coalesced_count > 1 ? ` · 已合并 ${c.coalesced_count} 条连发` : "";
    techHtml = `
      <details class="meta-details">
        <summary>详情${replyTag ? " · " + escapeHtml(replyTag) : ""}${escapeHtml(coal)}</summary>
        <div class="meta-detail-box">
          技能域：${escapeHtml(c.skill_code || "-")}<br/>
          轨迹编号：${escapeHtml(c.trace_id || "-")}
        </div>
      </details>`;
  }

  row.innerHTML = `
    <div class="msg-meta"><span>${ROLE_LABELS[m.role] || m.role}</span></div>
    <div class="msg-bubble">${escapeHtml(c.text || "")}</div>
    ${actionHtml}
    ${techHtml}
  `;
  box.appendChild(row);
  box.scrollTop = box.scrollHeight;
}

function promptApiAction(apiAction, label) {
  openConfirmModal(
    `确认执行：${label}`,
    "为保障账户与资金安全，AI 助手只读不写。点击确认后将由您的账号直接向业务服务发起幂等请求。",
    async () => {
      const res = await fetch("/proxy/audiobook" + apiAction.path, {
        method: apiAction.method,
        headers: {
          Authorization: "Bearer " + state.userToken,
          "Content-Type": "application/json",
          "Idempotency-Key": "ui_" + Date.now(),
        },
        body: apiAction.path.includes("refund")
          ? JSON.stringify({ reason_type: "accidental_charge", reason_text: "用户通过伴读界面确认退款" })
          : null,
      });
      const data = await res.json();
      if (res.ok) {
        showToast(data.message || "操作已完成", "ok");
        await refreshAccount();
      } else {
        showToast(data.detail || "操作未能执行", "err");
      }
    }
  );
}

async function sendChatText(text) {
  if (!state.userToken) return;
  await fetch("/api/v1/chat/messages", {
    method: "POST",
    headers: { Authorization: "Bearer " + state.userToken, "Content-Type": "application/json" },
    body: JSON.stringify({
      message_id: "m_" + Date.now() + "_" + Math.random().toString(16).slice(2, 6),
      text,
      current_album_id: state.album.id,
      current_chapter_no: state.album.chapterNo,
    }),
  });
}

async function sendChat() {
  const inp = document.getElementById("chat-input");
  const text = inp.value.trim();
  if (!text) return;
  inp.value = "";
  await sendChatText(text);
}

async function sendQuick(text) {
  await sendChatText(text);
}

async function sendBurstDemo() {
  showToast("正在 150ms 内连发 2 条消息，稍后将自动合并为 1 次 AI 推理…");
  await sendChatText("我想查一下");
  await new Promise((r) => setTimeout(r, 150));
  await sendChatText("我的 VIP 自动续费状态");
}

/* ---------------- Workspace 2: 客服工作台 ---------------- */

async function loadHandoffs() {
  if (!state.staffToken) return;
  const res = await fetch("/api/v1/handoffs", { headers: { Authorization: "Bearer " + state.staffToken } });
  if (!res.ok) return;
  const data = await res.json();
  const list = document.getElementById("handoff-list");
  if (!(data.items || []).length) {
    list.innerHTML = `<div style="color:var(--muted);font-size:12px;padding:12px;">暂无人工工单</div>`;
    return;
  }
  const statusMap = { WAITING: ["待接入", "warn"], ACTIVE: ["服务中", "ok"], RESOLVED: ["已结束", "neutral"] };
  list.innerHTML = data.items.map((h) => {
    const [lbl, cls] = statusMap[h.status] || [h.status, "neutral"];
    const activeCls = state.activeHandoffId === h.id ? "active" : "";
    return `
      <div class="list-row ${activeCls}" onclick="openTicket('${h.id}')">
        <div class="list-row-top">
          <span class="list-row-title">${escapeHtml(h.user_id)}</span>
          <span class="badge ${cls}">${lbl}</span>
        </div>
        <div class="list-row-sub">${escapeHtml(h.summary)}</div>
        <div class="list-row-sub" style="margin-top:4px;font-size:11px;">情绪分 ${h.anger_score ?? "-"} · ${escapeHtml(h.id)}</div>
      </div>`;
  }).join("");
}

async function openTicket(hid) {
  state.activeHandoffId = hid;
  loadHandoffs();
  await loadHandoffMessages(hid);
}

async function loadHandoffMessages(hid) {
  const res = await fetch(`/api/v1/handoffs/${hid}/messages`, { headers: { Authorization: "Bearer " + state.staffToken } });
  if (!res.ok) return;
  const data = await res.json();
  const h = data.handoff;
  document.getElementById("ticket-detail-title").textContent = `${h.id} · ${h.user_id}`;

  const acts = document.getElementById("ticket-detail-actions");
  if (h.status === "WAITING") {
    acts.innerHTML = `<button class="btn ok sm" onclick="acceptTicket('${h.id}')">接单并开始服务</button>`;
    document.getElementById("staff-composer").style.display = "none";
  } else if (h.status === "ACTIVE") {
    acts.innerHTML = `<button class="btn secondary sm" onclick="resolveTicket('${h.id}')">结束服务并切回 AI</button>`;
    document.getElementById("staff-composer").style.display = "block";
  } else {
    acts.innerHTML = `<span class="badge neutral">已完结</span>`;
    document.getElementById("staff-composer").style.display = "none";
  }

  const box = document.getElementById("ticket-messages");
  box.innerHTML = (data.messages || []).map((m) => `
    <div class="msg-row ${m.role.toLowerCase()}" style="max-width:85%;">
      <div class="msg-meta">${ROLE_LABELS[m.role] || m.role}</div>
      <div class="msg-bubble">${escapeHtml((m.content || {}).text || "")}</div>
    </div>
  `).join("");
  box.scrollTop = box.scrollHeight;
}

async function acceptTicket(hid) {
  await fetch(`/api/v1/handoffs/${hid}/accept`, { method: "POST", headers: { Authorization: "Bearer " + state.staffToken } });
  showToast("已接入工单 " + hid, "ok");
  await openTicket(hid);
}

async function sendStaffReply() {
  const inp = document.getElementById("staff-reply-input");
  const text = inp.value.trim();
  if (!text || !state.activeHandoffId) return;
  inp.value = "";
  await fetch(`/api/v1/handoffs/${state.activeHandoffId}/messages`, {
    method: "POST",
    headers: { Authorization: "Bearer " + state.staffToken, "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  await loadHandoffMessages(state.activeHandoffId);
}

async function resolveTicket(hid) {
  await fetch(`/api/v1/handoffs/${hid}/resolve`, { method: "POST", headers: { Authorization: "Bearer " + state.staffToken } });
  showToast("工单已完结，会话已恢复 AI 接待", "ok");
  await openTicket(hid);
}

async function loadMonitor() {
  const [mRes, rRes] = await Promise.all([
    fetch("/proxy/ai/api/v1/admin/metrics"),
    fetch("/proxy/ai/api/v1/runs"),
  ]);
  const m = await mRes.json();
  const runs = (await rRes.json()).items || [];
  document.getElementById("kpi-runs").textContent = m.total_runs ?? 0;
  document.getElementById("kpi-handoff").textContent = m.handoff_runs ?? 0;
  document.getElementById("kpi-lat").textContent = `${m.avg_latency_ms ?? 0} ms`;
  document.getElementById("kpi-tok").textContent = (m.total_input_tokens || 0) + (m.total_output_tokens || 0);

  const list = document.getElementById("trace-list");
  if (!runs.length) {
    list.innerHTML = `<div style="color:var(--muted);font-size:12px;padding:12px;">暂无运行记录</div>`;
    return;
  }
  list.innerHTML = runs.map((r) => `
    <div class="list-row" onclick="viewTrace('${r.trace_id}', this)">
      <div class="list-row-top">
        <span class="list-row-title">${escapeHtml(r.skill_code || "-")}</span>
        <span class="badge ${r.state === "REQUEST_HANDOFF" ? "warn" : r.state === "DECLINE" ? "danger" : "primary"}">${escapeHtml(REPLY_LABELS[r.state] || r.state)}</span>
      </div>
      <div class="list-row-sub">${escapeHtml(r.trace_id)} · ${r.latency_ms} ms</div>
    </div>
  `).join("");
}

async function viewTrace(tid, rowEl) {
  document.querySelectorAll("#trace-list .list-row").forEach((r) => r.classList.remove("active"));
  if (rowEl) rowEl.classList.add("active");
  const d = await (await fetch("/proxy/ai/api/v1/runs/" + tid)).json();
  state.lastTraceRaw = d;
  state.showTraceRaw = false;
  document.getElementById("trace-detail-title").textContent = `轨迹详情 · ${tid}`;
  document.getElementById("toggle-raw-btn").style.display = "inline-flex";
  document.getElementById("toggle-raw-btn").textContent = "查看原始 JSON";
  renderTraceBody();
}

function toggleTraceRaw() {
  state.showTraceRaw = !state.showTraceRaw;
  document.getElementById("toggle-raw-btn").textContent = state.showTraceRaw ? "返回证据视图" : "查看原始 JSON";
  renderTraceBody();
}

function renderTraceBody() {
  const d = state.lastTraceRaw;
  if (!d) return;
  const body = document.getElementById("trace-detail-body");
  if (state.showTraceRaw) {
    body.innerHTML = `<pre class="code-block" style="margin-top:0;">${escapeHtml(JSON.stringify(d, null, 2))}</pre>`;
    return;
  }
  const calls = d.tool_calls || [];
  body.innerHTML = `
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px;">
      <span class="badge primary">技能：${escapeHtml(d.skill_code || "-")}</span>
      <span class="badge ok">结果：${escapeHtml(REPLY_LABELS[d.reply_type] || d.reply_type || "-")}</span>
      <span class="badge neutral">耗时：${d.latency_ms} ms</span>
      <span class="badge neutral">Token：${(d.input_tokens || 0) + (d.output_tokens || 0)}</span>
    </div>
    <div style="font-size:12px;font-weight:700;color:var(--text-secondary);margin-bottom:8px;">工具调用链（${calls.length} 次）</div>
    ${calls.length ? calls.map((c) => `
      <div class="timeline-item ${c.success ? "" : "fail"}">
        <div style="display:flex;justify-content:space-between;font-weight:600;margin-bottom:4px;">
          <span>${escapeHtml(c.tool_name)} <span class="badge neutral" style="font-size:10px;margin-left:4px;">${escapeHtml(c.tool_category)}</span></span>
          <span style="color:var(--muted);">${c.latency_ms} ms · ${c.success ? "成功" : "失败"}</span>
        </div>
        <div style="color:var(--muted);">参数：${escapeHtml(JSON.stringify(c.arguments))}</div>
      </div>
    `).join("") : `<div style="color:var(--muted);font-size:12px;">本轮为前置分诊直转人工或寒暄，未调用外部工具。</div>`}
  `;
}

/* ---------------- Workspace 3: 经营问数与联合归因 ---------------- */

function quickDA(q) {
  document.getElementById("da-question").value = q;
  runDataQuery();
}

function clearDataFeed() {
  state.daHistory = [];
  document.getElementById("analysis-feed").innerHTML = `
    <div class="empty-state">
      <div class="empty-state-icon">📈</div>
      <div class="empty-state-title">已开启新的分析会话</div>
      <div style="font-size:12px;">历史澄清上下文已清空，可以开始新的提问。</div>
    </div>`;
}

function copySqlByIndex(idx) {
  const text = state.sqlCache[idx] || "";
  navigator.clipboard.writeText(text).then(() => showToast("SQL 已复制到剪贴板", "ok"));
}

async function runDataQuery() {
  const inp = document.getElementById("da-question");
  const q = inp.value.trim();
  if (!q) return;
  inp.value = "";
  const role = document.getElementById("da-role").value;
  const dialect = document.getElementById("da-dialect").value;

  const res = await fetch("/proxy/data/api/v1/data/query", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      question: q,
      role,
      dialect,
      history: state.daHistory,
      user_id: "USER_10001",
      copyright_id: "CP_01",
    }),
  });
  const data = await res.json();
  document.getElementById("da-engine-badge").textContent = data.model_source || "本地引擎";

  const r = data.result || {};
  state.daHistory.push({ role: "user", content: q });
  state.daHistory.push({ role: "assistant", content: JSON.stringify(r) });

  const feed = document.getElementById("analysis-feed");
  const empty = feed.querySelector(".empty-state");
  if (empty) empty.remove();

  const card = document.createElement("div");
  let cls = "result-card";
  let badge = `<span class="badge ok">SQL · ${escapeHtml(dialect)}</span>`;
  let bodyHtml = "";

  if (r.action === "REJECT") {
    cls += " reject";
    badge = `<span class="badge danger">安全拦截 · ${escapeHtml(r.risk_type)}</span>`;
    bodyHtml = `<div style="color:var(--rose);font-size:14px;">${escapeHtml(r.reason)}</div>`;
  } else if (r.action === "CLARIFY") {
    cls += " clarify";
    badge = `<span class="badge warn">需要澄清</span>`;
    const confEntries = Object.entries(r.confirmed || {});
    bodyHtml = `
      <div style="font-size:14px;margin-bottom:10px;">${escapeHtml(r.question)}</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;font-size:12px;">
        ${confEntries.map(([k, v]) => `<span class="badge ok">已确认 ${escapeHtml(k)}: ${escapeHtml(v)}</span>`).join("")}
        ${(r.missing_or_ambiguous || []).map((m) => `<span class="badge warn">待补充: ${escapeHtml(m)}</span>`).join("")}
      </div>`;
  } else if (r.action === "SQL") {
    const sqlEsc = escapeHtml(r.sql || "");
    const sqlIdx = state.sqlCache.push(r.sql || "") - 1;
    const tableHtml = data.exec_error
      ? `<div style="color:var(--rose);">执行错误：${escapeHtml(data.exec_error)}</div>`
      : (data.rows && data.rows.length
        ? `<div class="table-wrap"><table><thead><tr>${data.columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("")}</tr></thead><tbody>${data.rows.map((row) => `<tr>${row.map((v) => `<td>${escapeHtml(v ?? "")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
        : `<div style="color:var(--muted);">查询执行成功，返回 0 行数据。</div>`);
    bodyHtml = `
      ${r.explanation ? `<div style="font-size:12px;color:var(--muted);margin-bottom:10px;">${escapeHtml(r.explanation)}</div>` : ""}
      ${tableHtml}
      <details class="sql-details">
        <summary>查看生成的 SQL 语句</summary>
        <pre class="code-block">${sqlEsc}</pre>
        <div class="code-toolbar"><button class="btn secondary sm" onclick="copySqlByIndex(${sqlIdx})">复制 SQL</button></div>
      </details>`;
  }

  card.className = cls;
  card.innerHTML = `<div class="result-card-q"><span>${escapeHtml(q)}</span>${badge}</div><div class="result-card-body">${bodyHtml}</div>`;
  feed.appendChild(card);
  feed.scrollTop = feed.scrollHeight;
}

async function runAttribution() {
  const res = await fetch("/proxy/data/api/v1/data/attribute", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topic: "2026年Q1 完播率、付费营收与客诉联合归因" }),
  });
  const data = await res.json();
  state.attrLoaded = true;
  const st = data.stages;
  const series = st.analyst.series || [];
  const maxPlays = Math.max(1, ...series.map((s) => s.plays));

  const insightClasses = ["danger", "warn", "ok"];
  document.getElementById("attr-body").innerHTML = `
    <div class="stepper">
      <div class="step-box"><div class="step-num">Step 1 · Planner</div><div class="step-name">指标拆解</div><div class="step-desc">${st.planner.length} 项分析子任务</div></div>
      <div class="step-box"><div class="step-num">Step 2 · Explorer</div><div class="step-name">跨表取数</div><div class="step-desc">扫描 ${st.explorer.tables_queried.length} 张表 · ${st.explorer.categories_covered} 大分类</div></div>
      <div class="step-box"><div class="step-num">Step 3 · Analyst</div><div class="step-name">归因定位</div><div class="step-desc">生成 ${st.analyst.findings.length} 条核心洞察</div></div>
      <div class="step-box"><div class="step-num">Step 4 · Reviewer</div><div class="step-name">${st.reviewer.passed ? "复核通过" : "待复核"}</div><div class="step-desc">${st.reviewer.checks.length} 项口径检查</div></div>
    </div>

    <div class="insights-grid">
      ${st.analyst.findings.map((f, i) => `<div class="insight-card ${insightClasses[i] || ""}">${escapeHtml(f)}</div>`).join("")}
    </div>

    <div class="card">
      <div class="card-title">各分类播放、完播、营收与客诉对比明细</div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>分类</th><th>播放量</th><th>有效完播率</th><th>5分钟弃听率</th><th>净实付营收</th><th>千播客诉率</th><th>情绪均值</th><th>知识库未命中</th></tr></thead>
          <tbody>
            ${series.map((s) => `
              <tr>
                <td><strong>${escapeHtml(s.category)}</strong></td>
                <td>
                  <div class="inline-bar-wrap">
                    <div class="inline-bar-track"><div class="inline-bar-fill" style="width:${Math.round(s.plays * 100 / maxPlays)}%;"></div></div>
                    <span>${s.plays}</span>
                  </div>
                </td>
                <td>${s.completion_pct}%</td>
                <td>${s.dropoff_pct}%</td>
                <td>¥${s.net_revenue}</td>
                <td>${s.complaint_per_1k}‰</td>
                <td>${s.avg_anger}</td>
                <td>${s.rag_missed}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="card-title">Reviewer 口径复核清单</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;">
        ${st.reviewer.checks.map((c) => `<span class="badge ok">✓ ${escapeHtml(c)}</span>`).join("")}
      </div>
    </div>
  `;
}

/* ---------------- 启动初始化 ---------------- */

window.addEventListener("load", () => {
  switchCUser();
});
