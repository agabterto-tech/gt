/* Bilhetador — SPA sem dependências externas. Todo conteúdo dinâmico é inserido via textContent (sem innerHTML). */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const state = { me: null, start: null, end: null, view: "painel" };
const fmtInt = new Intl.NumberFormat("pt-BR");
const fmtPct = new Intl.NumberFormat("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const fmtMonth = new Intl.DateTimeFormat("pt-BR", { month: "long", year: "numeric" });
const monthLabel = (ym) => fmtMonth.format(new Date(`${ym}-15T12:00:00`));
const fmtMoney = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });
const fmtDateTime = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short" });
const SVG_NS = "http://www.w3.org/2000/svg";
const ROLES = { admin: "Administrador", viewer: "Consulta" };

/* ---------- utilidades DOM ---------- */
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v; // via CSSOM: compatível com CSP sem 'unsafe-inline'
    else if (k === "checked" || k === "disabled") el[k] = Boolean(v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) el.append(c instanceof Node ? c : String(c));
  return el;
}
function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  for (const c of children.flat()) if (c != null) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return el;
}
const iso = (d) => d.toISOString().slice(0, 10);
const localIso = (d) => iso(new Date(d.getTime() - d.getTimezoneOffset() * 60000));
const money = (v) => fmtMoney.format(Number(v || 0));
const int = (v) => fmtInt.format(Number(v || 0));
const isAdmin = () => state.me?.role === "admin";

function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (err ? " err" : "");
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 4000);
}

/* ---------- API ---------- */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    credentials: "same-origin",
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (res.status === 401 && !path.includes("/auth/")) { showLogin(); throw new Error("Sessão expirada"); }
  if (!res.ok) {
    let msg = `Erro ${res.status}`;
    try { const j = await res.json(); msg = typeof j.detail === "string" ? j.detail : msg; } catch { /* sem corpo */ }
    throw new Error(msg);
  }
  return res.status === 204 ? null : res.json();
}
const qs = (extra = {}) => new URLSearchParams({ start: state.start, end: state.end, ...clean(extra) }).toString();
const clean = (o) => Object.fromEntries(Object.entries(o).filter(([, v]) => v !== "" && v != null));

/* ---------- autenticação ---------- */
function showLogin() { $("#shell").hidden = true; $("#login").hidden = false; $("#login-form input").focus(); }
async function boot() {
  try { state.me = await api("/api/v1/auth/me"); startApp(); } catch { showLogin(); }
}
$("#login-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  $("#login-error").textContent = "";
  try {
    state.me = await api("/api/v1/auth/login", { method: "POST", body: { username: f.get("username"), password: f.get("password") } });
    e.target.reset();
    startApp();
  } catch (err) { $("#login-error").textContent = err.message; }
});
$("#logout")?.addEventListener("click", async () => { await api("/api/v1/auth/logout", { method: "POST" }); state.me = null; showLogin(); });

function startApp() {
  $("#login").hidden = true;
  $("#shell").hidden = false;
  $("#me-name").textContent = state.me.display_name;
  $("#me-role").textContent = ROLES[state.me.role] || state.me.role;
  $("#me-avatar").textContent = state.me.display_name.split(/\s+/).map((p) => p[0]).slice(0, 2).join("").toUpperCase();
  document.querySelectorAll("[data-admin]").forEach((el) => (el.hidden = !isAdmin()));
  if (!state.start) setRange("month");
  route();
}

/* ---------- período ---------- */
function setRange(kind) {
  const now = new Date();
  let a = new Date(now), b = new Date(now);
  if (kind === "7d") a.setDate(now.getDate() - 6);
  if (kind === "month") a = new Date(now.getFullYear(), now.getMonth(), 1);
  if (kind === "prev") { a = new Date(now.getFullYear(), now.getMonth() - 1, 1); b = new Date(now.getFullYear(), now.getMonth(), 0); }
  state.start = localIso(a); state.end = localIso(b);
  $("#start").value = state.start; $("#end").value = state.end;
  document.querySelectorAll("[data-range]").forEach((x) => x.classList.toggle("active", x.dataset.range === kind));
}
document.querySelectorAll("[data-range]").forEach((b) => b.addEventListener("click", () => { setRange(b.dataset.range); render(); }));
["start", "end"].forEach((id) => $("#" + id).addEventListener("change", () => {
  state.start = $("#start").value; state.end = $("#end").value;
  document.querySelectorAll("[data-range]").forEach((x) => x.classList.remove("active"));
  render();
}));

/* ---------- roteamento ---------- */
const VIEWS = {
  painel: { title: "Painel de impressão", eyebrow: "Visão geral", period: true, render: viewDashboard },
  extrato: { title: "Extrato de impressões", eyebrow: "Trabalhos", period: true, render: viewJobs },
  relatorios: { title: "Relatórios", eyebrow: "Análise", period: true, render: viewReports },
  cotas: { title: "Cotas do mês", eyebrow: "Controle", period: false, render: viewQuotas },
  impressoras: { title: "Impressoras e tarifas", eyebrow: "Cadastros", period: false, render: viewPrinters },
  usuarios: { title: "Usuários", eyebrow: "Cadastros", period: false, render: viewUsers },
  setores: { title: "Setores e centros de custo", eyebrow: "Cadastros", period: false, render: viewDepartments },
  servidores: { title: "Servidores de impressão", eyebrow: "Coleta", period: false, render: viewServers },
  auditoria: { title: "Auditoria", eyebrow: "Segurança", period: false, render: viewAudit },
};
window.addEventListener("hashchange", route);
function route() {
  const name = location.hash.slice(1) || "painel";
  state.view = VIEWS[name] ? name : "painel";
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === state.view));
  render();
}
async function render() {
  if (!state.me) return;
  const v = VIEWS[state.view];
  $("#view-title").textContent = v.title;
  $("#view-eyebrow").textContent = v.eyebrow;
  $("#period").style.visibility = v.period ? "visible" : "hidden";
  const root = $("#view");
  root.replaceChildren(h("div", { class: "grid kpis" }, ...Array.from({ length: 4 }, () => h("div", { class: "skeleton" }))));
  try { root.replaceChildren(...[await v.render()].flat()); }
  catch (err) { root.replaceChildren(h("div", { class: "card empty" }, err.message)); }
}

/* ---------- componentes ---------- */
const card = (title, actions, ...body) => h("section", { class: "card" },
  h("div", { class: "card-head" }, h("h2", {}, title), actions || null), ...body);

function delta(cur, prev) {
  if (!prev) return h("span", { class: "delta flat" }, "sem base de comparação");
  const pct = ((cur - prev) / prev) * 100;
  const cls = Math.abs(pct) < 1 ? "flat" : pct > 0 ? "up" : "down";
  return h("span", { class: `delta ${cls}` }, `${pct > 0 ? "▲" : pct < 0 ? "▼" : "•"} ${fmtPct.format(Math.abs(pct))}% vs. período anterior`);
}
const kpi = (label, value, d, hero = false) => h("div", { class: "card kpi" + (hero ? " hero" : "") },
  h("div", { class: "label" }, label), h("div", { class: "value num" }, value), d);

function stackedBars(days) {
  const W = 760, H = 260, P = { l: 44, r: 8, t: 12, b: 28 };
  const max = Math.max(1, ...days.map((d) => d.pages));
  const step = (W - P.l - P.r) / days.length;
  const bw = Math.max(2, Math.min(26, step * 0.66));
  const y = (v) => H - P.b - (v / max) * (H - P.t - P.b);
  const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img",
    "aria-label": "Páginas por dia, PB e colorido" });
  for (let i = 0; i <= 4; i++) {
    const v = (max / 4) * i, yy = y(v);
    svg.append(s("line", { x1: P.l, x2: W - P.r, y1: yy, y2: yy, stroke: "#e3ebe8", "stroke-dasharray": i ? "3 4" : "" }),
      s("text", { x: P.l - 8, y: yy + 4, "text-anchor": "end" }, int(Math.round(v))));
  }
  const every = Math.ceil(days.length / 10);
  days.forEach((d, i) => {
    const x = P.l + i * step + (step - bw) / 2;
    const g = s("g", {}, s("title", {}, `${d.day.split("-").reverse().join("/")}: ${int(d.mono_pages)} PB, ${int(d.color_pages)} cor · ${money(d.cost)}`));
    g.append(s("rect", { x, y: y(d.mono_pages), width: bw, height: Math.max(0, H - P.b - y(d.mono_pages)), rx: 3, fill: "#00995d" }));
    if (d.color_pages) g.append(s("rect", { x, y: y(d.pages), width: bw, height: Math.max(0, y(d.mono_pages) - y(d.pages)), rx: 3, fill: "#b1d34b" }));
    svg.append(g);
    if (i % every === 0) svg.append(s("text", { x: x + bw / 2, y: H - 8, "text-anchor": "middle" }, d.day.slice(8) + "/" + d.day.slice(5, 7)));
  });
  return svg;
}

function donut(mono, color) {
  const total = mono + color || 1, R = 70, C = 2 * Math.PI * R, frac = color / total;
  return s("svg", { viewBox: "0 0 200 200", width: 200, height: 200, role: "img", "aria-label": "Proporção PB e cor" },
    s("circle", { cx: 100, cy: 100, r: R, fill: "none", stroke: "#00995d", "stroke-width": 26 }),
    s("circle", { cx: 100, cy: 100, r: R, fill: "none", stroke: "#b1d34b", "stroke-width": 26,
      "stroke-dasharray": `${frac * C} ${C}`, transform: "rotate(-90 100 100)", "stroke-linecap": frac ? "round" : "butt" }),
    s("text", { x: 100, y: 100, "text-anchor": "middle", class: "donut-center" }, `${fmtPct.format(frac * 100)}%`),
    s("text", { x: 100, y: 122, "text-anchor": "middle" }, "colorido"));
}

function rankList(rows, { sub, value = (r) => r.pages, fmt = (r) => `${int(r.pages)} pág · ${money(r.cost)}` } = {}) {
  if (!rows.length) return h("p", { class: "empty" }, "Sem impressões no período.");
  const max = Math.max(...rows.map(value), 1);
  return h("ol", { class: "rank" }, rows.map((r) => h("li", {},
    h("div", {}, h("div", { class: "name", title: r.name }, r.name), sub ? h("div", { class: "sub" }, sub(r) || "—") : null),
    h("div", { class: "num" }, fmt(r)),
    h("div", { class: "bar" }, h("span", { style: `width:${(100 * value(r)) / max}%` })))));
}

function table(cols, rows, empty = "Nenhum registro.") {
  if (!rows.length) return h("p", { class: "empty" }, empty);
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, cols.map((c) => h("th", { class: c.r ? "r" : "" }, c.t)))),
    h("tbody", {}, rows.map((row) => h("tr", {}, cols.map((c) => h("td", { class: [c.r ? "r num" : "", c.cls || ""].join(" ") }, c.v(row))))))));
}
const pill = (cls, text) => h("span", { class: `pill ${cls}` }, text);
const QUOTA_LABEL = { ok: "Dentro", alerta: "Atenção", excedida: "Excedida", sem_cota: "Sem cota" };
const DUPLEX = { OneSided: "Simplex", TwoSidedLongEdge: "Frente e verso", TwoSidedShortEdge: "Frente e verso (borda curta)" };
const PSTATUS = { Normal: "Normal", Offline: "Offline", Error: "Erro", PaperJam: "Papel atolado", PaperOut: "Sem papel", TonerLow: "Toner baixo", NoToner: "Sem toner", Paused: "Pausada" };
const download = (path) => { location.href = path; };

/* ---------- telas ---------- */
async function viewDashboard() {
  const d = await api(`/api/v1/dashboard?${qs()}`);
  const k = d.kpis, p = d.previous;
  return [
    h("div", { class: "grid kpis" },
      kpi("Páginas impressas", int(k.pages), delta(k.pages, p.pages), true),
      kpi("Custo estimado", money(k.cost), delta(Number(k.cost), Number(p.cost))),
      kpi("Trabalhos", int(k.jobs), delta(k.jobs, p.jobs)),
      kpi("Usuários ativos", int(k.active_users), h("span", { class: "delta flat" }, `${int(k.active_printers)} impressoras em uso`))),
    h("div", { class: "grid two" },
      card("Páginas por dia", h("div", { class: "legend" }, h("span", {}, h("i", { style: "background:#00995d" }), "PB"),
        h("span", {}, h("i", { style: "background:#b1d34b" }), "Colorido")), stackedBars(d.daily)),
      card("Composição", null, h("div", { class: "donut-wrap" }, donut(k.mono_pages, k.color_pages),
        h("div", { class: "legend" }, h("span", {}, h("i", { style: "background:#00995d" }), `${int(k.mono_pages)} PB`),
          h("span", {}, h("i", { style: "background:#b1d34b" }), `${int(k.color_pages)} cor`))))),
    h("div", { class: "grid three" },
      card("Top usuários", null, rankList(d.top_users, { sub: (r) => r.detail })),
      card("Top setores", null, rankList(d.top_departments, { sub: (r) => r.detail && `CC ${r.detail}` })),
      card("Top impressoras", null, rankList(d.top_printers, { sub: (r) => r.detail }))),
    card("Saúde da coleta", null, h("div", { class: "servers" }, d.servers.length ? d.servers.map((sv) => h("div", { class: "server" },
      h("span", { class: "dot" + (sv.online ? " on" : "") }),
      h("div", {}, h("strong", {}, sv.name), h("span", {}, `Agente ${sv.agent_version || "?"} · último contato ${sv.last_seen_at ? fmtDateTime.format(new Date(sv.last_seen_at)) : "nunca"}`)),
      pill(sv.online ? "online" : "offline", sv.online ? "Online" : "Sem contato"))) : h("p", { class: "empty" }, "Nenhum servidor cadastrado."))),
  ];
}

async function viewJobs() {
  const filters = { q: "", color: "", page: 1 };
  const body = h("div");
  const search = h("input", { type: "search", placeholder: "Usuário, impressora ou documento", "aria-label": "Buscar" });
  const color = h("select", { "aria-label": "Tipo" }, h("option", { value: "" }, "PB e cor"), h("option", { value: "false" }, "Somente PB"), h("option", { value: "true" }, "Somente cor"));
  let timer;
  search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { filters.q = search.value; filters.page = 1; load(); }, 300); });
  color.addEventListener("change", () => { filters.color = color.value; filters.page = 1; load(); });
  async function load() {
    const data = await api(`/api/v1/jobs?${qs({ q: filters.q, color: filters.color, page: filters.page, page_size: 50 })}`);
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    body.replaceChildren(table([
      { t: "Data/hora", v: (j) => fmtDateTime.format(new Date(j.printed_at)) },
      { t: "Usuário", v: (j) => h("div", {}, h("strong", {}, j.display_name || j.username), h("div", { class: "muted small" }, j.username)) },
      { t: "Setor", v: (j) => j.department || "—" },
      { t: "Impressora", v: (j) => h("div", {}, j.printer, h("div", { class: "muted small" }, j.server)) },
      { t: "Documento", cls: "doc", v: (j) => j.document || "—" },
      { t: "Págs × cóp.", r: true, v: (j) => `${j.pages} × ${j.copies}` },
      { t: "Total", r: true, v: (j) => int(j.total_pages) },
      { t: "Tipo", v: (j) => (j.color ? pill("cor", "Cor") : pill("neutral", "PB")) },
      { t: "Custo", r: true, v: (j) => money(j.cost) },
    ], data.items, "Nenhuma impressão encontrada no período."),
    h("div", { class: "pager" }, h("span", {}, `${int(data.total)} trabalhos · página ${data.page} de ${pages}`),
      h("div", { class: "toolbar" },
        h("button", { class: "btn sm", disabled: data.page <= 1, onclick: () => { filters.page--; load(); } }, "Anterior"),
        h("button", { class: "btn sm", disabled: data.page >= pages, onclick: () => { filters.page++; load(); } }, "Próxima"))));
  }
  await load();
  return card("Trabalhos impressos", h("div", { class: "toolbar" }, search, color,
    h("button", { class: "btn primary sm", onclick: () => download(`/api/v1/jobs/export?${qs({ q: filters.q, color: filters.color })}`) }, "Exportar CSV")), body);
}

async function viewReports() {
  const kinds = [["department", "Por setor / centro de custo"], ["user", "Por usuário"], ["printer", "Por impressora"], ["server", "Por servidor"]];
  const results = await Promise.all(kinds.map(([k]) => api(`/api/v1/reports/${k}?${qs()}`)));
  return kinds.map(([k, title], i) => card(title,
    h("button", { class: "btn sm", onclick: () => download(`/api/v1/reports/${k}?${qs({ fmt: "csv" })}`) }, "Exportar CSV"),
    table([
      { t: "Nome", v: (r) => r.name },
      { t: k === "printer" ? "Servidor" : k === "department" ? "Centro de custo" : "Detalhe", v: (r) => r.detail || "—" },
      { t: "Trabalhos", r: true, v: (r) => int(r.jobs) },
      { t: "Páginas", r: true, v: (r) => int(r.pages) },
      { t: "Cor", r: true, v: (r) => int(r.color_pages) },
      { t: "Custo", r: true, v: (r) => money(r.cost) },
    ], results[i].rows.slice(0, 50), "Sem impressões no período.")));
}

async function viewQuotas() {
  const q = await api("/api/v1/quotas");
  const quotaCol = (r) => (r.quota ? h("div", { style: "min-width:180px" }, h("div", { class: "small num" }, `${int(r.used)} de ${int(r.quota)} (${fmtPct.format(r.pct)}%)`),
    h("div", { class: `bar ${r.status}` }, h("span", { style: `width:${Math.min(100, r.pct)}%` }))) : h("span", { class: "muted" }, `${int(r.used)} páginas`));
  return [
    card(`Setores · ${monthLabel(q.month)}`, null, table([
      { t: "Setor", v: (r) => r.name }, { t: "Consumo", v: quotaCol }, { t: "Situação", v: (r) => pill(r.status, QUOTA_LABEL[r.status]) },
    ], q.departments)),
    card(`Usuários · ${monthLabel(q.month)}`, h("span", { class: "muted small" }, "Cotas são definidas em Usuários e Setores"), table([
      { t: "Usuário", v: (r) => h("div", {}, h("strong", {}, r.display_name || r.username), h("div", { class: "muted small" }, r.username)) },
      { t: "Consumo", v: quotaCol }, { t: "Situação", v: (r) => pill(r.status, QUOTA_LABEL[r.status]) },
    ], q.users.slice(0, 200), "Nenhum consumo no mês.")),
  ];
}

function numInput(value, onSave, { step = "1", placeholder = "" } = {}) {
  const input = h("input", { type: "number", min: "0", step, value: value ?? "", placeholder, disabled: !isAdmin() });
  input.addEventListener("change", async () => {
    try { await onSave(input.value === "" ? null : input.value); toast("Alteração salva."); }
    catch (err) { toast(err.message, true); }
  });
  return input;
}

async function viewPrinters() {
  const [printers, servers, defaults] = await Promise.all([api("/api/v1/printers"), api("/api/v1/servers"), api("/api/v1/pricing/defaults")]);
  const srv = Object.fromEntries(servers.map((x) => [x.id, x.name]));
  const patch = (id, body) => api(`/api/v1/printers/${id}`, { method: "PATCH", body });
  return card("Impressoras descobertas", h("span", { class: "muted small" }, `Tarifa padrão: ${money(defaults.cost_mono)} PB · ${money(defaults.cost_color)} cor (vazio = padrão)`),
    table([
      { t: "Impressora", v: (p) => h("div", {}, h("strong", {}, p.name), h("div", { class: "muted small" }, p.driver || "aguardando inventário")) },
      { t: "Servidor", v: (p) => h("div", {}, srv[p.server_id] || "—", h("div", { class: "muted small" }, p.share_name ? `\\\\${srv[p.server_id] || ""}\\${p.share_name}` : "")) },
      { t: "IP / porta", v: (p) => p.host_address || p.port_name || "—" },
      { t: "Local", v: (p) => p.location || "—" },
      { t: "Duplex padrão", v: (p) => DUPLEX[p.duplex_default] || p.duplex_default || "—" },
      { t: "Status", v: (p) => (p.status ? pill(p.status === "Normal" ? "online" : "alerta", PSTATUS[p.status] || p.status) : "—") },
      { t: "Colorida", v: (p) => { const c = h("input", { type: "checkbox", checked: p.is_color, disabled: !isAdmin() });
        c.addEventListener("change", () => patch(p.id, { is_color: c.checked }).then(() => toast("Alteração salva."), (e) => toast(e.message, true))); return c; } },
      { t: "R$/pág PB", v: (p) => numInput(p.cost_mono, (v) => patch(p.id, { cost_mono: v }), { step: "0.01", placeholder: defaults.cost_mono }) },
      { t: "R$/pág cor", v: (p) => numInput(p.cost_color, (v) => patch(p.id, { cost_color: v }), { step: "0.01", placeholder: defaults.cost_color }) },
    ], printers, "As impressoras aparecem automaticamente após a primeira impressão coletada."),
    h("p", { class: "muted small" }, "Novas tarifas valem para impressões futuras; o histórico mantém o custo da época."));
}

async function viewUsers() {
  const st = { q: "", page: 1 };
  const body = h("div");
  const depts = await api("/api/v1/departments");
  const dname = Object.fromEntries(depts.map((d) => [d.id, d.name]));
  const search = h("input", { type: "search", placeholder: "Buscar usuário", "aria-label": "Buscar usuário" });
  let timer;
  search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { st.q = search.value; st.page = 1; load(); }, 300); });
  async function load() {
    const data = await api(`/api/v1/users?${new URLSearchParams(clean({ q: st.q, page: st.page, page_size: 50 }))}`);
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    body.replaceChildren(table([
      { t: "Usuário", v: (u) => h("div", {}, h("strong", {}, u.display_name || u.username), h("div", { class: "muted small" }, u.username)) },
      { t: "E-mail", v: (u) => u.email || "—" },
      { t: "Setor", v: (u) => dname[u.department_id] || "—" },
      { t: "Centro de custo", v: (u) => u.cost_center || "—" },
      { t: "Origem", v: (u) => pill(u.source === "ad" ? "online" : "neutral", u.source === "ad" ? "AD" : "Automático") },
      { t: "Cota mensal (pág.)", v: (u) => numInput(u.monthly_page_quota, (v) => api(`/api/v1/users/${u.id}`, { method: "PATCH", body: { monthly_page_quota: v } }), { placeholder: "sem cota" }) },
    ], data.items),
    h("div", { class: "pager" }, h("span", {}, `${int(data.total)} usuários`), h("div", { class: "toolbar" },
      h("button", { class: "btn sm", disabled: st.page <= 1, onclick: () => { st.page--; load(); } }, "Anterior"),
      h("button", { class: "btn sm", disabled: st.page >= pages, onclick: () => { st.page++; load(); } }, "Próxima"))));
  }
  await load();
  const sync = isAdmin() ? h("button", { class: "btn primary sm", onclick: async (e) => {
    e.target.disabled = true;
    try { const r = await api("/api/v1/ad/sync", { method: "POST" }); toast(`AD sincronizado: ${r.created} novos, ${r.updated} atualizados, ${r.disabled} desativados.`); load(); }
    catch (err) { toast(err.message, true); } finally { e.target.disabled = false; }
  } }, "Sincronizar com AD") : null;
  return card("Usuários", h("div", { class: "toolbar" }, search, sync), body);
}

async function viewDepartments() {
  const depts = await api("/api/v1/departments");
  const patch = (d, body) => api(`/api/v1/departments/${d.id}`, { method: "PATCH", body: { name: d.name, ...body } });
  return card("Setores", null, table([
    { t: "Setor", v: (d) => h("strong", {}, d.name) },
    { t: "Centro de custo", v: (d) => d.cost_center || "—" },
    { t: "Cota mensal (pág.)", v: (d) => numInput(d.monthly_page_quota, (v) => patch(d, { monthly_page_quota: v }), { placeholder: "sem cota" }) },
  ], depts, "Os setores são importados do atributo Departamento do AD."));
}

async function viewServers() {
  const servers = await api("/api/v1/servers");
  const keyArea = h("div");
  const showKey = (r) => keyArea.replaceChildren(h("div", { class: "card", style: "box-shadow:none;border:1px solid var(--linha)" },
    h("p", {}, h("strong", {}, `Chave do agente para ${r.name}`), " · copie agora, ela não será exibida novamente."),
    h("div", { class: "keybox" }, r.api_key)));
  const form = isAdmin() ? h("form", { class: "toolbar", onsubmit: async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    try { const r = await api("/api/v1/servers", { method: "POST", body: { name: f.get("name"), description: f.get("description") || null } }); render(); setTimeout(() => showKey(r), 50); }
    catch (err) { toast(err.message, true); }
  } }, h("input", { name: "name", placeholder: "PRINTSRV01", required: true, pattern: "[A-Za-z0-9._\\-]+" }),
    h("input", { name: "description", placeholder: "Descrição" }), h("button", { class: "btn primary sm" }, "Cadastrar servidor")) : null;
  const root = card("Servidores com agente", form, table([
    { t: "Servidor", v: (x) => h("strong", {}, x.name) },
    { t: "Descrição", v: (x) => x.description || "—" },
    { t: "Agente", v: (x) => x.agent_version || "—" },
    { t: "Último contato", v: (x) => (x.last_seen_at ? fmtDateTime.format(new Date(x.last_seen_at)) : "nunca") },
    { t: "", v: (x) => (isAdmin() ? h("button", { class: "btn sm", onclick: async () => {
      try { showKey(await api(`/api/v1/servers/${x.id}/rotate-key`, { method: "POST" })); } catch (err) { toast(err.message, true); }
    } }, "Gerar nova chave") : null) },
  ], servers), keyArea);
  return root;
}

async function viewAudit() {
  const rows = await api("/api/v1/audit?limit=300");
  return card("Últimos eventos", null, table([
    { t: "Quando", v: (r) => fmtDateTime.format(new Date(r.at)) },
    { t: "Quem", v: (r) => r.actor }, { t: "Ação", v: (r) => r.action }, { t: "Detalhe", cls: "doc", v: (r) => r.detail || "" },
  ], rows));
}

boot();
