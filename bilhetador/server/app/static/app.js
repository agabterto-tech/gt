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
const ROLES = { admin: "Administrador", gestor: "Gestor de setor", operador: "Operador de impressão", consulta: "Consulta", personalizado: "Personalizado", viewer: "Consulta", usuario: "Colaborador" };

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
/* cor atual de um token do tema (gráficos SVG não leem var() em atributos) */
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const iso = (d) => d.toISOString().slice(0, 10);
const localIso = (d) => iso(new Date(d.getTime() - d.getTimezoneOffset() * 60000));
const money = (v) => fmtMoney.format(Number(v || 0));
const int = (v) => fmtInt.format(Number(v || 0));
const can = (p) => !!state.me?.permissions?.includes(p);
const isAdmin = () => can("gerir_acessos");

function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (err ? " err" : "");
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 4000);
}

/* ---------- API ---------- */
// Erros de validação (422) do FastAPI viram frases em português, com o nome do campo
const FIELD_LABEL = { username: "Login", password: "Senha", display_name: "Nome", email: "E-mail", name: "Nome", title: "Assunto",
  support_email: "E-mail", requester_email: "E-mail do solicitante", base_url: "Endereço", label: "Sede", portal_url: "Portal",
  quantity: "Quantidade", meter: "Contador", cc: "Cópia", cc_emails: "Cópia", host: "Servidor", port: "Porta", from_addr: "Remetente" };
function validationText(detail) {
  return detail.map((e) => {
    const field = [...(e.loc || [])].reverse().find((x) => typeof x === "string" && x !== "body");
    const label = FIELD_LABEL[field] || field || "Campo";
    const c = e.ctx || {};
    const why = {
      string_too_short: `precisa ter pelo menos ${c.min_length} caracteres`,
      string_too_long: `pode ter no máximo ${c.max_length} caracteres`,
      string_pattern_mismatch: field === "username" ? "só aceita letras sem acento, números, ponto, hífen, _ e @ (sem espaços)" : "está em formato inválido",
      missing: "é obrigatório",
      greater_than_equal: `deve ser no mínimo ${c.ge}`,
      less_than_equal: `deve ser no máximo ${c.le}`,
      int_parsing: "deve ser um número inteiro",
      literal_error: "tem um valor não aceito",
    }[e.type] || String(e.msg || "inválido").replace(/^Value error, /, "");
    return `${label}: ${why}.`;
  }).join(" ");
}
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
    try {
      const j = await res.json();
      if (typeof j.detail === "string") msg = j.detail;
      else if (Array.isArray(j.detail) && j.detail.length) msg = validationText(j.detail);
    } catch { /* sem corpo */ }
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
  // usuário comum da rede vê só o portal "Meu consumo"; a equipe vê o que as permissões liberam
  document.querySelectorAll("#nav > *").forEach((el) => {
    el.hidden = isPortal() ? el.dataset.view !== "meu"
      : el.dataset.view === "meu" || (!!el.dataset.perm && !el.dataset.perm.split(" ").some(can));
  });
  if (!state.start) setRange("month");
  route();
  if (!isPortal()) applyBrand();
  if (!isPortal()) { refreshBadge(); clearInterval(state.badgeTimer); state.badgeTimer = setInterval(refreshBadge, 120000); }
}
async function refreshBadge() {
  try {
    const a = await api("/api/v1/alerts");
    const b = $("#badge-alerts"), n = a.critical + a.warning;
    b.hidden = !n; b.textContent = n; b.style.background = a.critical ? "#d6103f" : "#e8710a";
  } catch { /* sem permissão ou offline */ }
  if (can("gerir_reembolsos")) {
    try { const r = await api("/api/v1/refunds?status=pendente"), b = $("#badge-refunds"); b.hidden = !r.length; b.textContent = r.length; }
    catch { /* offline */ }
  }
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


/* ---------- exportação ---------- */
const FORMATS = [["pdf", "PDF"], ["xlsx", "Excel (.xlsx)"], ["csv", "CSV"]];
function exportMenu(url, label = "Exportar") {
  const menu = h("details", { class: "export" }, h("summary", { class: "btn sm" }, label),
    h("div", { class: "export-menu" }, FORMATS.map(([f, l]) => h("button", { type: "button", onclick: () => { menu.open = false; download(url(f)); } }, l))));
  return menu;
}

/* ---------- detalhe de uma impressão ---------- */
async function jobDetail(id) {
  const j = await api(`/api/v1/jobs/${id}`);
  const dlg = h("dialog", { class: "modal wide" });
  const row = (label, value) => h("div", { class: "kv" }, h("span", {}, label), h("strong", {}, value ?? "—"));
  const go = (patch, view = "extrato") => { Object.assign(fs("jobs"), { department_id: "", group_id: "", server_id: "", printer_id: "", q: "", client_host: "", document: "", color: "", duplex: "", min_pages: "", max_pages: "" }, patch, { page: 1 }); dlg.close(); if (location.hash === `#${view}`) render(); else location.hash = `#${view}`; };
  const size = j.size_bytes ? `${fmtInt.format(Math.round(j.size_bytes / 1024))} KB` : null;
  dlg.append(h("div", { class: "modal-body" },
    h("div", { class: "job-head" }, h("div", {}, h("p", { class: "eyebrow" }, j.manual ? "Lançamento manual" : `Trabalho ${j.spool_job_id ?? ""}`),
      h("h2", {}, j.document || (can("ver_documentos") ? "Documento sem nome" : "Documento oculto"))),
      h("div", { class: "job-total" }, h("strong", {}, int(j.total_pages)), h("span", {}, "páginas"))),
    h("div", { class: "kv-grid" },
      row("Data e hora", fmtDateTime.format(new Date(j.printed_at))),
      row("Usuário", `${j.display_name || j.username} (${j.username})`),
      row("Setor", j.department),
      row("Impressora", j.printer), row("Local", j.printer_location), row("Servidor", j.server),
      row("Estação", j.client_host), row("Porta", j.port),
      row("Páginas × cópias", `${j.pages} × ${j.copies}`),
      row("Cor", j.color == null ? "Não informado" : j.color ? "Colorida" : "Preto e branco"),
      row("Frente e verso", j.duplex == null ? "Não informado" : j.duplex ? "Sim" : "Não"),
      row("Tamanho do arquivo", size),
      row("Custo por página", j.unit_cost != null ? money(j.unit_cost) : null), row("Custo total", money(j.cost)),
      row("Coletado em", fmtDateTime.format(new Date(j.ingested_at))),
      row("Registro no Windows", j.manual ? "—" : String(j.event_record_id))),
    h("div", { class: "toolbar job-actions" },
      h("a", { class: "btn sm", href: `#usuario/${j.user_id}`, onclick: () => dlg.close() }, "Abrir usuário"),
      h("button", { class: "btn sm", onclick: () => go({ q: j.username }) }, "Impressões deste usuário"),
      h("button", { class: "btn sm", onclick: () => go({ printer_id: String(j.printer_id) }) }, "Desta impressora"),
      j.client_host ? h("button", { class: "btn sm", onclick: () => go({ client_host: j.client_host }) }, "Desta estação") : null,
      can("gerir_reembolsos") && Number(j.cost) > 0 ? h("button", { class: "btn sm", onclick: () => { dlg.close(); refundModal(j); } }, "Reembolsar") : null,
      j.archive ? h("button", { class: "btn sm", title: `${j.archive.format_label} · guardada até ${fmtDate(j.archive.expires_at)}`, onclick: () => { dlg.close();
        archiveViewer({ ...j.archive, printed_at: j.printed_at, document: j.document, display_name: j.display_name, username: j.username,
          printer: j.printer, pages: j.total_pages }); } }, "Ver cópia") : null),
    h("div", { class: "modal-actions" }, h("button", { type: "button", class: "btn primary", onclick: () => dlg.close() }, "Fechar"))));
  dlg.addEventListener("close", () => dlg.remove());
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  document.body.append(dlg);
  dlg.showModal();
}
const openJob = (j) => jobDetail(j.id).catch((err) => toast(err.message, true));

function manualJobModal(printers, done) {
  openModal("Lançar impressão manual", [
    { name: "username", label: "Login do usuário", required: true, max: 128, placeholder: "nome.sobrenome", hint: "O usuário precisa estar cadastrado" },
    { name: "printer_id", label: "Impressora / copiadora", type: "select", options: printers.map((p) => [p.id, p.name]) },
    { name: "pages", label: "Páginas", type: "number", min: 1, step: 1, required: true },
    { name: "copies", label: "Cópias", type: "number", min: 1, step: 1, value: 1 },
    { name: "color", label: "Colorida", type: "checkbox" },
    { name: "duplex", label: "Frente e verso", type: "checkbox" },
    { name: "document", label: "Descrição", max: 255, placeholder: "Ex.: apostila do treinamento" },
    { name: "printed_at", label: "Data e hora", type: "datetime-local", hint: "Vazio = agora" },
  ], { submit: "Lançar", onSubmit: async (v) => {
    const body = { ...v, printer_id: Number(v.printer_id), copies: v.copies || 1, printed_at: v.printed_at ? new Date(v.printed_at).toISOString() : null };
    const r = await api("/api/v1/jobs/manual", { method: "POST", body });
    toast(`Lançado: ${int(r.total_pages)} páginas, ${money(r.cost)}.`); done();
  } });
}

/* ---------- filtros reutilizáveis ---------- */
const FS = {};                          // estado de filtros por tela (persiste durante a sessão)
const fs = (name) => (FS[name] ||= {});
let LK = null;                          // listas de apoio (impressoras, servidores, setores)
async function lookups() {
  if (!LK) {
    const [printers, servers, departments, groups] = await Promise.all([api("/api/v1/printers"), api("/api/v1/servers"),
      api("/api/v1/departments"), api("/api/v1/groups")]);
    LK = { printers, servers, departments, groups };
  }
  return LK;
}
const norm = (v) => String(v ?? "").toLowerCase();
const has = (hay, needle) => !needle || norm(hay).includes(norm(needle));
const opt = (all, list) => [["", all], ...list];

function fbar(defs, st, change) {
  const els = {};
  const badge = h("b", { class: "fcount", hidden: true });
  const count = () => defs.filter((d) => !d.sort && st[d.key] !== "" && st[d.key] != null && String(st[d.key]) !== String(d.def ?? "")).length;
  const sync = () => { const n = count(); badge.hidden = !n; badge.textContent = n; bar.classList.toggle("on", n > 0); };
  const fire = () => { st.page = 1; sync(); change(); };
  const fields = defs.map((d) => {
    let el;
    if (d.type === "select") {
      el = h("select", { "aria-label": d.label }, d.options.map(([v, l]) => h("option", { value: v, selected: String(v) === String(st[d.key] ?? d.def ?? "") }, l)));
      el.addEventListener("change", () => { st[d.key] = el.value; fire(); });
    } else {
      el = h("input", { type: d.type || "search", value: st[d.key] ?? "", placeholder: d.placeholder || "", min: d.min, step: d.step, inputmode: d.type === "number" ? "numeric" : null, "aria-label": d.label, autocomplete: "off" });
      let t;
      const go = () => { st[d.key] = el.value.trim(); fire(); };
      el.addEventListener("input", () => { clearTimeout(t); t = setTimeout(go, d.type === "date" ? 0 : 300); });
    }
    if (st[d.key] === undefined && d.def !== undefined) st[d.key] = d.def;
    els[d.key] = el;
    return h("label", { class: "f" + (d.wide ? " wide" : "") }, h("span", {}, d.label), el);
  });
  const toggle = h("button", { type: "button", class: "btn sm ftoggle", "aria-expanded": "false", onclick: () => {
    const open = bar.classList.toggle("open"); toggle.setAttribute("aria-expanded", String(open)); } }, "Filtros", badge);
  const clear = h("button", { type: "button", class: "btn sm fclear", onclick: () => {
    for (const d of defs) { st[d.key] = d.def ?? ""; els[d.key].value = d.def ?? ""; }
    fire(); } }, "Limpar filtros");
  const bar = h("div", { class: "fbar" }, h("div", { class: "fbar-top" }, toggle, clear), h("div", { class: "fgrid" }, fields));
  sync();
  return bar;
}

async function withFilters(defs, st, build) {
  const out = h("div", { class: "fresult" });
  let seq = 0;
  const load = async () => {
    const mine = ++seq;
    try { const nodes = await build(st); if (mine === seq) out.replaceChildren(...[nodes].flat()); }
    catch (err) { if (mine === seq) out.replaceChildren(h("div", { class: "card empty" }, err.message)); }
  };
  await load();
  return [fbar(defs, st, load), out];
}

const JF_KEYS = ["department_id", "group_id", "server_id", "printer_id", "color", "duplex", "min_pages", "max_pages", "document", "client_host"];
const jobParams = (st, extra = []) => Object.fromEntries([...JF_KEYS, ...extra].map((k) => [k, st[k]]));
const jobDefs = (lk, extra = []) => [
  ...extra,
  { key: "department_id", label: "Setor", type: "select", options: opt("Todos os setores", lk.departments.map((d) => [d.id, d.name])) },
  ...(lk.groups.length ? [{ key: "group_id", label: "Grupo", type: "select", options: opt("Todos os grupos", lk.groups.map((g) => [g.id, g.name])) }] : []),
  { key: "server_id", label: "Servidor", type: "select", options: opt("Todos os servidores", lk.servers.map((x) => [x.id, x.name])) },
  { key: "printer_id", label: "Impressora", type: "select", options: opt("Todas as impressoras", lk.printers.map((p) => [p.id, p.name])) },
  { key: "color", label: "Cor", type: "select", options: [["", "PB e cor"], ["false", "Somente PB"], ["true", "Somente cor"]] },
  { key: "duplex", label: "Frente e verso", type: "select", options: [["", "Qualquer"], ["true", "Frente e verso"], ["false", "Um lado"]] },
  { key: "min_pages", label: "Mín. de páginas", type: "number", min: 0, placeholder: "0" },
  { key: "max_pages", label: "Máx. de páginas", type: "number", min: 0, placeholder: "sem limite" },
  { key: "document", label: "Documento contém", placeholder: "nome do arquivo" },
  { key: "client_host", label: "Estação", placeholder: "WS0001" },
];

/* ---------- roteamento ---------- */
const VIEWS = {
  painel: { title: "Painel de impressão", eyebrow: "Visão geral", period: true, render: viewDashboard },
  extrato: { title: "Extrato de impressões", eyebrow: "Trabalhos", period: true, render: viewJobs },
  relatorios: { title: "Relatórios", eyebrow: "Análise", period: true, render: viewReports },
  cotas: { title: "Cotas do mês", eyebrow: "Controle", period: false, render: viewQuotas },
  impressoras: { title: "Impressoras e tarifas", eyebrow: "Cadastros", period: false, render: viewPrinters },
  usuarios: { title: "Usuários", eyebrow: "Cadastros", period: false, render: viewUsers },
  usuario: { title: "Usuário", eyebrow: "Cadastros", period: false, nav: "usuarios", render: viewUserDetail },
  insumos: { title: "Insumos", eyebrow: "Suprimentos", period: false, render: viewSupplies },
  alertas: { title: "Alertas", eyebrow: "Suprimentos", period: false, render: viewAlerts },
  chamados: { title: "Chamados ao fornecedor", eyebrow: "Suprimentos", period: false, render: viewTickets },
  setores: { title: "Setores e centros de custo", eyebrow: "Cadastros", period: false, render: viewDepartments },
  servidores: { title: "Servidores de impressão", eyebrow: "Coleta", period: false, render: viewServers },
  auditoria: { title: "Auditoria", eyebrow: "Segurança", period: false, render: viewAudit },
  acessos: { title: "Acessos e permissões", eyebrow: "Segurança", period: false, render: viewAccess },
  meu: { title: "Meu consumo", eyebrow: "Autoatendimento", period: false, render: viewMe },
  reembolsos: { title: "Pedidos de reembolso", eyebrow: "Controle", period: false, render: viewRefunds },
  grupos: { title: "Grupos de usuários", eyebrow: "Cadastros", period: false, render: viewGroups },
  agendados: { title: "Relatórios agendados", eyebrow: "Análise", period: false, render: viewSchedules },
  controle: { title: "Controle de impressão", eyebrow: "Controle", period: false, render: viewControl },
  identidade: { title: "Identidade dos relatórios", eyebrow: "Segurança", period: false, render: viewBranding },
  copias: { title: "Cópias das impressões", eyebrow: "Segurança", period: false, render: viewArchive },
};
const isPortal = () => state.me?.role === "usuario";
window.addEventListener("hashchange", route);
function route() {
  const home = isPortal() ? "meu" : can("ver_relatorios") ? "painel" : "insumos";
  const [name, param] = (location.hash.slice(1) || home).split("/");
  state.view = VIEWS[name] && (name === "meu") === isPortal() ? name : home;
  if (state.view !== name && location.hash) history.replaceState(null, "", `#${state.view}`);
  state.param = param;
  LK = null;
  clearInterval(state.timer);
  const active = VIEWS[state.view].nav || state.view;
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === active));
  document.querySelector("#shell").classList.remove("nav-open");
  render();
}
async function render() {
  if (!state.me) return;
  const v = VIEWS[state.view];
  $("#view-title").textContent = v.title;
  document.title = `${v.title} · Bilhetador`;
  $("#view-eyebrow").textContent = v.eyebrow;
  $("#period").hidden = !v.period;
  const root = $("#view");
  root.replaceChildren(h("div", { class: "grid kpis" }, ...Array.from({ length: 4 }, () => h("div", { class: "skeleton" }))));
  try { root.replaceChildren(...[await v.render()].flat()); }
  catch (err) { root.replaceChildren(h("div", { class: "card empty" }, err.message)); }
}

/* ---------- componentes ---------- */
const area = (el, name) => { el.classList.add(`a-${name}`); return el; }; // posição do cartão na grade do painel
const card = (title, actions, ...body) => h("section", { class: "card" },
  h("div", { class: "card-head" }, h("h2", {}, title), actions || null), ...body);

function delta(cur, prev) {
  if (!prev) return h("span", { class: "delta flat" }, "sem base de comparação");
  const pct = ((cur - prev) / prev) * 100;
  const cls = Math.abs(pct) < 1 ? "flat" : pct > 0 ? "up" : "down";
  return h("span", { class: `delta ${cls}` }, `${pct > 0 ? "▲" : pct < 0 ? "▼" : "•"} ${fmtPct.format(Math.abs(pct))}% vs. período anterior`);
}
/* ícone do indicador, escolhido pelo rótulo (só visual) */
const KPI_ICONS = [
  [/crític|sla/i, "M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z", "rosa"],
  [/atenção|urgente/i, "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 15h-2v-2h2v2zm0-4h-2V7h2v6z", "laranja"],
  [/custo|saldo/i, "M11.8 10.9c-2.3-.6-3-1.2-3-2.1 0-1.1 1-1.9 2.7-1.9 1.8 0 2.4.8 2.5 2.1h2.2c-.1-1.7-1.1-3.3-3.2-3.8V3h-3v2.2c-1.9.4-3.5 1.7-3.5 3.6 0 2.3 1.9 3.5 4.7 4.1 2.5.6 3 1.5 3 2.4 0 .7-.5 1.8-2.7 1.8-2.1 0-2.9-.9-3-2.1H5.3c.1 2.2 1.8 3.5 3.7 3.9V21h3v-2.2c1.9-.4 3.5-1.5 3.5-3.6 0-2.9-2.5-3.9-4.7-4.3z", "verde"],
  [/usuário|usuarios/i, "M16 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zm-8 0a3 3 0 1 0 0-6 3 3 0 0 0 0 6zm0 2c-2.7 0-7 1.3-7 4v2h14v-2c0-2.7-4.3-4-7-4zm8 0c-.3 0-.7 0-1.1.1 1.3.9 2.1 2.2 2.1 3.9v2h6v-2c0-2.7-4.3-4-7-4z", "verde"],
  [/cota/i, "M12 2a10 10 0 1 0 10 10h-10V2zm2 0v8h8a10 10 0 0 0-8-8z", "amarelo"],
  [/toner|estoque|insumo/i, "M12 2s-6 6.6-6 11a6 6 0 0 0 12 0c0-4.4-6-11-6-11z", "laranja"],
  [/impressora/i, "M18 3H6v4h12V3zm1 5H5a3 3 0 0 0-3 3v6h4v4h12v-4h4v-6a3 3 0 0 0-3-3zm-3 11H8v-5h8v5z", "verde"],
  [/trabalho|aberto/i, "M12 2 2 7l10 5 10-5-10-5zm-8.2 9L2 12l10 5 10-5-1.8-1L12 15l-8.2-4zm0 5L2 17l10 5 10-5-1.8-1L12 20l-8.2-4z", "verde"],
  [/disco|espaço/i, "M3 3h18v7H3V3zm0 11h18v7H3v-7zm3-8.5v2h2v-2H6zm0 11v2h2v-2H6z", "verde"],
  [/cópias guardadas/i, "M16 1H4a2 2 0 0 0-2 2v14h2V3h12V1zm3 4H8a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2zm0 16H8V7h11v14z", "verde"],
  [/tempo|média por dia/i, "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm.5 5v5.3l4.5 2.7-.8 1.2-5.2-3.2V7h1.5z", "verde"],
  [/reconhecid|resolvid/i, "M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4L9 16.2z", "verde"],
];
const DEFAULT_KPI_ICON = ["", "M6 2h9l5 5v15H6V2zm8 1.5V8h4.5L14 3.5zM8 12h8v1.6H8V12zm0 4h8v1.6H8V16z", "verde"];
function kpiIcon(label) {
  const [, path, tone] = KPI_ICONS.find(([re]) => re.test(label)) || DEFAULT_KPI_ICON;
  return h("span", { class: `kpi-ico t-${tone}`, "aria-hidden": "true" }, s("svg", { viewBox: "0 0 24 24" }, s("path", { d: path })));
}
const kpi = (label, value, d, hero = false) => h("div", { class: "card kpi" + (hero ? " hero" : "") },
  h("div", { class: "kpi-top" }, h("div", { class: "label" }, label), kpiIcon(label)),
  h("div", { class: "value num" }, value), d);

/* degradês reutilizados pelos gráficos (ids únicos por gráfico) */
let gradSeq = 0;
function gradient(svg, stops, { x2 = 0, y2 = 1 } = {}) {
  const id = `g${++gradSeq}`;
  svg.append(s("defs", {}, s("linearGradient", { id, x1: 0, y1: 0, x2, y2 },
    stops.map(([off, color, op = 1]) => s("stop", { offset: off, "stop-color": color, "stop-opacity": op })))));
  return `url(#${id})`;
}

function stackedBars(days) {
  const W = 760, H = 260, P = { l: 44, r: 8, t: 12, b: 28 };
  const max = Math.max(1, ...days.map((d) => d.pages));
  const step = (W - P.l - P.r) / days.length;
  const bw = Math.max(2, Math.min(26, step * 0.66));
  const y = (v) => H - P.b - (v / max) * (H - P.t - P.b);
  const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img",
    "aria-label": "Páginas por dia, PB e colorido" });
  const gMono = gradient(svg, [[0, cssVar("--verde")], [1, cssVar("--verde-escuro")]]);
  const gColor = gradient(svg, [[0, cssVar("--verde-claro")], [1, cssVar("--verde-claro")]]);
  for (let i = 0; i <= 4; i++) {
    const v = (max / 4) * i, yy = y(v);
    svg.append(s("line", { x1: P.l, x2: W - P.r, y1: yy, y2: yy, stroke: cssVar("--linha"), "stroke-dasharray": i ? "2 6" : "" }),
      s("text", { x: P.l - 8, y: yy + 4, "text-anchor": "end" }, int(Math.round(v))));
  }
  const every = Math.ceil(days.length / 10);
  days.forEach((d, i) => {
    const x = P.l + i * step + (step - bw) / 2;
    const g = s("g", { class: "bar-g" }, s("title", {}, `${d.day.split("-").reverse().join("/")}: ${int(d.mono_pages)} PB, ${int(d.color_pages)} cor · ${money(d.cost)}`));
    g.append(s("rect", { x, y: y(d.mono_pages), width: bw, height: Math.max(0, H - P.b - y(d.mono_pages)), rx: 4, fill: gMono }));
    if (d.color_pages) g.append(s("rect", { x, y: y(d.pages), width: bw, height: Math.max(0, y(d.mono_pages) - y(d.pages)), rx: 4, fill: gColor }));
    g.style.setProperty("--i", i); // atraso escalonado da animação de entrada (CSSOM, compatível com a CSP)
    svg.append(g);
    if (i % every === 0) svg.append(s("text", { x: x + bw / 2, y: H - 8, "text-anchor": "middle" }, d.day.slice(8) + "/" + d.day.slice(5, 7)));
  });
  return svg;
}

function donut(mono, color) {
  const total = mono + color || 1, R = 70, C = 2 * Math.PI * R, frac = color / total;
  const svg = s("svg", { viewBox: "0 0 200 200", width: 200, height: 200, role: "img", "aria-label": "Proporção PB e cor", class: "donut" });
  const gMono = gradient(svg, [[0, cssVar("--verde")], [1, cssVar("--verde-escuro")]], { x2: 1 });
  svg.append(
    s("circle", { cx: 100, cy: 100, r: R + 20, fill: "none", stroke: cssVar("--verde-suave"), "stroke-width": 1, "stroke-dasharray": "2 5" }),
    s("circle", { cx: 100, cy: 100, r: R, fill: "none", stroke: gMono, "stroke-width": 22 }),
    s("circle", { cx: 100, cy: 100, r: R, fill: "none", stroke: cssVar("--verde-claro"), "stroke-width": 22,
      "stroke-dasharray": `${frac * C} ${C}`, transform: "rotate(-90 100 100)", "stroke-linecap": frac ? "round" : "butt" }),
    s("text", { x: 100, y: 100, "text-anchor": "middle", class: "donut-center" }, `${fmtPct.format(frac * 100)}%`),
    s("text", { x: 100, y: 122, "text-anchor": "middle" }, "colorido"));
  return svg;
}

function rankList(rows, { sub, value = (r) => r.pages, fmt = (r) => `${int(r.pages)} pág · ${money(r.cost)}` } = {}) {
  if (!rows.length) return h("p", { class: "empty" }, "Sem impressões no período.");
  const max = Math.max(...rows.map(value), 1);
  return h("ol", { class: "rank" }, rows.map((r) => h("li", {},
    h("div", {}, h("div", { class: "name", title: r.name }, r.name), sub ? h("div", { class: "sub" }, sub(r) || "—") : null),
    h("div", { class: "num" }, fmt(r)),
    h("div", { class: "bar" }, h("span", { style: `width:${(100 * value(r)) / max}%` })))));
}

function table(cols, rows, empty = "Nenhum registro.", { onRow } = {}) {
  if (!rows.length) return h("p", { class: "empty" }, empty);
  const label = (c) => (typeof c.t === "string" ? c.t : "");
  const rowAttrs = (row) => (onRow ? { class: "clickable", tabindex: "0", title: "Ver detalhes",
    onclick: (e) => { if (!e.target.closest("a,button,input,select,label")) onRow(row); },
    onkeydown: (e) => { if (e.key === "Enter" && e.target === e.currentTarget) onRow(row); } } : {});
  return h("div", { class: "table-wrap" }, h("table", { class: "stack" + (onRow ? " rows-click" : "") },
    h("thead", {}, h("tr", {}, cols.map((c) => h("th", { class: c.r ? "r" : "" }, c.t)))),
    h("tbody", {}, rows.map((row) => h("tr", rowAttrs(row), cols.map((c) =>
      h("td", { class: [c.r ? "r num" : "", c.cls || ""].join(" "), "data-label": label(c) }, c.v(row))))))));
}
const pill = (cls, text) => h("span", { class: `pill ${cls}` }, text);
const QUOTA_LABEL = { ok: "Dentro", alerta: "Atenção", excedida: "Excedida", sem_cota: "Sem cota" };
const DUPLEX = { OneSided: "Simplex", TwoSidedLongEdge: "Frente e verso", TwoSidedShortEdge: "Frente e verso (borda curta)" };
const PSTATUS = { Normal: "Normal", Offline: "Offline", Error: "Erro", PaperJam: "Papel atolado", PaperOut: "Sem papel", TonerLow: "Toner baixo", NoToner: "Sem toner", Paused: "Pausada" };
const download = (path) => { location.href = path; };

function usageCell(used, quota) {
  if (!quota) return h("span", { class: "muted" }, `${int(used)} pág.`);
  const pct = (100 * used) / quota;
  const st = pct >= 100 ? "excedida" : pct >= 80 ? "alerta" : "ok";
  return h("div", { class: "usage" }, h("div", { class: "small num" }, `${int(used)} de ${int(quota)} (${fmtPct.format(pct)}%)`),
    h("div", { class: `bar ${st}` }, h("span", { style: `width:${Math.min(100, pct)}%` })));
}

function openModal(title, fields, { submit = "Salvar", onSubmit, danger = false, intro = null } = {}) {
  const err = h("p", { class: "form-error", role: "alert" });
  const inputs = {};
  const rows = fields.map((f) => {
    let input;
    if (f.type === "select") {
      input = h("select", { name: f.name }, f.options.map(([v, l]) => h("option", { value: v, selected: String(v) === String(f.value ?? "") }, l)));
    } else if (f.type === "textarea") {
      input = h("textarea", { name: f.name, rows: 3, maxlength: f.max }, f.value ?? "");
    } else if (f.type === "checkbox") {
      input = h("input", { type: "checkbox", name: f.name, checked: !!f.value });
    } else {
      input = h("input", { name: f.name, type: f.type || "text", value: f.value ?? "", required: f.required, placeholder: f.placeholder,
        maxlength: f.max, min: f.min, step: f.step, pattern: f.pattern, inputmode: f.inputmode, autocomplete: "off", disabled: f.disabled });
    }
    inputs[f.name] = input;
    if (f.type === "checkbox") return h("label", { class: "check" }, input, h("span", {}, f.label, f.hint ? h("small", { class: "hint" }, f.hint) : null));
    return h("label", {}, f.label, input, f.hint ? h("small", { class: "hint" }, f.hint) : null);
  });
  const dlg = h("dialog", { class: "modal" });
  const form = h("form", { class: "modal-body", onsubmit: async (e) => {
    e.preventDefault();
    const values = {};
    for (const f of fields) {
      const el = inputs[f.name];
      values[f.name] = f.type === "checkbox" ? el.checked : f.type === "number" ? (el.value === "" ? null : Number(el.value)) : (el.value.trim() || null);
      if (f.type === "select") values[f.name] = el.value === "" ? null : el.value;
    }
    const btn = form.querySelector("button.btn:not([type=button])");
    btn.disabled = true; err.textContent = "";
    try { await onSubmit(values); dlg.close(); }
    catch (er) { err.textContent = er.message; btn.disabled = false; }
  } },
  h("h2", {}, title), intro ? h("p", { class: "muted" }, intro) : null, ...rows, err,
  h("div", { class: "modal-actions" }, h("button", { type: "button", class: "btn", onclick: () => dlg.close() }, "Cancelar"),
    h("button", { class: `btn ${danger ? "danger" : "primary"}` }, submit)));
  dlg.append(form);
  dlg.addEventListener("close", () => dlg.remove());
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  document.body.append(dlg);
  dlg.showModal();
  const first = form.querySelector("input:not([type=checkbox]):not([disabled]), select, textarea");
  if (first) first.focus();
}
const confirmBox = (title, intro, submit, onYes, danger = false) => openModal(title, [], { submit, intro, danger, onSubmit: onYes });

const deptOptions = (depts, none = "Sem setor") => [["", none], ...depts.map((d) => [d.id, d.name])];

/* ---------- telas ---------- */
async function viewDashboard() {
  const lk = await lookups();
  const live = h("div", { class: "live" });
  const paint = async () => { try { live.replaceChildren(...liveBody(await api("/api/v1/status"))); } catch (err) { live.replaceChildren(h("div", { class: "card empty" }, err.message)); } };
  await paint();
  setTimeout(() => live.classList.add("settled"), 2500); // anima só a primeira pintura, não a cada 30 s
  state.timer = setInterval(() => { if (state.view === "painel" && !document.hidden) paint(); }, 30000);
  const rest = await withFilters(jobDefs(lk), fs("jobs"), dashboardBody);
  return [live, h("h2", { class: "section-title" }, "Análise do período"), ...rest];
}

function uptime(sec) {
  const d = Math.floor(sec / 86400), hh = Math.floor((sec % 86400) / 3600), mm = Math.floor((sec % 3600) / 60);
  return d ? `${d}d ${hh}h` : hh ? `${hh}h ${mm}min` : `${mm}min`;
}
const fmtNum1 = new Intl.NumberFormat("pt-BR", { maximumFractionDigits: 1 });
function lineChart(days) {
  const W = 760, H = 240, P = { l: 44, r: 12, t: 14, b: 28 };
  const max = Math.max(1, ...days.map((d) => d.pages));
  const x = (i) => P.l + (i * (W - P.l - P.r)) / Math.max(1, days.length - 1);
  const y = (v) => H - P.b - (v / max) * (H - P.t - P.b);
  const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Páginas por dia nos últimos 30 dias" });
  const gArea = gradient(svg, [[0, cssVar("--verde"), 0.28], [1, cssVar("--verde"), 0]]);
  const gLine = gradient(svg, [[0, cssVar("--verde-escuro")], [0.6, cssVar("--verde")], [1, cssVar("--verde-claro")]], { x2: 1, y2: 0 });
  for (let i = 0; i <= 4; i++) {
    const v = (max / 4) * i, yy = y(v);
    svg.append(s("line", { x1: P.l, x2: W - P.r, y1: yy, y2: yy, stroke: cssVar("--linha"), "stroke-dasharray": i ? "2 6" : "" }),
      s("text", { x: P.l - 8, y: yy + 4, "text-anchor": "end" }, int(Math.round(v))));
  }
  const pts = days.map((d, i) => `${x(i)},${y(d.pages)}`).join(" ");
  svg.append(s("polygon", { points: `${x(0)},${H - P.b} ${pts} ${x(days.length - 1)},${H - P.b}`, fill: gArea }),
    s("polyline", { class: "trace", pathLength: 1, points: pts, fill: "none", stroke: gLine, "stroke-width": 3, "stroke-linejoin": "round", "stroke-linecap": "round" }));
  days.forEach((d, i) => {
    svg.append(s("g", { class: "pt" }, s("title", {}, `${d.day.split("-").reverse().join("/")}: ${int(d.pages)} páginas · ${money(d.cost)}`),
      s("circle", { cx: x(i), cy: y(d.pages), r: 10, fill: "transparent" }),
      s("circle", { class: "pt-dot", cx: x(i), cy: y(d.pages), r: 3.5, fill: cssVar("--superficie"), stroke: cssVar("--verde"), "stroke-width": 2 })));
    if (i % 5 === 0 || i === days.length - 1) svg.append(s("text", { x: x(i), y: H - 8, "text-anchor": "middle" }, d.day.slice(8) + "/" + d.day.slice(5, 7)));
  });
  return svg;
}
/* comparação de hoje com a média dos dias com movimento nos últimos 30 dias (sem contar hoje) */
function todayVsAverage(last30, today) {
  const past = last30.slice(0, -1).map((d) => d.pages).filter((v) => v > 0);
  if (!past.length) return null;
  const avg = past.reduce((a, b) => a + b, 0) / past.length;
  const pct = ((today - avg) / avg) * 100;
  if (Math.abs(pct) < 3) return `No ritmo da média diária de ${int(Math.round(avg))} páginas.`;
  return `${fmtPct.format(Math.abs(pct))}% ${pct > 0 ? "acima" : "abaixo"} da média diária de ${int(Math.round(avg))} páginas.`;
}
function todayBand(d) {
  const st = d.status;
  const cell = (label, value, href, tone = "") => h("a", { class: `today-cell ${tone}`, href }, h("span", {}, label), h("strong", { class: "num" }, value));
  const alerts = st.errors + st.warnings;
  const now = new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
  return h("section", { class: "today", "aria-label": "Impressão hoje" },
    h("div", { class: "today-main" },
      h("p", { class: "today-when" }, `Hoje, até ${now}`),
      h("p", { class: "today-num" }, h("strong", { class: "num" }, int(st.pages_today)), h("span", {}, st.pages_today === 1 ? "página" : "páginas")),
      h("p", { class: "today-sub" }, `${int(st.jobs_today)} trabalhos de ${int(st.active_clients_today)} estações. `,
        todayVsAverage(d.last30, st.pages_today) || "")),
    h("div", { class: "today-cells" },
      cell("Servidores online", `${int(st.servers_online)} de ${int(st.servers)}`, "#servidores", st.servers_online < st.servers ? "bad" : ""),
      cell("Alertas abertos", alerts ? `${int(st.errors)} críticos, ${int(st.warnings)} de atenção` : "Nenhum", "#alertas",
        st.errors ? "bad" : st.warnings ? "warn" : ""),
      cell("Impressoras", int(st.printers), "#impressoras"),
      cell("Usuários ativos", int(st.users), "#usuarios")),
    h("p", { class: "today-foot" }, `Painel no ar há ${uptime(st.uptime_seconds)}. ${int(st.total_pages)} páginas registradas desde o início da coleta.`));
}
function liveBody(d) {
  const env = d.environment;
  const line = (icon, label, value, href) => h(href ? "a" : "div", { class: "sline", href }, h("i", { class: `ico i-${icon}` }), h("span", {}, label), h("strong", {}, value));
  const printers = [...d.printers].sort((a, b) => b.pages_today - a.pages_today);
  const pShown = printers.slice(0, 8);
  return [
    todayBand(d),
    h("div", { class: "bento live-bento" },
      area(card("Páginas por dia nos últimos 30 dias", null, lineChart(d.last30)), "chart"),
      Object.assign(card("Impacto ambiental", null, h("div", { class: "slist" },
        line("leaf", "Árvores", fmtNum1.format(env.trees)),
        line("co2", "CO₂ emitido", `${fmtNum1.format(env.co2_kg)} kg`),
        line("bulb", "Horas de lâmpada de 60 W", int(env.bulb_hours))),
        h("p", { class: "muted small", title: `${int(env.factors.sheets_per_tree)} folhas por árvore · ${env.factors.co2_g_per_sheet} g CO₂ e ${env.factors.wh_per_sheet} Wh por folha` },
          `Estimativa sobre ${int(env.sheets)} folhas${env.since ? ` desde ${new Date(env.since).toLocaleDateString("pt-BR")}` : ""}.`)), { className: "card env a-env" }),
      area(card("Impressoras mais usadas hoje", h("a", { class: "btn sm", href: "#impressoras" }, "Ver todas"), pShown.length ? h("div", { class: "plist" }, pShown.map((p) =>
        h("a", { class: "pline", href: "#extrato", onclick: () => Object.assign(fs("jobs"), { printer_id: String(p.id), page: 1 }) },
          h("span", { class: "pname" }, h("strong", {}, p.name), h("small", { class: "muted" }, [p.server, p.location].filter(Boolean).join(" · "))),
          h("span", { class: "pstat" }, h("i", { class: "dot" + (!p.status || p.status === "Normal" ? " on" : " bad") }), `${int(p.pages_today)} páginas`)))) : h("p", { class: "empty" }, "Nenhuma impressora.")), "printers"),
      area(card("Atividade em tempo real", h("span", { class: "live-tag", title: "Atualiza a cada 30 segundos" }, h("i", { "aria-hidden": "true" }), "Ao vivo"), d.activity.length ? h("div", { class: "feed" }, d.activity.map((j) =>
        h("button", { type: "button", class: "fitem", onclick: () => openJob(j) },
          h("span", { class: "ftime" }, new Date(j.printed_at).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" })),
          h("span", { class: "fbody" }, h("strong", {}, j.display_name || j.username), ` imprimiu ${int(j.total_pages)} pág. em `, h("strong", {}, j.printer),
            j.document ? h("small", { class: "muted" }, j.document) : null),
          j.color ? pill("cor", "Cor") : pill("neutral", "PB")))) : h("p", { class: "empty" }, "Nenhuma impressão desde ontem.")), "feed")),
  ];
}
async function dashboardBody(st) {
  const d = await api(`/api/v1/dashboard?${qs(jobParams(st))}`);
  const k = d.kpis, p = d.previous;
  return [
    h("div", { class: "grid kpis" },
      kpi("Páginas impressas", int(k.pages), delta(k.pages, p.pages), true),
      kpi("Custo estimado", money(k.cost), delta(Number(k.cost), Number(p.cost))),
      kpi("Trabalhos", int(k.jobs), delta(k.jobs, p.jobs)),
      kpi("Usuários ativos", int(k.active_users), h("span", { class: "delta flat" }, `${int(k.active_printers)} impressoras em uso`))),
    h("div", { class: "bento period-bento" },
      area(card("Páginas por dia", h("div", { class: "legend" }, h("span", {}, h("i", { style: "background:var(--verde)" }), "PB"),
        h("span", {}, h("i", { style: "background:var(--verde-claro)" }), "Colorido")), stackedBars(d.daily)), "bars"),
      area(card("Composição", null, h("div", { class: "donut-wrap" }, donut(k.mono_pages, k.color_pages),
        h("div", { class: "legend" }, h("span", {}, h("i", { style: "background:var(--verde)" }), `${int(k.mono_pages)} PB`),
          h("span", {}, h("i", { style: "background:var(--verde-claro)" }), `${int(k.color_pages)} cor`)))), "donut"),
      area(card("Saúde da coleta", null, h("div", { class: "servers" }, d.servers.length ? d.servers.map((sv) => h("div", { class: "server" },
      h("span", { class: "dot" + (sv.online ? " on" : "") }),
      h("div", {}, h("strong", {}, sv.name), h("span", {}, `Agente ${sv.agent_version || "?"} · último contato ${sv.last_seen_at ? fmtDateTime.format(new Date(sv.last_seen_at)) : "nunca"}`)),
      pill(sv.online ? "online" : "offline", sv.online ? "Online" : "Sem contato"))) : h("p", { class: "empty" }, "Nenhum servidor cadastrado."))), "servers")),
    h("div", { class: "grid three" },
      card("Top usuários", null, rankList(d.top_users, { sub: (r) => r.detail })),
      card("Top setores", null, rankList(d.top_departments, { sub: (r) => r.detail && `CC ${r.detail}` })),
      card("Top impressoras", null, rankList(d.top_printers, { sub: (r) => r.detail }))),
  ];
}

async function viewJobs() {
  const lk = await lookups();
  const st = fs("jobs");
  const defs = jobDefs(lk, [
    { key: "q", label: "Buscar", placeholder: "Usuário, impressora ou documento", wide: true },
    { key: "sort", label: "Ordenar por", type: "select", sort: true, def: "recent",
      options: [["recent", "Mais recentes"], ["oldest", "Mais antigas"], ["pages", "Mais páginas"], ["cost", "Maior custo"]] },
  ]);
  const params = (extra = {}) => ({ ...jobParams(st, ["q", "sort"]), ...extra });
  const build = async () => {
    st.page ||= 1;
    const data = await api(`/api/v1/jobs?${qs(params({ page: st.page, page_size: 50 }))}`);
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    return card("Trabalhos impressos", h("div", { class: "toolbar" },
      can("lancar_impressoes") ? h("button", { class: "btn primary sm", onclick: () => manualJobModal(lk.printers, reloadJobs) }, "Lançar impressão") : null,
      exportMenu((f) => `/api/v1/jobs/export?${qs(params({ fmt: f }))}`)),
      table([
        { t: "Data/hora", v: (j) => fmtDateTime.format(new Date(j.printed_at)) },
        { t: "Usuário", v: (j) => h("div", {}, h("strong", {}, j.display_name || j.username), h("div", { class: "muted small" }, [j.username, j.department].filter(Boolean).join(" · "))) },
        { t: "Impressora", v: (j) => h("div", {}, j.printer, h("div", { class: "muted small" }, j.server)) },
        { t: "Documento", cls: "doc", v: (j) => h("div", {}, j.document || "—", j.client_host ? h("div", { class: "muted small" }, `Estação ${j.client_host}`) : null) },
        { t: "Páginas", r: true, v: (j) => h("div", {}, h("strong", {}, int(j.total_pages)), h("div", { class: "muted small" }, `${j.pages} × ${j.copies} cópia(s)`)) },
        { t: "Tipo", v: (j) => h("div", {}, j.color ? pill("cor", "Cor") : pill("neutral", "PB"), j.duplex == null ? null : h("div", { class: "muted small" }, j.duplex ? "Frente e verso" : "Um lado")) },
        { t: "Custo", r: true, v: (j) => money(j.cost) },
      ], data.items, "Nenhuma impressão encontrada com esses filtros.", { onRow: openJob }),
      h("div", { class: "pager" }, h("span", {}, `${int(data.total)} trabalhos · página ${data.page} de ${pages}`),
        h("div", { class: "toolbar" },
          h("button", { class: "btn sm", disabled: data.page <= 1, onclick: () => { st.page--; reloadJobs(); } }, "Anterior"),
          h("button", { class: "btn sm", disabled: data.page >= pages, onclick: () => { st.page++; reloadJobs(); } }, "Próxima"))));
  };
  const reloadJobs = () => render();
  return withFilters(defs, st, build);
}

const REPORT_KINDS = [["department", "Por setor / centro de custo"], ["user", "Por usuário"], ["printer", "Por impressora"], ["server", "Por servidor"],
  ["client", "Por estação"], ["group", "Por grupo"], ["month", "Por mês"], ["day", "Por dia"]];
async function viewReports() {
  const lk = await lookups();
  return withFilters(jobDefs(lk, [
    { key: "rtype", label: "Relatório", type: "select", sort: true, options: [["", "Todos os relatórios"], ...REPORT_KINDS] },
    { key: "rq", label: "Buscar nas tabelas", placeholder: "Nome, setor ou servidor" },
  ]), fs("jobs"), reportsBody);
}
const reportDrill = (k) => ({
  user: (r) => { location.hash = `#usuario/${r.id}`; },
  department: (r) => r.id && goJobs({ department_id: String(r.id) }),
  printer: (r) => goJobs({ printer_id: String(r.id) }),
  server: (r) => goJobs({ server_id: String(r.id) }),
  group: (r) => goJobs({ group_id: String(r.id) }),
  client: (r) => goJobs({ client_host: r.name === "(sem estação)" ? "" : r.name }),
  day: (r) => { state.start = r.name; state.end = r.name; goJobs({}); },
  month: (r) => { const [y, m] = r.name.split("-").map(Number); state.start = `${r.name}-01`; state.end = localIso(new Date(y, m, 0)); goJobs({}); },
}[k]);
function goJobs(patch) {
  Object.assign(fs("jobs"), patch, { page: 1 });
  $("#start").value = state.start; $("#end").value = state.end;
  location.hash = "#extrato";
}
const reportName = (k, r) => (k === "day" ? r.name.split("-").reverse().join("/") : k === "month" ? monthLabel(r.name) : r.name);
/* Relatórios: gráficos comparativos (padrão) ou tabelas detalhadas com exportação */
const REPORT_MODES = [["graficos", "Gráficos comparativos"], ["tabelas", "Tabelas detalhadas"]];
async function reportsBody(st) {
  const mode = st.rmode === "tabelas" ? "tabelas" : "graficos";
  const bar = h("div", { class: "viz-modes" },
    h("div", { class: "seg", role: "group", "aria-label": "Forma de ver os relatórios" }, REPORT_MODES.map(([k, l]) =>
      h("button", { type: "button", "aria-pressed": String(k === mode), onclick: () => { if (st.rmode !== k) { st.rmode = k; render(); } } }, l))),
    h("button", { type: "button", class: "btn sm", onclick: () => window.print(), title: "Imprimir ou salvar em PDF pelo navegador" }, "Imprimir"));
  return [bar, ...[mode === "graficos" ? await analyticsBody(st) : await reportTables(st)].flat()];
}
async function reportTables(st) {
  const kinds = st.rtype ? REPORT_KINDS.filter(([k]) => k === st.rtype) : REPORT_KINDS;
  const results = await Promise.all(kinds.map(([k]) => api(`/api/v1/reports/${k}?${qs(jobParams(st))}`)));
  return kinds.map(([k, title], i) => {
    const flat = ["client", "day", "month"].includes(k);
    const rows = results[i].rows.filter((r) => has(`${reportName(k, r)} ${r.detail}`, st.rq));
    return card(`${title} (${int(rows.length)})`,
      exportMenu((f) => `/api/v1/reports/${k}?${qs({ ...jobParams(st), fmt: f })}`),
      table([
        { t: k === "day" ? "Dia" : k === "month" ? "Mês" : k === "client" ? "Estação" : "Nome", v: (r) => h("strong", {}, reportName(k, r)) },
        ...(flat ? [] : [{ t: k === "printer" ? "Servidor" : k === "department" ? "Centro de custo" : k === "user" ? "Nome completo" : "Descrição", v: (r) => r.detail || "—" }]),
        { t: "Trabalhos", r: true, v: (r) => int(r.jobs) },
        { t: "Páginas", r: true, v: (r) => int(r.pages) },
        { t: "Cor", r: true, v: (r) => int(r.color_pages) },
        { t: "Custo", r: true, v: (r) => money(r.cost) },
      ], st.rtype ? rows : rows.slice(0, 15), "Sem impressões no período e filtros escolhidos.", { onRow: reportDrill(k) }),
      !st.rtype && rows.length > 15 ? h("p", { class: "muted small" }, `Mostrando 15 de ${int(rows.length)}. Escolha este relatório no filtro "Relatório" para ver todos, ou exporte.`) : null);
  });
}

async function viewQuotas() {
  const q = await api("/api/v1/quotas");
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Nome ou login", wide: true },
    { key: "status", label: "Situação", type: "select", options: opt("Todas", Object.entries(QUOTA_LABEL)) },
    { key: "scope", label: "Mostrar", type: "select", options: [["", "Setores, grupos e usuários"], ["dept", "Somente setores"], ["group", "Somente grupos"], ["user", "Somente usuários"]] },
    { key: "min_pct", label: "Consumo mínimo (%)", type: "number", min: 0, placeholder: "0" },
  ];
  return withFilters(defs, fs("cotas"), (st) => quotasBody(q, st));
}
function quotasBody(q, st) {
  const ok = (r, name) => has(name, st.q) && (!st.status || r.status === st.status) && (st.min_pct === "" || st.min_pct == null || (r.pct ?? 0) >= Number(st.min_pct));
  const groups = (q.groups || []).filter((r) => ok(r, `${r.name}`));
  const depts = q.departments.filter((r) => ok(r, `${r.name}`)), users = q.users.filter((r) => ok(r, `${r.display_name} ${r.username}`));
  const quotaCol = (r) => (r.quota ? h("div", { style: "min-width:180px" }, h("div", { class: "small num" }, `${int(r.used)} de ${int(r.quota)} (${fmtPct.format(r.pct)}%)`),
    h("div", { class: `bar ${r.status}` }, h("span", { style: `width:${Math.min(100, r.pct)}%` }))) : h("span", { class: "muted" }, `${int(r.used)} páginas`));
  return [
    h("div", { class: "toolbar page-actions" }, exportMenu((f) => `/api/v1/quotas/export?fmt=${f}`, "Exportar cotas")),
    st.scope && st.scope !== "dept" ? null : card(`Setores · ${monthLabel(q.month)}`, null, table([
      { t: "Setor", v: (r) => r.name }, { t: "Consumo", v: quotaCol }, { t: "Situação", v: (r) => pill(r.status, QUOTA_LABEL[r.status]) },
    ], depts, "Nenhum setor com esses filtros.")),
    (st.scope && st.scope !== "group") || !q.groups?.length ? null : card(`Grupos · ${monthLabel(q.month)}`, h("a", { class: "small", href: "#grupos" }, "Gerenciar grupos"), table([
      { t: "Grupo", v: (r) => r.name }, { t: "Consumo", v: quotaCol }, { t: "Situação", v: (r) => pill(r.status, QUOTA_LABEL[r.status]) },
    ], groups, "Nenhum grupo com esses filtros.")),
    st.scope && st.scope !== "user" ? null : card(`Usuários · ${monthLabel(q.month)}`, h("span", { class: "muted small" }, "Cotas são definidas em Usuários e Setores"), table([
      { t: "Usuário", v: (r) => h("div", {}, h("strong", {}, r.display_name || r.username), h("div", { class: "muted small" }, r.username)) },
      { t: "Consumo", v: quotaCol }, { t: "Situação", v: (r) => pill(r.status, QUOTA_LABEL[r.status]) },
    ], users.slice(0, 200), "Nenhum usuário com esses filtros.")),
  ].filter(Boolean);
}

function numInput(value, onSave, { step = "1", placeholder = "" } = {}) {
  const input = h("input", { type: "number", min: "0", step, value: value ?? "", placeholder, disabled: !can("gerir_impressoras") });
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
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Nome, driver, IP, local ou compartilhamento", wide: true },
    { key: "server_id", label: "Servidor", type: "select", options: opt("Todos os servidores", servers.map((x) => [x.id, x.name])) },
    { key: "status", label: "Status", type: "select", options: opt("Todos", [...new Set(printers.map((p) => p.status).filter(Boolean))].map((v) => [v, PSTATUS[v] || v])) },
    { key: "color", label: "Colorida", type: "select", options: [["", "Todas"], ["1", "Somente coloridas"], ["0", "Somente PB"]] },
    { key: "shared", label: "Compartilhamento", type: "select", options: [["", "Todas"], ["1", "Compartilhadas"], ["0", "Não compartilhadas"]] },
    { key: "tariff", label: "Tarifa", type: "select", options: [["", "Todas"], ["custom", "Tarifa própria"], ["default", "Tarifa padrão"]] },
    { key: "active", label: "Situação", type: "select", def: "1", options: [["", "Ativas e inativas"], ["1", "Somente ativas"], ["0", "Somente inativas"]] },
  ];
  return withFilters(defs, fs("impressoras"), (st) => printersBody(printers.filter((p) =>
    has([p.name, p.driver, p.host_address, p.port_name, p.location, p.share_name, p.comment].join(" "), st.q)
    && (!st.server_id || p.server_id === Number(st.server_id)) && (!st.status || p.status === st.status)
    && (!st.color || p.is_color === (st.color === "1")) && (!st.shared || !!p.shared === (st.shared === "1"))
    && (!st.tariff || (st.tariff === "custom") === (p.cost_mono != null || p.cost_color != null))
    && (!st.active || p.active !== false === (st.active === "1"))), srv, defaults, patch, servers));
}
function printerCreateModal(servers) {
  openModal("Nova impressora", [
    { name: "name", label: "Nome", required: true, max: 255, placeholder: "COPIADORA-RH" },
    { name: "server_id", label: "Servidor", type: "select", options: [["", "Sem servidor (copiadora / lançamento manual)"], ...servers.filter((x) => x.name !== "MANUAL").map((x) => [x.id, x.name])] },
    { name: "location", label: "Local", max: 255 },
    { name: "is_color", label: "Colorida", type: "checkbox" },
    { name: "cost_mono", label: "R$/página PB", type: "number", min: 0, step: "0.0001", hint: "Vazio = tarifa padrão" },
    { name: "cost_color", label: "R$/página cor", type: "number", min: 0, step: "0.0001", hint: "Vazio = tarifa padrão" },
  ], { onSubmit: async (v) => {
    await api("/api/v1/printers", { method: "POST", body: { ...v, server_id: v.server_id ? Number(v.server_id) : null } });
    toast("Impressora cadastrada."); render();
  } });
}
function printersBody(printers, srv, defaults, patch, servers) {
  return card(`Impressoras (${int(printers.length)})`, h("div", { class: "toolbar" },
      h("span", { class: "muted small" }, `Tarifa padrão: ${money(defaults.cost_mono)} PB · ${money(defaults.cost_color)} cor`),
      can("gerir_impressoras") ? h("button", { class: "btn primary sm", onclick: () => printerCreateModal(servers) }, "Nova impressora") : null,
      exportMenu((f) => `/api/v1/printers/export?fmt=${f}`)),
    table([
      { t: "Impressora", v: (p) => h("div", {}, h("strong", {}, p.name), h("div", { class: "muted small" }, p.driver || "aguardando inventário"), p.location ? h("div", { class: "muted small" }, p.location) : null) },
      { t: "Servidor / rede", v: (p) => h("div", {}, srv[p.server_id] || "—", h("div", { class: "muted small" }, [p.host_address || p.port_name, p.share_name && `\\\\${srv[p.server_id] || ""}\\${p.share_name}`].filter(Boolean).join(" · ") || "—")) },
      { t: "Status", v: (p) => h("div", {}, p.status ? pill(p.status === "Normal" ? "online" : "alerta", PSTATUS[p.status] || p.status) : "—",
        p.control_mode && p.control_mode !== "off" ? h("a", { href: "#controle", class: "small" }, ` ${CTRL_MODE_LABEL[p.control_mode]}`) : null,
        h("div", { class: "muted small" }, DUPLEX[p.duplex_default] || p.duplex_default || "")) },
      { t: "Colorida", v: (p) => { const c = h("input", { type: "checkbox", checked: p.is_color, disabled: !can("gerir_impressoras") });
        c.addEventListener("change", () => patch(p.id, { is_color: c.checked }).then(() => toast("Alteração salva."), (e) => toast(e.message, true))); return c; } },
      { t: "R$/pág PB", v: (p) => numInput(p.cost_mono, (v) => patch(p.id, { cost_mono: v }), { step: "0.01", placeholder: defaults.cost_mono }) },
      { t: "R$/pág cor", v: (p) => numInput(p.cost_color, (v) => patch(p.id, { cost_color: v }), { step: "0.01", placeholder: defaults.cost_color }) },
    ], printers, "Nenhuma impressora com esses filtros. Elas aparecem automaticamente após a primeira impressão coletada.",
    { onRow: (p) => printerHealth(p.id).catch((e) => toast(e.message, true)) }),
    h("p", { class: "muted small" }, "Novas tarifas valem para impressões futuras; o histórico mantém o custo da época."));
}

const USER_FIELDS = (u, depts, creating) => [
  ...(creating ? [{ name: "username", label: "Login (usuário de rede)", required: true, max: 128, pattern: "[A-Za-z0-9._@\\-]+", hint: "Igual ao usuário do Windows (ex.: nome.sobrenome)" }] : []),
  { name: "display_name", label: "Nome completo", value: u?.display_name, max: 255 },
  { name: "email", label: "E-mail", type: "email", value: u?.email, max: 255 },
  { name: "department_id", label: "Setor", type: "select", value: u?.department_id, options: deptOptions(depts) },
  { name: "cost_center", label: "Centro de custo", value: u?.cost_center, max: 64 },
  { name: "id_number", label: "Matrícula / cartão", value: u?.id_number, max: 64 },
  { name: "monthly_page_quota", label: "Cota mensal (páginas)", type: "number", min: 0, step: 1, value: u?.monthly_page_quota, hint: "Vazio = sem cota individual" },
  { name: "notes", label: "Observações", type: "textarea", value: u?.notes, max: 512 },
  { name: "restricted", label: "Usuário restrito", type: "checkbox", value: u?.restricted, hint: "Marca quem só deve imprimir com saldo (bloqueio em tempo real na fase 2)" },
  { name: "active", label: "Ativo", type: "checkbox", value: u ? u.active : true },
];
const userBody = (v) => ({ ...v, department_id: v.department_id == null ? null : Number(v.department_id) });

function userModal(u, depts, done) {
  const creating = !u;
  openModal(creating ? "Novo usuário" : `Editar ${u.display_name || u.username}`, USER_FIELDS(u, depts, creating), {
    submit: creating ? "Criar usuário" : "Salvar",
    onSubmit: async (v) => {
      if (creating) await api("/api/v1/users", { method: "POST", body: userBody(v) });
      else await api(`/api/v1/users/${u.id}`, { method: "PATCH", body: userBody(v) });
      toast(creating ? "Usuário criado." : "Usuário atualizado.");
      done();
    },
  });
}

function importModal(done) {
  const fileInput = h("input", { type: "file", accept: ".csv,text/csv" });
  openModal("Importar usuários (CSV)", [
    { name: "csv", label: "Conteúdo CSV", type: "textarea", max: 5000000, hint: "Cole aqui ou escolha um arquivo abaixo. Colunas: usuario, nome, email, setor, centro_custo, cota, credito (separador ; ou ,)" },
    { name: "update_existing", label: "Atualizar usuários que já existem", type: "checkbox", value: true },
  ], { submit: "Importar", onSubmit: async (v) => {
    if (!v.csv) throw new Error("Cole o conteúdo ou escolha um arquivo CSV.");
    const r = await api("/api/v1/users/import", { method: "POST", body: { csv: v.csv, update_existing: v.update_existing } });
    toast(`${r.created} criados, ${r.updated} atualizados${r.errors.length ? `, ${r.errors.length} com erro (${r.errors[0]})` : ""}.`, r.errors.length > 0);
    done();
  } });
  const dlg = document.querySelector("dialog.modal");
  const area = dlg.querySelector("textarea");
  fileInput.addEventListener("change", async () => { if (fileInput.files[0]) area.value = await fileInput.files[0].text(); });
  area.after(fileInput);
}

const BULK_ACTIONS = [
  ["set_quota", "Definir cota mensal"], ["clear_quota", "Remover cota"], ["set_department", "Mudar de setor"],
  ["add_credit", "Lançar crédito / débito"], ["activate", "Ativar"], ["deactivate", "Desativar"],
  ["set_restricted", "Marcar como restrito"], ["clear_restricted", "Remover restrição"],
  ["add_to_group", "Adicionar a um grupo"], ["remove_from_group", "Remover de um grupo"],
];

async function viewUsers() {
  const [depts, groups] = await Promise.all([api("/api/v1/departments"), api("/api/v1/groups")]);
  const st = Object.assign(fs("usuarios"), { page: 1 });
  st.sort ||= "username";
  const selected = new Set();
  const body = h("div");
  const bulkCount = h("strong");
  const bulkSelect = h("select", { "aria-label": "Ação em lote" }, BULK_ACTIONS.filter(([v]) => !v.includes("group") || (can("gerir_grupos") && groups.length)).map(([v, l]) => h("option", { value: v }, l)));
  const bulkBar = h("div", { class: "bulkbar", hidden: true }, bulkCount, bulkSelect,
    h("button", { class: "btn primary sm", onclick: () => runBulk() }, "Aplicar"),
    h("button", { class: "btn sm", onclick: () => { selected.clear(); load(); } }, "Limpar seleção"));
  const syncBar = () => { bulkBar.hidden = selected.size === 0; bulkCount.textContent = `${int(selected.size)} selecionado(s)`; };
  const params = (extra = {}) => new URLSearchParams(clean({ ...st, ...extra }));

  const userDefs = [
    { key: "q", label: "Buscar", placeholder: "Nome, login, e-mail ou matrícula", wide: true },
    { key: "department_id", label: "Setor", type: "select", options: [["", "Todos os setores"], ["0", "Sem setor"], ...depts.map((d) => [d.id, d.name])] },
    ...(groups.length ? [{ key: "group_id", label: "Grupo", type: "select", options: opt("Todos os grupos", groups.map((g) => [g.id, g.name])) }] : []),
    { key: "active", label: "Situação", type: "select", options: [["", "Ativos e inativos"], ["true", "Somente ativos"], ["false", "Somente inativos"]] },
    { key: "quota", label: "Cota", type: "select", options: [["", "Com ou sem cota"], ["with", "Com cota"], ["without", "Sem cota"], ["nearing", "Perto da cota (80%+)"], ["exceeded", "Cota excedida"]] },
    { key: "restricted", label: "Restrição", type: "select", options: [["", "Todos"], ["true", "Restritos"], ["false", "Não restritos"]] },
    { key: "source", label: "Origem", type: "select", options: [["", "Todas"], ["ad", "Active Directory"], ["manual", "Manual"], ["auto", "Criado pela coleta"]] },
    { key: "min_pages", label: "Mín. de págs. no mês", type: "number", min: 0, placeholder: "0" },
    { key: "max_pages", label: "Máx. de págs. no mês", type: "number", min: 0, placeholder: "sem limite" },
    { key: "sort", label: "Ordenar por", type: "select", sort: true, options: [["username", "Login"], ["name", "Nome"], ["pages", "Mais páginas"], ["cost", "Maior custo"]] },
  ];
  const filterBarUsers = fbar(userDefs, st, () => load());

  async function runBulk() {
    const action = bulkSelect.value, ids = [...selected];
    const send = (value, comment) => api("/api/v1/users/bulk", { method: "POST", body: { ids, action, value: value == null ? null : String(value), comment } })
      .then((r) => { toast(`${r.affected} usuário(s) atualizado(s).`); selected.clear(); load(); });
    const label = BULK_ACTIONS.find(([v]) => v === action)[1];
    if (action === "set_quota") openModal(label, [{ name: "v", label: "Cota mensal (páginas)", type: "number", min: 0, step: 1, required: true }], { onSubmit: (v) => send(v.v) });
    else if (action === "set_department") openModal(label, [{ name: "v", label: "Setor", type: "select", options: deptOptions(depts).slice(1) }], { onSubmit: (v) => send(v.v) });
    else if (action.endsWith("_group")) openModal(label, [{ name: "v", label: "Grupo", type: "select", options: groups.map((g) => [g.id, g.name]) }], { onSubmit: (v) => send(v.v) });
    else if (action === "add_credit") openModal(label, [
      { name: "v", label: "Valor (R$)", type: "number", step: 0.01, required: true, hint: "Use valor negativo para debitar" },
      { name: "c", label: "Motivo", max: 255 }], { onSubmit: (v) => send(v.v, v.c) });
    else confirmBox(label, `Aplicar a ${int(ids.length)} usuário(s)?`, "Confirmar", () => send(null));
  }

  async function selectAllFiltered(total) {
    for (let p = 1; p <= Math.ceil(total / 500); p++) (await api(`/api/v1/users?${params({ page: p, page_size: 500 })}`)).items.forEach((u) => selected.add(u.id));
    load();
  }

  async function load() {
    const data = await api(`/api/v1/users?${params({ page_size: 50 })}`);
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    const allOnPage = data.items.length > 0 && data.items.every((u) => selected.has(u.id));
    const check = (checked, onChange) => { const c = h("input", { type: "checkbox", checked, "aria-label": "Selecionar" }); c.addEventListener("change", () => onChange(c.checked)); return c; };
    body.replaceChildren(table([
      { t: check(allOnPage, (on) => { data.items.forEach((u) => (on ? selected.add(u.id) : selected.delete(u.id))); load(); }), cls: "sel", v: (u) => check(selected.has(u.id), (on) => { on ? selected.add(u.id) : selected.delete(u.id); syncBar(); }) },
      { t: "Usuário", v: (u) => h("div", {}, h("a", { class: "ulink", href: `#usuario/${u.id}` }, u.display_name || u.username),
        h("div", { class: "muted small" }, u.username, !u.active ? pill("neutral", "Inativo") : null, u.restricted ? pill("alerta", "Restrito") : null)) },
      { t: "Setor", v: (u) => u.department || "—" },
      { t: "Uso no mês", v: (u) => usageCell(u.month_pages, u.monthly_page_quota) },
      { t: "Custo", r: true, v: (u) => money(u.month_cost) },
      { t: "Saldo", r: true, v: (u) => (u.balance == null ? h("span", { class: "muted" }, "—") : h("span", { class: Number(u.balance) < 0 ? "neg" : "" }, money(u.balance))) },
      { t: "", cls: "actions", v: (u) => (can("gerir_usuarios") ? h("button", { class: "btn sm", onclick: () => userModal(u, depts, load) }, "Editar") : null) },
    ], data.items, "Nenhum usuário encontrado."),
    h("div", { class: "pager" }, h("span", {}, `${int(data.total)} usuários · página ${data.page} de ${pages}`,
      can("gerir_usuarios") && data.total > data.items.length && selected.size < data.total
        ? h("button", { class: "linkbtn", onclick: () => selectAllFiltered(data.total) }, `Selecionar os ${int(data.total)} do filtro`) : null),
    h("div", { class: "toolbar" },
      h("button", { class: "btn sm", disabled: st.page <= 1, onclick: () => { st.page--; load(); } }, "Anterior"),
      h("button", { class: "btn sm", disabled: st.page >= pages, onclick: () => { st.page++; load(); } }, "Próxima"))));
    syncBar();
  }
  await load();

  const adminButtons = can("gerir_usuarios") ? [
    h("button", { class: "btn primary sm", onclick: () => userModal(null, depts, load) }, "Novo usuário"),
    h("button", { class: "btn sm", onclick: () => importModal(load) }, "Importar CSV"),
    h("button", { class: "btn sm", onclick: async (e) => {
      e.target.disabled = true;
      try { const r = await api("/api/v1/ad/sync", { method: "POST" }); toast(`AD sincronizado: ${r.created} novos, ${r.updated} atualizados, ${r.disabled} desativados.`); load(); }
      catch (err) { toast(err.message, true); } finally { e.target.disabled = false; }
    } }, "Sincronizar AD"),
  ] : [];
  return [
    card("Usuários", h("div", { class: "toolbar" }, ...adminButtons,
      exportMenu((f) => `/api/v1/users/export?${new URLSearchParams(clean({ ...st, page: "", fmt: f }))}`)),
    filterBarUsers, bulkBar, body),
  ];
}

async function viewUserDetail() {
  const id = Number(state.param);
  if (!id) throw new Error("Usuário inválido.");
  const [d, depts] = await Promise.all([api(`/api/v1/users/${id}`), api("/api/v1/departments")]);
  const u = d.user, m = d.month;
  const quota = u.monthly_page_quota || null;
  const reload = () => render();
  const initials = (u.display_name || u.username).split(/[\s.]+/).map((p) => p[0]).slice(0, 2).join("").toUpperCase();
  const info = (label, value) => h("div", { class: "info" }, h("span", { class: "muted small" }, label), h("strong", {}, value || "—"));

  const actions = can("gerir_usuarios") ? h("div", { class: "toolbar" },
    h("button", { class: "btn primary sm", onclick: () => userModal(u, depts, reload) }, "Editar"),
    h("button", { class: "btn sm", onclick: () => openModal("Lançar crédito ou débito", [
      { name: "amount", label: "Valor (R$)", type: "number", step: 0.01, required: true, hint: "Positivo adiciona saldo, negativo debita" },
      { name: "comment", label: "Motivo", max: 255 }], {
      submit: "Lançar", onSubmit: async (v) => { await api(`/api/v1/users/${id}/adjust`, { method: "POST", body: v }); toast("Saldo atualizado."); reload(); } }) }, "Ajustar saldo"),
    h("button", { class: "btn sm", onclick: () => confirmBox(u.active ? "Desativar usuário" : "Ativar usuário",
      u.active ? "O usuário continua no histórico, mas deixa de aparecer como ativo." : "O usuário volta a ficar ativo.", "Confirmar",
      async () => { await api(`/api/v1/users/${id}`, { method: "PATCH", body: { active: !u.active } }); reload(); }) }, u.active ? "Desativar" : "Ativar"),
    h("button", { class: "btn danger sm", onclick: () => confirmBox("Excluir usuário", "Só é possível excluir quem não tem impressões. Caso contrário, desative.", "Excluir",
      async () => { await api(`/api/v1/users/${id}`, { method: "DELETE" }); toast("Usuário excluído."); location.hash = "#usuarios"; }, true) }, "Excluir")) : null;

  return [
    h("a", { class: "back", href: "#usuarios" }, "← Voltar para usuários"),
    h("section", { class: "card" },
      h("div", { class: "user-head" }, h("div", { class: "avatar lg" }, initials),
        h("div", { class: "grow" }, h("h2", {}, u.display_name || u.username),
          h("div", { class: "muted" }, u.username, " ", u.active ? pill("online", "Ativo") : pill("neutral", "Inativo"), " ",
            u.restricted ? pill("alerta", "Restrito") : null, " ", pill("neutral", { ad: "AD", manual: "Manual", auto: "Automático" }[u.source] || u.source))),
        actions),
      h("div", { class: "info-grid" }, info("E-mail", u.email), info("Setor", u.department), info("Centro de custo", u.cost_center),
        info("Matrícula / cartão", u.id_number), info("Cota do setor", u.quota_department ? `${int(u.quota_department)} pág./mês` : null), info("Observações", u.notes))),
    h("div", { class: "grid kpis" },
      kpi("Páginas no mês", int(m.pages), h("span", { class: "delta flat" }, `${int(m.jobs)} trabalhos`), true),
      kpi("Custo no mês", money(m.cost), h("span", { class: "delta flat" }, `${int(m.color_pages)} páginas coloridas`)),
      kpi("Cota mensal", quota ? `${fmtPct.format((100 * m.pages) / quota)}%` : "Sem cota", h("span", { class: "delta flat" }, quota ? `${int(m.pages)} de ${int(quota)} páginas` : "Defina em Editar")),
      kpi("Saldo", u.balance == null ? "—" : money(u.balance), h("span", { class: "delta flat" }, u.balance == null ? "Sem créditos lançados" : "Créditos menos impressões"))),
    h("div", { class: "grid two" },
      card("Páginas por dia (30 dias)", h("div", { class: "legend" }, h("span", {}, h("i", { style: "background:var(--verde)" }), "PB"), h("span", {}, h("i", { style: "background:var(--verde-claro)" }), "Colorido")), stackedBars(d.daily)),
      card("Impressoras mais usadas", null, rankList(d.top_printers, { sub: (r) => r.detail }))),
    card("Últimas impressões", null, table([
      { t: "Data/hora", v: (j) => fmtDateTime.format(new Date(j.printed_at)) },
      { t: "Impressora", v: (j) => h("div", {}, j.printer, h("div", { class: "muted small" }, j.server)) },
      { t: "Documento", cls: "doc", v: (j) => j.document || "—" },
      { t: "Páginas", r: true, v: (j) => int(j.total_pages) },
      { t: "Tipo", v: (j) => (j.color ? pill("cor", "Cor") : pill("neutral", "PB")) },
      { t: "Custo", r: true, v: (j) => money(j.cost) },
    ], d.recent_jobs, "Este usuário ainda não imprimiu.", { onRow: openJob })),
    card("Lançamentos de saldo", null, table([
      { t: "Data", v: (t) => fmtDateTime.format(new Date(t.at)) },
      { t: "Valor", r: true, v: (t) => h("span", { class: Number(t.amount) < 0 ? "neg" : "pos" }, money(t.amount)) },
      { t: "Motivo", v: (t) => t.comment || "—" },
      { t: "Por", v: (t) => t.actor },
    ], d.transactions, "Nenhum lançamento. O saldo começa a valer no primeiro crédito.")),
  ];
}

/* ---------- insumos e alertas ---------- */
const SEV = { critico: "Crítico", atencao: "Atenção", ok: "Normal", desconhecido: "Sem leitura" };
const SUPPLY_KINDS = [["toner", "Toner"], ["cilindro", "Cilindro / fotocondutor"], ["fusor", "Fusor"], ["residuo", "Caixa de resíduo"], ["tinta", "Tinta"], ["papel", "Papel"], ["outro", "Outro"]];
const KIND_LABEL = Object.fromEntries(SUPPLY_KINDS);
const TOPICS = [["insumos", "Toner nas impressoras"], ["estoque", "Estoque baixo"], ["cotas", "Cotas"], ["servidores", "Servidores sem contato"], ["impressoras", "Impressoras com problema"]];
const SWATCH = { preto: "#1f2a28", ciano: "#00a3d9", magenta: "#d6006e", amarelo: "#ffcb08" };

function supplyMeter(s) {
  const pct = s.level_pct;
  return h("div", { class: `meter ${s.severity}` }, h("div", { class: "meter-top" },
    h("span", { class: "swatch", style: s.color ? `background:${SWATCH[s.color] || "#999"}` : "" }),
    h("span", { class: "meter-name" }, s.name), h("strong", { class: "num" }, pct == null ? "—" : `${pct}%`)),
  h("div", { class: "meter-bar" }, h("span", { style: `width:${pct ?? 0}%` })));
}

async function viewSupplies() {
  const [levels0, items0, moves0, printers] = await Promise.all([api("/api/v1/supplies/levels"), api("/api/v1/supplies/items"),
    api("/api/v1/supplies/movements?limit=30"), api("/api/v1/printers")]);
  const reload = () => render();
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Impressora, item, local ou observação", wide: true },
    { key: "severity", label: "Nível do toner", type: "select", options: opt("Todos", [["critico", "Crítico"], ["atencao", "Atenção"], ["ok", "Normal"], ["desconhecido", "Sem leitura"]]) },
    { key: "kind", label: "Tipo de insumo", type: "select", options: opt("Todos", SUPPLY_KINDS) },
    { key: "server", label: "Servidor", type: "select", options: opt("Todos", [...new Set(levels0.map((l) => l.server))].sort().map((v) => [v, v])) },
    { key: "color", label: "Cor", type: "select", options: opt("Todas", [["preto", "Preto"], ["ciano", "Ciano"], ["magenta", "Magenta"], ["amarelo", "Amarelo"]]) },
    { key: "stock", label: "Estoque", type: "select", options: opt("Todos", [["critico", "Zerado"], ["atencao", "Abaixo do mínimo"], ["ok", "Normal"]]) },
    { key: "active", label: "Itens", type: "select", def: "1", options: [["", "Ativos e inativos"], ["1", "Somente ativos"], ["0", "Somente inativos"]] },
    { key: "move", label: "Movimentações", type: "select", options: opt("Entradas e saídas", [["in", "Somente entradas"], ["out", "Somente saídas"]]) },
  ];
  const build = (st) => {
  const levels = levels0.filter((l) => has(`${l.printer} ${l.name} ${l.location}`, st.q) && (!st.severity || l.severity === st.severity)
    && (!st.kind || l.kind === st.kind) && (!st.server || l.server === st.server) && (!st.color || l.color === st.color));
  const items = items0.filter((i) => has(`${i.name} ${i.compatible_models}`, st.q) && (!st.kind || i.kind === st.kind)
    && (!st.stock || i.severity === st.stock) && (!st.active || i.active === (st.active === "1")));
  const moves = moves0.filter((m) => has(`${m.item} ${m.printer} ${m.comment} ${m.actor}`, st.q)
    && (!st.move || (st.move === "in") === (m.quantity > 0)));
  const crit = levels.filter((l) => l.severity === "critico").length;
  const warn = levels.filter((l) => l.severity === "atencao").length;
  const low = items.filter((i) => i.active && i.severity !== "ok").length;
  const byPrinter = new Map();
  for (const l of levels) { if (!byPrinter.has(l.printer_id)) byPrinter.set(l.printer_id, { ...l, list: [] }); byPrinter.get(l.printer_id).list.push(l); }
  const printerCards = [...byPrinter.values()].map((p) => {
    const worst = p.list.some((x) => x.severity === "critico") ? "critico" : p.list.some((x) => x.severity === "atencao") ? "atencao" : "ok";
    return h("div", { class: `pcard ${worst} clickable`, tabindex: "0", role: "button", title: "Abrir ficha da impressora",
      onclick: () => printerHealth(p.printer_id).catch((e) => toast(e.message, true)),
      onkeydown: (e) => { if (e.key === "Enter") printerHealth(p.printer_id).catch((er) => toast(er.message, true)); } }, h("div", { class: "pcard-head" }, h("div", {}, h("strong", {}, p.printer), h("span", { class: "muted small" }, [p.location, p.server].filter(Boolean).join(" · "))),
      pill(`sev-${worst}`, SEV[worst])), ...p.list.map(supplyMeter));
  });
  const itemEditor = (it) => openModal(it ? `Editar ${it.name}` : "Novo item de estoque", [
    { name: "name", label: "Nome", value: it?.name, required: true, max: 128, placeholder: "Toner HP 26A" },
    { name: "kind", label: "Tipo", type: "select", options: SUPPLY_KINDS, value: it?.kind || "toner" },
    { name: "compatible_models", label: "Modelos compatíveis", value: it?.compatible_models, max: 255 },
    { name: "unit", label: "Unidade", value: it?.unit || "un", required: true, max: 16 },
    ...(it ? [] : [{ name: "quantity", label: "Quantidade inicial", type: "number", min: 0, step: 1, value: 0 }]),
    { name: "min_quantity", label: "Estoque mínimo (gera alerta)", type: "number", min: 0, step: 1, value: it?.min_quantity ?? 1 },
    { name: "unit_cost", label: "Custo unitário (R$)", type: "number", min: 0, step: "0.01", value: it?.unit_cost },
    ...(it ? [{ name: "active", label: "Item ativo", type: "checkbox", value: it.active }] : []),
  ], { onSubmit: async (v) => {
    const body = { ...v, quantity: v.quantity ?? 0, min_quantity: v.min_quantity ?? 0 };
    if (!it) delete body.active;
    await api(it ? `/api/v1/supplies/items/${it.id}` : "/api/v1/supplies/items", { method: it ? "PATCH" : "POST", body });
    toast("Item salvo."); reload();
  } });
  const move = (it, sign) => openModal(`${sign > 0 ? "Entrada" : "Saída"} · ${it.name}`, [
    { name: "quantity", label: `Quantidade (${it.unit})`, type: "number", min: 1, step: 1, required: true, hint: `Saldo atual: ${int(it.quantity)} ${it.unit}` },
    ...(sign < 0 ? [{ name: "printer_id", label: "Impressora que recebeu (opcional)", type: "select", options: [["", "—"], ...printers.map((p) => [p.id, p.name])] }] : []),
    { name: "comment", label: "Observação", max: 255, placeholder: sign > 0 ? "Nota fiscal / fornecedor" : "Chamado / motivo" },
  ], { submit: sign > 0 ? "Registrar entrada" : "Registrar saída", onSubmit: async (v) => {
    await api(`/api/v1/supplies/items/${it.id}/movements`, { method: "POST", body: { quantity: sign * v.quantity, printer_id: v.printer_id ? Number(v.printer_id) : null, comment: v.comment } });
    toast("Movimentação registrada."); reload();
  } });
  return [
    h("div", { class: "grid kpis" },
      kpi("Toner crítico", int(crit), h("span", { class: "delta flat" }, "nível abaixo do limite crítico")),
      kpi("Toner em atenção", int(warn), h("span", { class: "delta flat" }, "nível baixo")),
      kpi("Itens com estoque baixo", int(low), h("span", { class: "delta flat" }, "no almoxarifado")),
      kpi("Impressoras monitoradas", int(byPrinter.size), h("span", { class: "delta flat" }, "com leitura SNMP"))),
    card("Níveis nas impressoras", h("span", { class: "muted small" }, "Clique numa impressora para ver tendência, previsão de troca e falhas"), exportMenu((f) => `/api/v1/supplies/export?kind=levels&fmt=${f}`), printerCards.length ? h("div", { class: "pgrid" }, ...printerCards)
      : h("p", { class: "empty" }, "Nenhuma leitura ainda. O agente 1.2 consulta o toner por SNMP a cada hora; verifique se a impressora responde SNMP e a comunidade configurada.")),
    card("Estoque", h("div", { class: "toolbar" }, can("gerir_insumos") ? h("button", { class: "btn primary sm", onclick: () => itemEditor(null) }, "Novo item") : null,
      exportMenu((f) => `/api/v1/supplies/export?kind=items&fmt=${f}`)), table([
      { t: "Item", v: (i) => h("div", {}, h("strong", {}, i.name), i.active ? null : h("span", { class: "muted small" }, " (inativo)"), h("div", { class: "muted small" }, i.compatible_models || "")) },
      { t: "Tipo", v: (i) => KIND_LABEL[i.kind] || i.kind },
      { t: "Saldo", r: true, v: (i) => `${int(i.quantity)} ${i.unit}` },
      { t: "Mínimo", r: true, v: (i) => int(i.min_quantity) },
      { t: "Situação", v: (i) => pill(`sev-${i.severity}`, i.quantity <= 0 ? "Zerado" : SEV[i.severity]) },
      { t: "", cls: "actions", v: (i) => (can("gerir_insumos") ? h("div", { class: "toolbar" },
        h("button", { class: "btn sm", onclick: () => move(i, 1) }, "Entrada"),
        h("button", { class: "btn sm", onclick: () => move(i, -1) }, "Saída"),
        h("button", { class: "btn sm", onclick: () => itemEditor(i) }, "Editar"),
        h("button", { class: "btn danger sm", onclick: () => confirmBox("Excluir item", `Excluir "${i.name}"?`, "Excluir", async () => {
          await api(`/api/v1/supplies/items/${i.id}`, { method: "DELETE" }); toast("Item excluído."); reload(); }, true) }, "Excluir")) : null) },
    ], items, "Nenhum item cadastrado. Cadastre toners e peças para acompanhar o estoque.", { onRow: (i) => itemDetail(i.id).catch((e) => toast(e.message, true)) })),
    card("Últimas movimentações", exportMenu((f) => `/api/v1/supplies/export?kind=movements&fmt=${f}`), table([
      { t: "Quando", v: (m) => fmtDateTime.format(new Date(m.at)) },
      { t: "Item", v: (m) => m.item },
      { t: "Qtd.", r: true, v: (m) => h("strong", { class: m.quantity > 0 ? "pos" : "neg" }, `${m.quantity > 0 ? "+" : ""}${m.quantity} ${m.unit}`) },
      { t: "Impressora", v: (m) => m.printer || "—" },
      { t: "Observação", v: (m) => m.comment || "—" },
      { t: "Por", v: (m) => m.actor },
    ], moves, "Nenhuma movimentação.")),
  ];
  };
  return withFilters(defs, fs("insumos"), build);
}

/* ---------- chamados e pedidos de insumo ao fornecedor ---------- */
const TICKET_STATUS = { aberto: "Aberto", enviado: "Enviado", em_atendimento: "Em atendimento", resolvido: "Resolvido", cancelado: "Cancelado" };
const TICKET_PILL = { aberto: "sev-atencao", enviado: "neutral", em_atendimento: "online", resolvido: "sev-ok", cancelado: "sev-desconhecido" };
const TICKET_KIND = { manutencao: "Manutenção", insumo: "Insumo" };
const portalOk = (msg) => /registrado no portal|aberta no portal/.test(msg || "");
const ticketPill = (t) => pill(TICKET_PILL[t.status] || "neutral", TICKET_STATUS[t.status] || t.status);
const hoursText = (hrs) => (hrs == null ? "—" : hrs < 1 ? `${Math.round(hrs * 60)} min` : hrs < 48 ? `${fmtNum1.format(hrs)} h` : `${fmtNum1.format(hrs / 24)} dias`);

async function ticketDialog(pre = {}, onDone) {
  const [printers, vendors, portalEq] = await Promise.all([api("/api/v1/printers"), api("/api/v1/vendors"),
    api("/api/v1/vendor-portal/equipment").catch(() => [])]);
  const portalOf = (pid) => portalEq.find((e) => String(e.printer_id) === String(pid));
  const err = h("p", { class: "form-error", role: "alert" });
  const field = (label, input, hint) => h("label", {}, label, input, hint ? h("small", { class: "hint" }, hint) : null);
  const kind = h("select", {}, h("option", { value: "manutencao", selected: pre.kind !== "insumo" }, "Chamado de manutenção"),
    h("option", { value: "insumo", selected: pre.kind === "insumo" }, "Pedido de insumo"));
  const printer = h("select", {}, h("option", { value: "" }, "Sem impressora específica"),
    ...printers.filter((p) => p.active).sort((a, b) => a.name.localeCompare(b.name))
      .map((p) => h("option", { value: p.id, selected: p.id === pre.printer_id }, `${p.name}${p.serial_number ? " · série " + p.serial_number : ""}${p.location ? " · " + p.location : ""}`)));
  const vendor = h("select", {}, h("option", { value: "" }, "Fornecedor da impressora"),
    ...vendors.filter((v) => v.active).map((v) => h("option", { value: v.id }, `${v.name}${v.support_email ? "" : " (sem e-mail)"}`)));
  const vendorHint = h("small", { class: "hint" });
  const priority = h("select", {}, h("option", { value: "normal" }, "Normal"), h("option", { value: "urgente", selected: pre.priority === "urgente" }, "Urgente"));
  const title = h("input", { value: pre.title || "", maxlength: 255, required: true, placeholder: "Ex.: Papel atolando na bandeja 2" });
  const desc = h("textarea", { rows: 4, maxlength: 4000, placeholder: "Detalhes: mensagem/código de erro no painel, desde quando, o que já foi tentado." }, pre.description || "");
  const supply = h("input", { value: pre.supply_name || "", maxlength: 128, placeholder: "Ex.: Toner Preto", list: "ticket-supplies" });
  const supplyList = h("datalist", { id: "ticket-supplies" });
  const qty = h("input", { type: "number", min: 1, max: 999, value: pre.quantity || 1 });
  const meter = h("input", { type: "number", min: 1, max: 999999, placeholder: "Ex.: 45210" });
  const meterLabel = h("span", {}, "Contador atual do equipamento");
  const meterHint = h("small", { class: "hint" });
  const meterBox = h("label", {}, meterLabel, meter, meterHint);
  const code = h("input", { maxlength: 40, placeholder: "Ex.: SC542, J-0711" });
  const codeBox = h("label", {}, "Código no painel da impressora", code, h("small", { class: "hint" }, "Opcional. Ajuda o técnico a vir com a peça certa."));
  const portalHint = h("p", { class: "portal-hint", hidden: true });
  const contact = h("input", { maxlength: 128, value: state.me?.display_name || "", placeholder: "Quem recebe o técnico" });
  const phone = h("input", { maxlength: 64, placeholder: "Ramal ou celular" });
  const cc = h("input", { maxlength: 512, placeholder: "outro@unimedsaocarlos.com.br" });
  const sendMail = h("input", { type: "checkbox", checked: true });
  const supplyBox = h("div", { class: "form-grid" }, field("Insumo", supply), field("Quantidade", qty));
  const showKind = () => {
    supplyBox.hidden = kind.value !== "insumo";
    const eq = portalOf(printer.value);
    const ins = kind.value === "insumo";
    codeBox.hidden = ins;
    meterBox.hidden = !eq;
    meterLabel.textContent = ins ? "Contador atual do equipamento" : "Numerador P&B (opcional)";
    meterHint.textContent = ins ? "O portal da Futura exige o contador de páginas atual (no painel da impressora ou na página de configuração)."
      : "Vai junto na OS do portal, se informado.";
    portalHint.hidden = !eq;
    portalHint.textContent = !eq ? "" : ins
      ? `Vai direto pelo portal da Futura (${eq.account}, N/S ${eq.serial}). Sem contador, segue por e-mail.`
      : `Abre a OS direto no portal da Futura (${eq.account}, N/S ${eq.serial}${eq.asset_tag ? ", patr. " + eq.asset_tag : ""}). O nº da OS volta para o chamado.`;
  };
  const showVendor = () => {
    const p = printers.find((x) => String(x.id) === printer.value);
    const v = vendors.find((x) => String(x.id) === (vendor.value || String(p?.vendor_id || "")));
    vendorHint.textContent = v ? (v.support_email ? `Vai para ${v.support_email}${v.cc_emails ? ", cópia " + v.cc_emails : ""}.` : `${v.name} sem e-mail cadastrado: o chamado fica só no Bilhetador.`)
      : "Nenhum fornecedor vinculado: o chamado fica só no Bilhetador. Vincule na ficha da impressora.";
    supplyList.replaceChildren();
    if (p) api(`/api/v1/supplies/printers/${p.id}`).then((d) => supplyList.replaceChildren(...d.supplies.map((x) => h("option", { value: x.name })))).catch(() => {});
  };
  kind.onchange = showKind; printer.onchange = () => { showVendor(); showKind(); }; vendor.onchange = showVendor;
  showKind(); showVendor();
  const dlg = h("dialog", { class: "modal" });
  const form = h("form", { class: "modal-body", onsubmit: async (e) => {
    e.preventDefault(); err.textContent = "";
    const btn = form.querySelector("button.primary"); btn.disabled = true;
    try {
      const t = await api("/api/v1/tickets", { method: "POST", body: {
        kind: kind.value, printer_id: printer.value ? Number(printer.value) : null, vendor_id: vendor.value ? Number(vendor.value) : null,
        priority: priority.value, title: title.value.trim(), description: desc.value.trim() || null,
        supply_name: kind.value === "insumo" ? supply.value.trim() || null : null, quantity: kind.value === "insumo" ? Number(qty.value) || 1 : null,
        contact_name: contact.value.trim() || null, contact_phone: phone.value.trim() || null, cc: cc.value.trim() || null,
        alert_key: pre.alert_key || null, meter: !meterBox.hidden && meter.value ? Number(meter.value) : null,
        error_code: !codeBox.hidden ? code.value.trim() || null : null, send_email: sendMail.checked } });
      dlg.close();
      const viaPortal = portalOk(t.portal_status);
      const msg = viaPortal ? t.portal_status : [t.portal_status, t.email_status].filter(Boolean).join(" ");
      toast(`${t.protocol} aberto. ${msg}`, !viaPortal && /Falha|não configurado|Sem e-mail|recusou/.test(msg));
      onDone?.(); ticketDetail(t.id);
    } catch (er) { err.textContent = er.message; btn.disabled = false; }
  } },
    h("h2", {}, "Abrir chamado ao fornecedor"),
    h("div", { class: "form-grid" }, field("Tipo", kind), field("Prioridade", priority)),
    field("Impressora", printer), field("Fornecedor", vendor), vendorHint, portalHint,
    field("Assunto", title), supplyBox, h("div", { class: "form-grid" }, codeBox, meterBox), supplyList, field("Descrição", desc),
    h("div", { class: "form-grid" }, field("Contato no local", contact), field("Telefone", phone)),
    field("Copiar também para", cc, "Opcional. Separe vários por vírgula."),
    h("label", { class: "check" }, sendMail, h("span", {}, "Enviar e-mail ao fornecedor agora",
      h("small", { class: "hint" }, "O e-mail sai no padrão Unimed com série, patrimônio, níveis de insumo e o protocolo interno. Quando o pedido vai pelo portal, o e-mail não é enviado."))),
    err,
    h("div", { class: "modal-actions" }, h("button", { type: "button", class: "btn", onclick: () => dlg.close() }, "Cancelar"),
      h("button", { class: "btn primary" }, "Abrir chamado")));
  dlg.append(form);
  dlg.addEventListener("close", () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
  title.focus();
}

async function ticketDetail(id) {
  const t = await api(`/api/v1/tickets/${id}`);
  let dlg;
  const refresh = () => { dlg?.close(); ticketDetail(id).catch((e) => toast(e.message, true)); if (state.view === "chamados") render(); };
  const manage = can("abrir_chamados");
  const update = () => openModal(`Atualizar ${t.protocol}`, [
    { name: "status", label: "Situação", type: "select", value: t.status, options: Object.entries(TICKET_STATUS) },
    { name: "vendor_ref", label: "Protocolo do fornecedor", value: t.vendor_ref, max: 64, placeholder: "Número informado pela Futura" },
    { name: "comment", label: "Comentário", type: "textarea", max: 1000, placeholder: "Ex.: técnico agendado para amanhã 9h" },
  ], { submit: "Salvar", onSubmit: async (v) => {
    await api(`/api/v1/tickets/${id}`, { method: "PATCH", body: { status: v.status, vendor_ref: v.vendor_ref ?? "", comment: v.comment } });
    toast("Chamado atualizado."); refresh();
  } });
  const resend = async () => {
    try { const r = await api(`/api/v1/tickets/${id}/send`, { method: "POST" }); toast(r.email_status, /Falha|não configurado|Sem e-mail/.test(r.email_status)); refresh(); }
    catch (e) { toast(e.message, true); }
  };
  const EV = { aberto: "Abertura", email: "E-mail", situacao: "Situação", comentario: "Comentário", protocolo: "Protocolo", portal: "Portal" };
  const viaPortal = () => openModal(`Enviar ${t.protocol} pelo portal`, [
    { name: "meter", label: t.kind === "insumo" ? "Contador atual do equipamento" : "Numerador P&B (opcional)", type: "number", min: 1,
      value: t.meter, required: t.kind === "insumo",
      hint: t.kind === "insumo" ? `Pedido de ${t.supply_name || "toner"} para o N/S ${t.portal.serial} (${t.portal.account}).`
        : `Abre uma OS no portal para o N/S ${t.portal.serial} (${t.portal.account}) com o assunto e a descrição do chamado.` },
  ], { submit: "Enviar pelo portal", onSubmit: async (v) => {
    const r = await api(`/api/v1/tickets/${id}/portal`, { method: "POST", body: { meter: v.meter } });
    toast(r.portal_status, !portalOk(r.portal_status)); refresh();
  } });
  const open = !["resolvido", "cancelado"].includes(t.status);
  dlg = sheet(`${t.kind_label} · ${t.protocol}`, t.title,
    h("div", { class: "sheet-badges" }, ticketPill(t), t.priority === "urgente" ? pill("sev-critico", "Urgente") : null,
      t.sla_breached && open ? pill("sev-critico", "SLA estourado") : null),
    h("div", { class: "stats" },
      stat(open ? "Aberto há" : "Tempo total", hoursText(t.hours_open), t.sla_hours ? `SLA do contrato: ${t.sla_hours} h` : "SLA não informado", t.sla_breached && open ? "bad" : ""),
      stat("Fornecedor", t.vendor || "—", t.vendor_ref ? `protocolo ${t.vendor_ref}` : "sem protocolo do fornecedor"),
      stat("Impressora", t.printer || "—", [t.serial_number && `série ${t.serial_number}`, t.asset_tag && `patr. ${t.asset_tag}`].filter(Boolean).join(" · ") || t.location || ""),
      t.portal ? stat("Portal Futura", portalOk(t.portal_status) ? (t.kind === "insumo" ? "pedido registrado" : `OS ${t.vendor_ref || "aberta"}`)
        : t.kind === "manutencao" ? (t.vendor_ref ? `OS ${t.vendor_ref}` : "OS por e-mail") : "não enviado",
        t.portal_status || `${t.portal.account} · N/S ${t.portal.serial}`, /recusou|falta/.test(t.portal_status || "") ? "bad" : "") : null,
      stat("E-mail", t.sent_at && t.email_status ? ago(t.sent_at) : "não enviado", t.email_status || "")),
    t.description || t.supply_name ? h("div", { class: "action-box" }, h("strong", {}, t.kind === "insumo" ? `${t.supply_name || "Insumo"} · ${t.quantity || 1} un` : "Descrição"),
      t.description ? h("p", {}, t.description) : null) : null,
    h("div", { class: "toolbar sheet-actions" },
      manage && open ? h("button", { class: "btn primary sm", onclick: update }, "Atualizar situação") : null,
      manage && !open ? h("button", { class: "btn sm", onclick: update }, "Reabrir / comentar") : null,
      manage && open && t.portal && !portalOk(t.portal_status) && !(t.kind === "manutencao" && t.vendor_ref)
        ? h("button", { class: "btn primary sm", onclick: viaPortal }, "Enviar pelo portal") : null,
      manage ? h("button", { class: "btn sm", onclick: resend }, t.email_status ? "Reenviar e-mail" : "Enviar e-mail") : null,
      t.portal ? h("a", { class: "btn sm", href: t.portal.url, target: "_blank", rel: "noopener noreferrer" }, "OS no portal ↗") : null,
      t.vendor_portal ? h("a", { class: "btn sm", href: t.vendor_portal, target: "_blank", rel: "noopener noreferrer" }, "Portal do fornecedor ↗") : null,
      t.printer_id ? h("button", { class: "btn sm", onclick: () => { dlg.close(); printerHealth(t.printer_id).catch((e) => toast(e.message, true)); } }, "Ficha da impressora") : null),
    section("Dados", h("div", { class: "kv-grid" },
      kvRow("Aberto por", `${t.opened_by} · ${fmtDateTime.format(new Date(t.opened_at))}`),
      kvRow("Contato no local", [t.contact_name, t.contact_phone].filter(Boolean).join(" · ") || null),
      kvRow("Resolvido", t.resolved_at ? `${fmtDateTime.format(new Date(t.resolved_at))} por ${t.resolved_by}` : null),
      kvRow("Local", t.location))),
    section(`Linha do tempo (${t.events.length})`, h("ol", { class: "timeline" }, ...t.events.map((e) => h("li", { class: `tl-${e.kind}` },
      h("div", { class: "tl-head" }, h("strong", {}, EV[e.kind] || e.kind), h("span", { class: "muted small" }, `${fmtDateTime.format(new Date(e.at))} · ${e.actor}`)),
      e.note ? h("p", {}, e.note) : null)))));
}

function vendorEditor(v, onDone) {
  openModal(v ? `Editar ${v.name}` : "Novo fornecedor", [
    { name: "name", label: "Nome", value: v?.name, required: true, max: 128, placeholder: "Futura Digital" },
    { name: "support_email", label: "E-mail para abrir chamados", type: "email", value: v?.support_email, max: 255, hint: "Para onde vão os chamados e pedidos de insumo" },
    { name: "cc_emails", label: "Cópia para", value: v?.cc_emails, max: 512, hint: "Opcional: gerente do contrato, TI. Separe por vírgula" },
    { name: "phone", label: "Telefone do suporte", value: v?.phone, max: 64 },
    { name: "portal_url", label: "Portal do cliente", value: v?.portal_url, max: 255, placeholder: "https://www.futuradigitalsc.com.br/login.php" },
    { name: "contract", label: "Nº do contrato", value: v?.contract, max: 128 },
    { name: "sla_hours", label: "SLA de atendimento (horas)", type: "number", min: 1, value: v?.sla_hours, hint: "Usado para marcar chamados atrasados" },
    { name: "notes", label: "Observações", type: "textarea", value: v?.notes, max: 512 },
    { name: "active", label: "Ativo", type: "checkbox", value: v ? v.active : true },
  ], { onSubmit: async (val) => {
    await api(v ? `/api/v1/vendors/${v.id}` : "/api/v1/vendors", { method: v ? "PUT" : "POST", body: val });
    toast("Fornecedor salvo."); onDone?.();
  } });
}

async function contractEditor(p, onDone) {
  const vendors = await api("/api/v1/vendors");
  if (!vendors.length) { toast("Cadastre o fornecedor primeiro em Chamados > Fornecedores.", true); return; }
  openModal(`Contrato de ${p.name}`, [
    { name: "vendor_id", label: "Fornecedor", type: "select", value: p.vendor_id ?? "", options: [["", "Nenhum"], ...vendors.map((v) => [v.id, v.name])] },
    { name: "serial_number", label: "Nº de série", value: p.serial_number, max: 64, hint: "Na etiqueta do equipamento ou na página de configuração" },
    { name: "asset_tag", label: "Patrimônio", value: p.asset_tag, max: 64 },
  ], { onSubmit: async (v) => {
    await api(`/api/v1/printers/${p.id}`, { method: "PATCH", body: { vendor_id: v.vendor_id ? Number(v.vendor_id) : null, serial_number: v.serial_number || "", asset_tag: v.asset_tag || "" } });
    toast("Dados do contrato salvos."); onDone?.();
  } });
}

/* ---------- portal do fornecedor (Futura): logins por sede, equipamentos e OS ---------- */
const ORDER_PILL = { andamento: "sev-atencao", finalizada: "sev-ok", aberta: "neutral", outro: "neutral" };
function portalAccountEditor(a, vendors, onDone) {
  const futura = vendors.find((v) => /futura/i.test(v.name));
  openModal(a ? `Login ${a.label}` : "Novo login do portal", [
    { name: "label", label: "Sede", value: a?.label, required: true, max: 128, placeholder: "Matriz, Hospital, Carlos Botelho..." },
    { name: "vendor_id", label: "Fornecedor", type: "select", value: a ? a.vendor_id ?? "" : futura?.id ?? "", options: [["", "—"], ...vendors.map((v) => [v.id, v.name])] },
    { name: "username", label: "Usuário do portal (CNPJ da sede)", value: a?.username, required: true, max: 255,
      placeholder: "00.000.000/0000-00", hint: "Cada sede entra com o próprio CNPJ. Digite exatamente como no site da Futura." },
    { name: "password", label: "Senha do portal", type: "password", required: !a, max: 255,
      hint: a ? "Deixe em branco para manter a senha atual." : "Fica criptografada no banco e nunca é exibida." },
    { name: "requester_email", label: "E-mail do solicitante nas OS", type: "email", value: a?.requester_email, max: 255,
      placeholder: "suporte@unimedsaocarlos.com.br", hint: "O portal exige um e-mail em toda OS. Sem ele, as OS seguem por e-mail." },
    { name: "base_url", label: "Endereço do portal", value: a?.base_url || "https://www.futuradigitalsc.com.br", required: true, max: 255 },
    { name: "active", label: "Ativo (sincroniza automaticamente)", type: "checkbox", value: a ? a.active : true },
  ], { intro: "Cadastre um login por sede, com o CNPJ e a senha que ela usa no site da Futura.", onSubmit: async (v) => {
    const body = { ...v, vendor_id: v.vendor_id ? Number(v.vendor_id) : null };
    const saved = await api(a ? `/api/v1/vendor-portal/accounts/${a.id}` : "/api/v1/vendor-portal/accounts", { method: a ? "PUT" : "POST", body });
    toast("Login salvo. Testando no portal…");
    const r = await api(`/api/v1/vendor-portal/accounts/${saved.id}/sync`, { method: "POST" });
    toast(r.last_status, !/^OK/.test(r.last_status || "")); onDone?.();
  } });
}

function portalBulkImport(vendors, onDone) {
  const futura = vendors.find((v) => /futura/i.test(v.name));
  const field = (label, input, hint) => h("label", {}, label, input, hint ? h("small", { class: "hint" }, hint) : null);
  const text = h("textarea", { rows: 9, maxlength: 20000, spellcheck: "false", class: "mono",
    placeholder: "Localização\tUsuário\tSenha\nHospital\t00000000000000\t••••••\nPosto\t00000000000000\t••••••" });
  const vendor = h("select", {}, h("option", { value: "" }, "—"), ...vendors.map((v) => h("option", { value: v.id, selected: v.id === futura?.id }, v.name)));
  const email = h("input", { type: "email", maxlength: 255, placeholder: "suporte@unimedsaocarlos.com.br" });
  const err = h("p", { class: "form-error", role: "alert" });
  const result = h("div", { class: "bulk-result" });
  const STATUS = { novo: ["sev-ok", "Novo"], atualizado: ["online", "Atualizado"], erro: ["sev-critico", "Erro"] };
  const body = (dry) => ({ text: text.value, vendor_id: vendor.value ? Number(vendor.value) : null, requester_email: email.value.trim() || null, dry_run: dry });
  const show = (rows, extra = {}) => result.replaceChildren(table([
    { t: "Linha", r: true, v: (r) => r.line },
    { t: "Sede", v: (r) => h("strong", {}, r.label || "—") },
    { t: "Usuário", v: (r) => r.username || "—" },
    { t: "Situação", v: (r) => h("div", { class: "wrap-cell" }, pill(...(STATUS[r.status] || ["neutral", r.status])),
      r.message ? h("div", { class: "muted small" }, r.message) : null,
      extra[r.id] ? h("div", { class: `small ${/^OK/.test(extra[r.id]) ? "" : "neg"}` }, extra[r.id]) : null) },
  ], rows, "Nenhuma linha."));
  const check = h("button", { type: "button", class: "btn", onclick: async () => {
    err.textContent = "";
    try { const r = await api("/api/v1/vendor-portal/accounts/bulk", { method: "POST", body: body(true) }); show(r.rows); }
    catch (e) { err.textContent = e.message; }
  } }, "Conferir");
  const go = h("button", { class: "btn primary" }, "Importar e testar");
  const dlg = h("dialog", { class: "modal wide" });
  const form = h("form", { class: "modal-body", onsubmit: async (e) => {
    e.preventDefault(); err.textContent = ""; go.disabled = check.disabled = true;
    try {
      const r = await api("/api/v1/vendor-portal/accounts/bulk", { method: "POST", body: body(false) });
      text.value = ""; // a senha não fica na tela depois de salva
      const tested = {};
      show(r.rows, tested);
      for (const row of r.rows.filter((x) => x.id)) {
        tested[row.id] = "Testando no portal…"; show(r.rows, tested);
        try { tested[row.id] = (await api(`/api/v1/vendor-portal/accounts/${row.id}/sync`, { method: "POST" })).last_status; }
        catch (x) { tested[row.id] = x.message; }
        show(r.rows, tested);
      }
      toast(`${r.saved} login(s) salvos${r.errors ? `, ${r.errors} com erro` : ""}.`, r.errors > 0);
      onDone?.();
    } catch (x) { err.textContent = x.message; }
    go.disabled = check.disabled = false;
  } },
    h("h2", {}, "Importar logins das sedes"),
    h("p", { class: "muted" }, "Cole a tabela com sede, usuário (CNPJ) e senha, uma sede por linha, separadas por TAB, como sai do Excel. Sedes já cadastradas são atualizadas pelo CNPJ ou pelo nome. As senhas são criptografadas e não aparecem de novo."),
    field("Tabela", text),
    h("div", { class: "form-grid" }, field("Fornecedor", vendor), field("E-mail do solicitante nas OS", email, "Aplicado a todas as sedes da lista. Opcional.")),
    err, result,
    h("div", { class: "modal-actions" }, h("button", { type: "button", class: "btn", onclick: () => dlg.close() }, "Fechar"), check, go));
  dlg.append(form);
  dlg.addEventListener("close", () => { text.value = ""; dlg.remove(); });
  document.body.append(dlg);
  dlg.showModal();
  text.focus();
}

async function portalEquipment(acc) {
  const [eqs, printers] = await Promise.all([api(`/api/v1/vendor-portal/equipment?account_id=${acc.id}`), api("/api/v1/printers")]);
  const manage = can("gerir_impressoras");
  const opts = [...printers].filter((p) => p.active).sort((a, b) => a.name.localeCompare(b.name));
  const linker = (e) => {
    const sel = h("select", { "aria-label": `Impressora do N/S ${e.serial}`, disabled: !manage, onchange: async () => {
      try {
        const body = sel.value === "auto" ? { automatic: true } : { printer_id: sel.value ? Number(sel.value) : null };
        const r = await api(`/api/v1/vendor-portal/equipment/${e.id}`, { method: "PATCH", body });
        toast(r.printer ? `N/S ${e.serial} ligado a ${r.printer}.` : `N/S ${e.serial} sem impressora.`);
      } catch (er) { toast(er.message, true); }
    } },
    h("option", { value: "auto" }, "Automático pelo nº de série"),
    h("option", { value: "", selected: e.link_manual && !e.printer_id }, "Nenhuma"),
    ...opts.map((p) => h("option", { value: p.id, selected: e.link_manual && e.printer_id === p.id },
      `${p.name}${p.serial_number ? " · " + p.serial_number : ""}`)));
    if (!e.link_manual) sel.value = "auto";
    return h("div", {}, sel, !e.link_manual ? h("div", { class: "muted small" }, e.printer ? `ligado a ${e.printer}` : "nenhuma impressora com essa série") : null);
  };
  const reading = (e) => openModal(`Leitura · N/S ${e.serial}`, [
    { name: "pb", label: "Contador P&B", type: "number", min: 0 },
    { name: "cor", label: "Contador colorido", type: "number", min: 0, hint: "Só para equipamentos coloridos" },
  ], { submit: "Enviar ao portal", intro: "A leitura vai com a referência do mês atual, como no site.", onSubmit: async (v) => {
    const r = await api(`/api/v1/vendor-portal/equipment/${e.id}/reading`, { method: "POST", body: { pb: v.pb || 0, cor: v.cor || 0 } });
    toast(r.message);
  } });
  sheet(`Portal da Futura · ${acc.label}`, `${eqs.length} equipamentos`, h("div", { class: "sheet-badges" },
    pill("online", `${eqs.filter((e) => e.printer_id).length} ligados a impressoras`)),
    h("p", { class: "muted" }, "Cada equipamento do portal é ligado à impressora do Bilhetador pelo nº de série. Se a série não estiver cadastrada, escolha a impressora aqui."),
    table([
      { t: "N/S", v: (e) => h("div", {}, h("strong", {}, e.serial), h("div", { class: "muted small" }, [e.asset_tag && `patr. ${e.asset_tag}`, e.is_color && "colorida"].filter(Boolean).join(" · "))) },
      { t: "Equipamento", v: (e) => h("div", {}, `${e.brand || ""} ${e.model || ""}`.trim(), h("div", { class: "muted small" }, e.location || "")) },
      { t: "Impressora no Bilhetador", v: linker },
      { t: "", cls: "actions", v: (e) => h("div", { class: "toolbar" },
        can("abrir_chamados") ? h("button", { class: "btn sm", onclick: () => reading(e) }, "Leitura") : null,
        e.url ? h("a", { class: "btn sm", href: e.url, target: "_blank", rel: "noopener noreferrer" }, "Portal ↗") : null) },
    ], eqs, "Nenhum equipamento: sincronize o login desta sede."));
}

async function viewTickets() {
  const vendors = await api("/api/v1/vendors");
  const st = fs("chamados");
  st.state ??= "abertos";
  const manage = can("abrir_chamados");
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Assunto, impressora, série, patrimônio, protocolo", wide: true },
    { key: "state", label: "Situação", type: "select", def: "abertos", options: [["abertos", "Em aberto"], ["", "Todas"], ...Object.entries(TICKET_STATUS)] },
    { key: "kind", label: "Tipo", type: "select", options: [["", "Todos"], ["manutencao", "Manutenção"], ["insumo", "Insumo"]] },
    { key: "vendor_id", label: "Fornecedor", type: "select", options: [["", "Todos"], ...vendors.map((v) => [String(v.id), v.name])] },
    { key: "days", label: "Período", type: "select", def: "90", options: [["30", "30 dias"], ["90", "90 dias"], ["365", "12 meses"], ["0", "Tudo"]] },
  ];
  return withFilters(defs, st, async () => {
    const qs = new URLSearchParams(clean({ q: st.q, state: st.state, kind: st.kind, vendor_id: st.vendor_id, days: st.days ?? "90" }));
    const [d, accounts, orders] = await Promise.all([api(`/api/v1/tickets?${qs}`), api("/api/v1/vendor-portal/accounts"),
      api(`/api/v1/vendor-portal/orders?days=${st.days ?? "90"}`)]);
    const gerir = can("gerir_impressoras");
    const syncNow = async (a, btn) => {
      btn.disabled = true; btn.textContent = "Sincronizando…";
      try { const r = await api(`/api/v1/vendor-portal/accounts/${a.id}/sync`, { method: "POST" }); toast(`${a.label}: ${r.last_status}`, !/^OK/.test(r.last_status || "")); render(); }
      catch (e) { toast(e.message, true); btn.disabled = false; btn.textContent = "Sincronizar"; }
    };
    const portalCard = card(`Portal da Futura · logins por sede (${accounts.length})`,
      gerir ? h("div", { class: "toolbar" }, h("button", { class: "btn sm", onclick: () => portalBulkImport(vendors, render) }, "Importar em lote"),
        h("button", { class: "btn sm", onclick: () => portalAccountEditor(null, vendors, render) }, "Novo login")) : null,
      table([
        { t: "Sede", v: (a) => h("div", {}, h("strong", {}, a.label), h("div", { class: "muted small" }, [a.username, a.vendor].filter(Boolean).join(" · "))) },
        { t: "Situação", v: (a) => h("div", { class: "wrap-cell" }, !a.active ? pill("sev-desconhecido", "Inativo")
          : !a.last_sync_at ? pill("neutral", "Nunca sincronizado") : /^OK/.test(a.last_status || "") ? pill("sev-ok", "Conectado") : pill("sev-critico", "Falha"),
          h("div", { class: "muted small" }, a.last_sync_at ? `${ago(a.last_sync_at)} · ${a.last_status || ""}` : "")) },
        { t: "Equipamentos", r: true, v: (a) => `${int(a.linked)} / ${int(a.equipment)}` },
        { t: "OS em andamento", r: true, v: (a) => int(a.orders_running) },
        { t: "", cls: "actions", v: (a) => h("div", { class: "toolbar" },
          h("button", { class: "btn sm", onclick: () => portalEquipment(a).catch((e) => toast(e.message, true)) }, "Equipamentos"),
          gerir ? h("button", { class: "btn sm", onclick: (e) => syncNow(a, e.currentTarget) }, "Sincronizar") : null,
          gerir ? h("button", { class: "btn sm", onclick: () => portalAccountEditor(a, vendors, render) }, "Editar") : null,
          gerir ? h("button", { class: "btn sm", onclick: () => confirmBox(`Excluir o login ${a.label}?`, "Os equipamentos e OS lidos desta sede saem do Bilhetador. Nada muda no site da Futura.", "Excluir", async () => {
            await api(`/api/v1/vendor-portal/accounts/${a.id}`, { method: "DELETE" }); toast("Login excluído."); render(); }, true) }, "Excluir") : null) },
      ], accounts, "Cadastre o login de cada sede no site da Futura para pedir toner, enviar leituras e acompanhar as OS daqui."));
    const ordersCard = accounts.length ? card(`Ordens de serviço no portal (${int(orders.length)})`, null,
      table([
        { t: "OS", v: (o) => h("div", {}, h("strong", {}, `#${o.number}`), h("div", { class: "muted small" }, o.created_at ? fmtDateTime.format(new Date(o.created_at)) : "")) },
        { t: "Situação", v: (o) => pill(ORDER_PILL[o.status] || "neutral", o.status_label) },
        { t: "Equipamento", cls: "doc", v: (o) => h("div", {}, h("strong", {}, o.printer || o.model || "—"),
          h("div", { class: "muted small" }, [o.printer ? o.model : null, o.location, o.account].filter(Boolean).join(" · "))) },
        { t: "Chamado", v: (o) => (o.ticket_id ? h("button", { class: "btn sm", onclick: () => ticketDetail(o.ticket_id).catch((e) => toast(e.message, true)) }, o.ticket) : h("span", { class: "muted small" }, "—")) },
        { t: "", cls: "actions", v: (o) => (o.url ? h("a", { class: "btn sm", href: o.url, target: "_blank", rel: "noopener noreferrer" }, "Ver ↗") : null) },
      ], orders, "Nenhuma OS no período.")) : null;
    const vendorCard = card(`Fornecedores (${vendors.length})`, can("gerir_impressoras") ? h("button", { class: "btn sm", onclick: () => vendorEditor(null, render) }, "Novo fornecedor") : null,
      table([
        { t: "Fornecedor", v: (v) => h("div", {}, h("strong", {}, v.name), h("div", { class: "muted small" }, [v.contract && `contrato ${v.contract}`, v.phone].filter(Boolean).join(" · "))) },
        { t: "E-mail de chamados", v: (v) => h("div", { class: "wrap-cell" }, v.support_email || h("span", { class: "neg" }, "não cadastrado"), v.cc_emails ? h("div", { class: "muted small" }, `cópia: ${v.cc_emails}`) : null) },
        { t: "SLA", v: (v) => (v.sla_hours ? `${v.sla_hours} h` : "—") },
        { t: "Em aberto", r: true, v: (v) => int(v.open_tickets) },
        { t: "", cls: "actions", v: (v) => h("div", { class: "toolbar" },
          v.portal_url ? h("a", { class: "btn sm", href: v.portal_url, target: "_blank", rel: "noopener noreferrer" }, "Portal ↗") : null,
          can("gerir_impressoras") ? h("button", { class: "btn sm", onclick: () => vendorEditor(v, render) }, "Editar") : null) },
      ], vendors, "Cadastre a Futura Digital com o e-mail de abertura de chamados para os pedidos saírem por e-mail."));
    return [
      h("div", { class: "grid kpis" },
        kpi("Em aberto", int(d.open), h("span", { class: "delta flat" }, "aguardando o fornecedor")),
        kpi("Urgentes", int(d.urgent_open), h("span", { class: "delta flat" }, "em aberto")),
        kpi("SLA estourado", int(d.sla_breached), h("span", { class: "delta flat" }, "acima do prazo do contrato")),
        kpi("Tempo médio", d.avg_hours == null ? "—" : hoursText(d.avg_hours), h("span", { class: "delta flat" }, "até resolver, no período"))),
      card(`Chamados (${int(d.tickets.length)})`, h("div", { class: "toolbar" },
        manage ? h("button", { class: "btn primary sm", onclick: () => ticketDialog({}, render) }, "Novo chamado") : null,
        exportMenu((f) => `/api/v1/tickets/export?fmt=${f}&${qs}`)),
        table([
          { t: "Protocolo", v: (t) => h("div", {}, h("strong", {}, t.protocol), h("div", { class: "muted small" }, fmtDateTime.format(new Date(t.opened_at)))) },
          { t: "Chamado", cls: "doc", v: (t) => h("div", {}, h("strong", {}, t.title), h("div", { class: "muted small" },
            [TICKET_KIND[t.kind], t.printer, t.serial_number && `série ${t.serial_number}`, t.vendor].filter(Boolean).join(" · "))) },
          { t: "Situação", v: (t) => h("div", {}, ticketPill(t), t.priority === "urgente" ? h("div", {}, pill("sev-critico", "Urgente")) : null) },
          { t: "Tempo", v: (t) => h("span", { class: t.sla_breached && !["resolvido", "cancelado"].includes(t.status) ? "neg" : "" }, hoursText(t.hours_open)) },
          { t: "Fornecedor", v: (t) => t.vendor_ref || h("span", { class: "muted small" }, "sem protocolo") },
        ], d.tickets, st.state === "abertos" ? "Nenhum chamado em aberto." : "Nenhum chamado com esses filtros.",
        { onRow: (t) => ticketDetail(t.id).catch((e) => toast(e.message, true)) })),
      portalCard,
      ...(ordersCard ? [ordersCard] : []),
      vendorCard,
    ];
  });
}

/* ---------- destinatários de alertas: assuntos, gravidade e horário ---------- */
const WEEKDAYS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"];
function scheduleText(r) {
  const d = [...(r.days || [])].sort((a, b) => a - b);
  const key = d.join(",");
  const days = key === "0,1,2,3,4,5,6" ? "Todos os dias" : key === "0,1,2,3,4" ? "Seg a Sex" : key === "5,6" ? "Fim de semana" : d.map((x) => WEEKDAYS[x]).join(", ");
  const allDay = (r.hour_start === 0 && r.hour_end === 24) || r.hour_start === r.hour_end;
  const hours = allDay ? "24 h" : `${r.hour_start}h às ${r.hour_end === 24 ? "24" : r.hour_end}h`;
  const sev = r.min_severity === "critico" ? "só críticos" : "atenção e críticos";
  const out = `${days}, ${hours} · ${sev}`;
  const limited = !allDay || key !== "0,1,2,3,4,5,6";
  return limited && r.critical_anytime ? `${out} · crítico a qualquer hora` : out;
}
function recipientDialog(r, onDone) {
  const isNew = !r;
  const err = h("p", { class: "form-error", role: "alert" });
  const field = (label, input, hint) => h("label", {}, label, input, hint ? h("small", { class: "hint" }, hint) : null);
  const check = (label, checked, hint) => {
    const input = h("input", { type: "checkbox", checked });
    return [input, h("label", { class: "check" }, input, h("span", {}, label, hint ? h("small", { class: "hint" }, hint) : null))];
  };
  const mode = h("select", {}, h("option", { value: "one" }, "Um e-mail"), h("option", { value: "many" }, "Vários e-mails de uma vez"));
  const email = h("input", { type: "email", value: r?.email || "", maxlength: 255, disabled: !isNew, placeholder: "nome@unimedsaocarlos.com.br" });
  const emails = h("textarea", { rows: 4, maxlength: 8000, placeholder: "Um por linha, ou separados por vírgula ou ponto e vírgula" });
  const name = h("input", { value: r?.name || "", maxlength: 128, placeholder: "Equipe TI, Almoxarifado, Plantão..." });
  const oneBox = h("div", { class: "form-grid" }, field("E-mail", email), field("Nome / equipe", name));
  const manyBox = h("div", { hidden: true }, field("E-mails", emails, "Os já cadastrados são ignorados. Todos recebem as mesmas opções abaixo."));
  mode.onchange = () => { oneBox.hidden = mode.value === "many"; manyBox.hidden = mode.value !== "many"; };
  const topics = TOPICS.map(([k, l]) => [k, ...check(l, r ? r.topics.includes(k) : true)]);
  const sev = h("select", {}, h("option", { value: "atencao", selected: r?.min_severity !== "critico" }, "Atenção e críticos"),
    h("option", { value: "critico", selected: r?.min_severity === "critico" }, "Somente críticos"));
  const days = new Set(r?.days ?? [0, 1, 2, 3, 4, 5, 6]);
  const dayBtns = WEEKDAYS.map((label, i) => {
    const b = h("button", { type: "button", class: `daychip${days.has(i) ? " on" : ""}`, "aria-pressed": String(days.has(i)) }, label);
    b.onclick = () => { days.has(i) ? days.delete(i) : days.add(i); b.classList.toggle("on", days.has(i)); b.setAttribute("aria-pressed", String(days.has(i))); };
    return b;
  });
  const setDays = (list) => { days.clear(); list.forEach((d) => days.add(d)); dayBtns.forEach((b, i) => { b.classList.toggle("on", days.has(i)); b.setAttribute("aria-pressed", String(days.has(i))); }); };
  const hourOpts = (sel, from, to) => Array.from({ length: to - from + 1 }, (_, i) => from + i).map((x) => h("option", { value: x, selected: x === sel }, `${String(x).padStart(2, "0")}:00`));
  const hStart = h("select", {}, hourOpts(r?.hour_start ?? 0, 0, 23));
  const hEnd = h("select", {}, hourOpts(r?.hour_end ?? 24, 1, 24));
  const presets = h("div", { class: "toolbar" },
    h("button", { type: "button", class: "btn sm", onclick: () => { setDays([0, 1, 2, 3, 4, 5, 6]); hStart.value = 0; hEnd.value = 24; } }, "24 h todos os dias"),
    h("button", { type: "button", class: "btn sm", onclick: () => { setDays([0, 1, 2, 3, 4]); hStart.value = 7; hEnd.value = 19; } }, "Horário comercial"),
    h("button", { type: "button", class: "btn sm", onclick: () => { setDays([0, 1, 2, 3, 4, 5, 6]); hStart.value = 19; hEnd.value = 7; } }, "Plantão noturno"));
  const [critAny, critAnyRow] = check("Alertas críticos chegam a qualquer hora", r ? r.critical_anytime : true, "Fora do horário, só o que for crítico é enviado; o resto espera o próximo horário.");
  const [active, activeRow] = check("Recebe e-mails", r ? r.active : true);
  const dlg = h("dialog", { class: "modal" });
  const save = async (e) => {
    e.preventDefault(); err.textContent = "";
    const body = { topics: topics.filter((t) => t[1].checked).map((t) => t[0]), min_severity: sev.value, days: [...days].sort(),
      hour_start: Number(hStart.value), hour_end: Number(hEnd.value), critical_anytime: critAny.checked, active: active.checked };
    if (!body.topics.length) { err.textContent = "Marque ao menos um assunto."; return; }
    if (!body.days.length) { err.textContent = "Escolha ao menos um dia."; return; }
    const btn = form.querySelector("button.primary"); btn.disabled = true;
    try {
      if (isNew && mode.value === "many") {
        const res = await api("/api/v1/alerts/recipients/bulk", { method: "POST", body: { ...body, emails: emails.value } });
        toast(`${res.created.length} destinatário(s) cadastrado(s)${res.skipped.length ? `, ${res.skipped.length} já existia(m)` : ""}.`);
      } else if (isNew) {
        await api("/api/v1/alerts/recipients", { method: "POST", body: { ...body, email: email.value.trim(), name: name.value.trim() || null } });
        toast("Destinatário salvo.");
      } else {
        await api(`/api/v1/alerts/recipients/${r.id}`, { method: "PATCH", body: { ...body, name: name.value.trim() || null } });
        toast("Destinatário salvo.");
      }
      dlg.close(); onDone?.();
    } catch (er) { err.textContent = er.message; btn.disabled = false; }
  };
  const form = h("form", { class: "modal-body", onsubmit: save },
    h("h2", {}, isNew ? "Novo destinatário" : `Editar ${r.email}`),
    isNew ? field("Cadastrar", mode) : null, oneBox, manyBox,
    h("fieldset", { class: "fs" }, h("legend", {}, "Assuntos"), h("div", { class: "check-grid" }, ...topics.map((t) => t[2]))),
    h("fieldset", { class: "fs" }, h("legend", {}, "Quando recebe"),
      field("Gravidade mínima", sev),
      h("div", { class: "days", role: "group", "aria-label": "Dias da semana" }, ...dayBtns),
      h("div", { class: "form-grid" }, field("Das", hStart), field("Até", hEnd, "Se o início for maior que o fim, vira a noite (ex.: 19h às 7h).")),
      presets, critAnyRow),
    activeRow, err,
    h("div", { class: "modal-actions" }, h("button", { type: "button", class: "btn", onclick: () => dlg.close() }, "Cancelar"),
      h("button", { class: "btn primary" }, "Salvar")));
  dlg.append(form);
  dlg.addEventListener("close", () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
  (isNew ? email : name).focus();
}
async function alertRulesEditor(onDone) {
  const c = await api("/api/v1/alerts/config");
  openModal("Regras de envio dos alertas", [
    { name: "interval_minutes", label: "Verificar a cada (minutos)", type: "number", min: 1, value: c.interval_minutes, required: true, hint: "De quanto em quanto tempo o sistema procura problemas novos." },
    { name: "reminder_hours", label: "Repetir o aviso a cada (horas)", type: "number", min: 1, value: c.reminder_hours, required: true, hint: "Enquanto o problema continuar e ninguém reconhecer. Agravamento avisa na hora." },
    { name: "supply_warn_pct", label: "Toner em atenção abaixo de (%)", type: "number", min: 1, value: c.supply_warn_pct, required: true },
    { name: "supply_crit_pct", label: "Toner crítico abaixo de (%)", type: "number", min: 0, value: c.supply_crit_pct, required: true },
  ], { intro: c.source === "env" ? "Hoje valem os valores do .env. Ao salvar, passam a valer estes." : null,
    onSubmit: async (v) => { await api("/api/v1/alerts/config", { method: "PUT", body: v }); toast("Regras salvas."); onDone?.(); } });
}

/* ---------- servidor de e-mail (SMTP) pelo painel ---------- */
const SMTP_PRESETS = {
  gmail: { label: "Gmail / Google Workspace", host: "smtp.gmail.com", port: 587, security: "starttls", hint: "Use uma senha de app (Conta Google > Segurança > Senhas de app). A senha normal é recusada." },
  m365: { label: "Microsoft 365 / Outlook", host: "smtp.office365.com", port: 587, security: "starttls", hint: "Ative o SMTP autenticado na caixa: Admin Center > Usuários > a conta > Email > Gerenciar aplicativos de e-mail." },
  relay: { label: "Exchange local / relay interno", host: "", port: 25, security: "none", hint: "Sem usuário e senha: libere o IP do servidor do Bilhetador no conector de recebimento." },
  other: { label: "Outro provedor", host: "", port: 587, security: "starttls", hint: "Porta 587 com STARTTLS ou 465 com SSL." },
};
async function smtpEditor(onDone) {
  const cur = await api("/api/v1/smtp");
  const err = h("p", { class: "form-error", role: "alert" });
  const ok = h("p", { class: "form-ok", role: "status" });
  const field = (label, input, hint) => h("label", {}, label, input, hint ? h("small", { class: "hint" }, hint) : null);
  const guess = /gmail|google/.test(cur.host) ? "gmail" : /office365|outlook/.test(cur.host) ? "m365" : cur.host ? "other" : "gmail";
  const presetHint = h("small", { class: "hint" }, SMTP_PRESETS[guess].hint);
  const preset = h("select", { name: "preset" }, Object.entries(SMTP_PRESETS).map(([k, p]) => h("option", { value: k, selected: k === guess }, p.label)));
  const host = h("input", { name: "host", value: cur.host || SMTP_PRESETS[guess].host, required: true, placeholder: "smtp.gmail.com", autocomplete: "off", maxlength: 255 });
  const port = h("input", { name: "port", type: "number", min: 1, max: 65535, value: cur.port || 587, required: true });
  const sec = h("select", { name: "security" }, [["starttls", "STARTTLS (porta 587)"], ["ssl", "SSL/TLS (porta 465)"], ["none", "Nenhuma (relay interno, porta 25)"]]
    .map(([v, l]) => h("option", { value: v, selected: v === (cur.security || "starttls") }, l)));
  const user = h("input", { name: "username", value: cur.username || "", placeholder: "conta@unimedsaocarlos.com.br", autocomplete: "off", maxlength: 255 });
  const pass = h("input", { name: "password", type: "password", autocomplete: "new-password", maxlength: 512,
    placeholder: cur.has_password && cur.source === "painel" ? "•••••••• (deixe vazio para manter)" : "senha ou senha de app" });
  const fromMatch = /^"?([^"<]*)"?\s*<([^>]+)>$/.exec(cur.from_addr || "");
  const fromName = h("input", { name: "from_name", value: fromMatch ? fromMatch[1].trim() : "Bilhetador TI", maxlength: 120 });
  const fromAddr = h("input", { name: "from_addr", type: "email", value: fromMatch ? fromMatch[2] : (cur.from_addr || ""), required: true, placeholder: "mesmo e-mail da conta", maxlength: 255 });
  const testTo = h("input", { name: "test_to", type: "email", value: state.me?.email || "", placeholder: "seu e-mail para receber o teste", maxlength: 255 });
  preset.onchange = () => {
    const p = SMTP_PRESETS[preset.value];
    if (p.host) host.value = p.host;
    port.value = p.port; sec.value = p.security; presetHint.textContent = p.hint;
    if (preset.value === "relay") { user.value = ""; pass.value = ""; }
  };
  sec.onchange = () => { if (sec.value === "ssl" && port.value === "587") port.value = 465; if (sec.value === "starttls" && port.value === "465") port.value = 587; };
  user.oninput = () => { if (!fromAddr.dataset.touched && user.value.includes("@")) fromAddr.value = user.value; };
  fromAddr.oninput = () => { fromAddr.dataset.touched = "1"; };
  const body = () => ({ host: host.value.trim(), port: Number(port.value), security: sec.value, username: user.value.trim() || null,
    password: pass.value || null, from_addr: fromAddr.value.trim(), from_name: fromName.value.trim() || null });
  const busy = (on) => dlg.querySelectorAll("button").forEach((b) => { b.disabled = on; });
  const run = async (fn) => {
    err.textContent = ""; ok.textContent = "";
    if (!form.reportValidity()) return;
    busy(true);
    try { await fn(); } catch (e) { ok.textContent = ""; err.textContent = e.message; } finally { busy(false); }
  };
  const test = () => run(async () => {
    if (!testTo.value) { testTo.focus(); throw new Error("Informe um e-mail para receber o teste."); }
    ok.textContent = "Conectando ao servidor…";
    const r = await api("/api/v1/smtp/test", { method: "POST", body: { to: testTo.value.trim(), config: body() } });
    ok.textContent = `Funcionou. E-mail de teste enviado para ${r.to}. Confira a caixa de entrada e o spam, depois clique em Salvar.`;
  });
  const save = () => run(async () => {
    await api("/api/v1/smtp", { method: "PUT", body: body() });
    toast("Servidor de e-mail salvo. Os alertas já usam esta configuração.");
    dlg.close(); onDone?.();
  });
  const remove = () => run(async () => {
    await api("/api/v1/smtp", { method: "DELETE" });
    toast("Configuração do painel removida."); dlg.close(); onDone?.();
  });
  const dlg = h("dialog", { class: "modal" });
  const form = h("form", { class: "modal-body", onsubmit: (e) => { e.preventDefault(); save(); } },
    h("h2", {}, "Servidor de e-mail (SMTP)"),
    h("p", { class: "muted" }, "Usado nos alertas e nos relatórios agendados. A senha é guardada criptografada e nunca volta para a tela.",
      cur.source === "env" ? " Hoje vale a configuração do .env; ao salvar aqui, esta passa a valer." : ""),
    cur.password_unreadable ? h("p", { class: "form-error" }, "A senha salva não pode ser lida (a SECRET_KEY mudou). Informe a senha de novo.") : null,
    field("Provedor", preset), presetHint,
    h("div", { class: "form-grid" }, field("Servidor SMTP", host), field("Porta", port)),
    field("Segurança", sec),
    h("div", { class: "form-grid" }, field("Usuário (login)", user, "Vazio para relay sem autenticação"), field("Senha", pass)),
    h("div", { class: "form-grid" }, field("Nome do remetente", fromName), field("E-mail do remetente", fromAddr, "Normalmente igual ao usuário")),
    h("div", { class: "test-row" }, field("Enviar teste para", testTo), h("button", { type: "button", class: "btn", onclick: test }, "Testar conexão")),
    ok, err,
    h("div", { class: "modal-actions" },
      cur.source === "painel" ? h("button", { type: "button", class: "btn danger", style: "margin-right:auto", onclick: remove }, "Remover do painel") : null,
      h("button", { type: "button", class: "btn", onclick: () => dlg.close() }, "Cancelar"),
      h("button", { class: "btn primary" }, "Salvar")));
  dlg.append(form);
  dlg.addEventListener("close", () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
  host.focus();
}

async function viewAlerts() {
  const [a, recipients] = await Promise.all([api("/api/v1/alerts"), api("/api/v1/alerts/recipients")]);
  const reload = () => render();
  const recipientEditor = (r) => recipientDialog(r, reload);
  const act = async (path, okMsg, body) => {
    try { const r = await api(path, { method: "POST", body }); toast(okMsg(r)); reload(); } catch (err) { toast(err.message, true); }
  };
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Texto do alerta ou e-mail", wide: true },
    { key: "severity", label: "Gravidade", type: "select", options: opt("Todas", [["critico", "Crítico"], ["atencao", "Atenção"]]) },
    { key: "topic", label: "Assunto", type: "select", options: opt("Todos", TOPICS) },
    { key: "ack", label: "Tratamento", type: "select", options: [["", "Todos"], ["0", "Sem dono (não reconhecidos)"], ["1", "Reconhecidos"]] },
    { key: "rstate", label: "Destinatários", type: "select", options: [["", "Ativos e pausados"], ["1", "Somente ativos"], ["0", "Somente pausados"]] },
  ];
  const hst = fs("alertas-hist");
  hst.days ||= "30";
  const historyCard = card("Histórico de ocorrências", null, ...(await withFilters([
    { key: "days", label: "Período", type: "select", sort: true, def: "30", options: [["7", "7 dias"], ["30", "30 dias"], ["90", "90 dias"], ["365", "12 meses"]] },
    { key: "state", label: "Situação", type: "select", options: [["", "Abertas e resolvidas"], ["open", "Em aberto"], ["resolved", "Resolvidas"]] },
    { key: "topic", label: "Tipo", type: "select", options: opt("Todos", TOPICS) },
    { key: "severity", label: "Gravidade", type: "select", options: opt("Todas", [["critico", "Crítico"], ["atencao", "Atenção"]]) },
    { key: "q", label: "Buscar", placeholder: "Impressora, item, servidor…" },
  ], hst, async () => {
    const params = (extra = {}) => new URLSearchParams(clean({ days: hst.days, state: hst.state, topic: hst.topic, severity: hst.severity, q: hst.q, ...extra }));
    const rows = await api(`/api/v1/alerts/history?${params()}`);
    const resolved = rows.filter((r) => r.resolved_at);
    const mttr = resolved.length ? Math.round(resolved.reduce((t, r) => t + r.duration_min, 0) / resolved.length) : null;
    return [h("div", { class: "toolbar hist-head" },
      h("span", { class: "muted small" }, `${int(rows.length)} ocorrência(s) · ${int(rows.length - resolved.length)} em aberto · tempo médio até resolver: ${mttr == null ? "—" : dur(mttr)}`),
      exportMenu((f) => `/api/v1/alerts/history/export?${params({ fmt: f })}`, "Exportar histórico")),
    table([
      { t: "Abertura", v: (r) => fmtDateTime.format(new Date(r.opened_at)) },
      { t: "Ocorrência", cls: "doc", v: (r) => h("div", {}, h("strong", {}, r.title), h("div", { class: "muted small" }, r.topic_label)) },
      { t: "Gravidade", v: (r) => pill(`sev-${r.severity}`, SEV[r.severity]) },
      { t: "Duração", v: (r) => (r.resolved_at ? h("div", {}, dur(r.duration_min), h("div", { class: "muted small" }, `resolvida ${fmtDateTime.format(new Date(r.resolved_at))}`)) : h("strong", { class: "neg" }, `aberta há ${dur(r.duration_min)}`)) },
      { t: "Tratamento", v: (r) => (r.acknowledged_by ? h("div", {}, r.acknowledged_by, r.ack_comment ? h("div", { class: "muted small" }, r.ack_comment) : null) : h("span", { class: "muted" }, "—")) },
    ], rows, "Nenhuma ocorrência no período. O histórico começa a ser gravado pela verificação automática de alertas.",
    { onRow: (r) => (r.ref_kind === "printer" ? printerHealth(r.ref_id) : r.ref_kind === "item" ? itemDetail(r.ref_id) : Promise.resolve()).catch((e) => toast(e.message, true)) })];
  })));
  const build = (st) => {
  const alerts = a.alerts.filter((x) => has(`${x.title} ${x.detail}`, st.q) && (!st.severity || x.severity === st.severity) && (!st.topic || x.topic === st.topic)
    && (!st.ack || !!x.acknowledged_at === (st.ack === "1")));
  const recips = recipients.filter((r) => has(`${r.email} ${r.name}`, st.q) && (!st.topic || r.topics.includes(st.topic)) && (!st.rstate || r.active === (st.rstate === "1")));
  const banner = a.critical ? h("div", { class: "banner critico" }, h("strong", {}, `${a.critical} alerta(s) crítico(s)`), a.warning ? ` e ${a.warning} de atenção.` : ".")
    : a.warning ? h("div", { class: "banner atencao" }, h("strong", {}, `${a.warning} alerta(s) de atenção.`))
    : h("div", { class: "banner ok" }, h("strong", {}, "Tudo certo."), " Nenhum alerta ativo no momento.");
  const openA = (x) => alertDetail(x, reload);
  const alertCard = (x) => h("article", { class: `alert-card ${x.severity} clickable${x.acknowledged_at ? " acked" : ""}`, tabindex: "0", role: "button",
      title: "Ver detalhes", onclick: () => openA(x), onkeydown: (e) => { if (e.key === "Enter") openA(x); } },
      h("div", { class: "alert-tag" }, SEV[x.severity]),
      h("div", { class: "alert-body" },
        h("div", { class: "alert-meta" }, h("span", {}, x.topic_label || x.topic), x.first_seen ? h("span", {}, `desde ${ago(x.first_seen)}`) : null,
          x.acknowledged_at ? h("span", { class: "acked-by" }, `✓ ${x.acknowledged_by}${x.ack_comment ? ": " + x.ack_comment : ""}`) : null),
        h("strong", {}, x.title), x.detail ? h("p", {}, x.detail) : null,
        x.action ? h("p", { class: "alert-action" }, h("b", {}, "O que fazer: "), x.action) : null,
        x.lines?.length ? h("ul", {}, ...x.lines.slice(0, 5).map((l) => h("li", {}, l)), x.lines.length > 5 ? h("li", { class: "muted" }, `e mais ${x.lines.length - 5}…`) : null) : null),
      h("span", { class: "alert-go", "aria-hidden": "true" }, "›"));
  const shown = 10;
  const active = recipients.filter((r) => r.active).length;
  const goMail = () => document.getElementById("alertas-email")?.scrollIntoView({ behavior: "smooth", block: "start" });
  const mailBar = h("div", { class: `mail-bar ${a.smtp_configured && active ? "ok" : "pending"}` },
    h("div", {},
      h("strong", {}, "Envio por e-mail: "),
      a.smtp_configured ? pill("sev-ok", "SMTP configurado") : pill("sev-critico", "SMTP não configurado"), " ",
      active ? pill("sev-ok", `${active} destinatário(s) ativo(s)`) : pill("sev-atencao", "nenhum destinatário"),
      h("div", { class: "muted small" }, !a.smtp_configured ? "Os alertas aparecem só aqui no painel até o servidor de e-mail ser configurado."
        : !active ? "Cadastre quem deve receber os alertas." : `Servidor ${a.smtp_host}. Verifica a cada ${a.rules.interval_minutes} min; repete a cada ${a.rules.reminder_hours} h até resolver ou reconhecer.`)),
    h("div", { class: "toolbar" },
      can("gerir_acessos") ? h("button", { class: `btn sm${a.smtp_configured ? "" : " primary"}`, onclick: () => smtpEditor(reload) }, a.smtp_configured ? "Configurar SMTP" : "Configurar e-mail (SMTP)") : null,
      can("gerir_alertas") ? h("button", { class: `btn sm${a.smtp_configured ? " primary" : ""}`, onclick: () => recipientEditor(null) }, "Novo destinatário") : null,
      can("gerir_alertas") && a.smtp_configured ? h("button", { class: "btn sm", onclick: () => act("/api/v1/alerts/test", (r) => `E-mail de teste enviado para ${r.sent} destinatário(s).`, {}) }, "E-mail de teste") : null,
      h("button", { class: "btn sm", onclick: goMail }, "Ver configuração")));
  return [
    h("div", { class: "grid kpis" },
      kpi("Críticos", int(a.critical), h("span", { class: "delta flat" }, "precisam de ação imediata")),
      kpi("Atenção", int(a.warning), h("span", { class: "delta flat" }, "programar tratamento")),
      kpi("Reconhecidos", int(a.acknowledged || 0), h("span", { class: "delta flat" }, "alguém já está tratando")),
      kpi("Resolvidos em 7 dias", int(a.resolved_7d || 0), h("span", { class: "delta flat" }, "ocorrências encerradas"))),
    mailBar,
    banner,
    h("div", { class: "alert-list" }, ...alerts.slice(0, shown).map(alertCard)),
    alerts.length > shown ? h("div", { class: "toolbar center" }, h("button", { class: "btn", onclick: (e) => {
      const list = e.target.closest(".toolbar").previousElementSibling;
      alerts.slice(shown).forEach((x) => list.append(alertCard(x)));
      e.target.closest(".toolbar").remove();
    } }, `Mostrar todos os ${alerts.length} alertas`)) : null,
    historyCard,
    h("div", { id: "alertas-email" }),
    card("E-mail de alertas", can("gerir_alertas") ? h("div", { class: "toolbar" },
      can("gerir_acessos") ? h("button", { class: "btn sm", onclick: () => smtpEditor(reload) }, "Configurar SMTP") : null,
      h("button", { class: "btn sm", onclick: () => alertRulesEditor(reload) }, "Regras de envio"),
      h("button", { class: "btn sm", onclick: () => act("/api/v1/alerts/run", (r) => `Verificação concluída: ${r.alerts ?? 0} alerta(s) ativos, ${r.emails ?? 0} e-mail(s) enviado(s).`) }, "Verificar e enviar agora"),
      h("button", { class: "btn sm", onclick: () => act("/api/v1/alerts/test", (r) => `E-mail de teste enviado para ${r.sent} destinatário(s).`, {}) }, "Enviar e-mail de teste")) : null,
    h("p", {}, a.smtp_configured ? pill("sev-ok", "SMTP configurado") : pill("sev-critico", "SMTP não configurado"), " ",
      h("span", { class: "muted small" }, a.smtp_configured ? `Servidor ${a.smtp_host} (${a.smtp_source === "painel" ? "configurado pelo painel" : "definido no .env"}). ` : "Clique em Configurar SMTP para informar o servidor de e-mail. ",
        `Verifica a cada ${a.rules.interval_minutes} min e repete a cada ${a.rules.reminder_hours} h. Toner: atenção ≤ ${a.thresholds.warn}%, crítico ≤ ${a.thresholds.crit}%.`))),
    card("Destinatários", can("gerir_alertas") ? h("button", { class: "btn primary sm", onclick: () => recipientEditor(null) }, "Novo destinatário") : null, table([
      { t: "E-mail", v: (r) => h("div", {}, h("strong", {}, r.email), h("div", { class: "muted small" }, r.name || "")) },
      { t: "Assuntos", v: (r) => h("span", { class: "wrap-cell" }, r.topics.length === TOPICS.length ? "Todos os assuntos"
        : r.topics.map((k) => TOPICS.find((t) => t[0] === k)?.[1] || k).join(", ") || "—") },
      { t: "Quando recebe", v: (r) => h("span", { class: "wrap-cell small" }, scheduleText(r)) },
      { t: "Situação", v: (r) => pill(r.active ? "sev-ok" : "sev-desconhecido", r.active ? "Ativo" : "Pausado") },
      { t: "", cls: "actions", v: (r) => (can("gerir_alertas") ? h("div", { class: "toolbar" },
        h("button", { class: "btn sm", onclick: () => recipientEditor(r) }, "Editar"),
        h("button", { class: "btn danger sm", onclick: () => confirmBox("Remover destinatário", `Remover ${r.email}?`, "Remover", async () => {
          await api(`/api/v1/alerts/recipients/${r.id}`, { method: "DELETE" }); toast("Removido."); reload(); }, true) }, "Remover")) : null) },
    ], recips, "Nenhum destinatário encontrado. Cadastre quem deve receber os alertas por e-mail.")),
  ];
  };
  return withFilters(defs, fs("alertas"), build);
}

/* ---------- acessos e permissões ---------- */
async function viewAccess() {
  const [meta, accounts, depts] = await Promise.all([api("/api/v1/access/meta"), api("/api/v1/access/accounts"), api("/api/v1/departments")]);
  const permLabel = Object.fromEntries(meta.permissions.map((p) => [p.key, p.label]));
  const roleOf = Object.fromEntries(meta.roles.map((r) => [r.key, r]));
  const deptName = Object.fromEntries(depts.map((d) => [d.id, d.name]));
  const reload = () => render();

  const editor = (a) => {
    openModal(a ? `Editar acesso de ${a.username}` : "Novo acesso ao painel", [
      { name: "username", label: "Login", value: a?.username, required: true, max: 128, disabled: !!a, placeholder: "nome.sobrenome", hint: "Mesmo login do AD quando a autenticação for AD" },
      { name: "display_name", label: "Nome", value: a?.display_name, max: 255 },
      { name: "email", label: "E-mail", type: "email", value: a?.email, max: 255 },
      { name: "auth", label: "Autenticação", type: "select", value: a?.auth || "ad", options: [["ad", "Active Directory (senha da rede)"], ["local", "Local (senha do painel)"]] },
      ...(a ? [] : [{ name: "password", label: "Senha (só para login local)", type: "password", max: 128, hint: "Mínimo de 10 caracteres" }]),
      { name: "role", label: "Perfil", type: "select", value: a?.role || "consulta", options: meta.roles.map((r) => [r.key, r.label]), hint: "Escolha Personalizado para marcar as permissões uma a uma" },
      ...meta.permissions.map((p) => ({ name: `p_${p.key}`, label: p.label, type: "checkbox", value: (a ? a.permissions : roleOf.consulta.permissions).includes(p.key) })),
      ...depts.map((d) => ({ name: `d_${d.id}`, label: `Setor: ${d.name}`, type: "checkbox", value: a?.department_ids.includes(d.id) })),
      { name: "active", label: "Acesso ativo", type: "checkbox", value: a ? a.active : true },
    ], { intro: "Setores marcados limitam o que a pessoa vê (usuários, impressões e cotas). Nenhum setor marcado = todos.",
      onSubmit: async (v) => {
        const body = { display_name: v.display_name, email: v.email, auth: v.auth, role: v.role, active: v.active,
          permissions: meta.permissions.map((p) => p.key).filter((k) => v[`p_${k}`]),
          department_ids: depts.map((d) => d.id).filter((id) => v[`d_${id}`]) };
        if (!a) {
          if (!/^[A-Za-z0-9._@-]{2,128}$/.test(v.username || "")) throw new Error("Login: use só letras sem acento, números, ponto, hífen, _ e @, sem espaços (ex.: nome.sobrenome).");
          if (v.auth === "local" && (v.password || "").length < 10) throw new Error("Senha: para login local, informe uma senha com pelo menos 10 caracteres.");
          Object.assign(body, { username: v.username, password: v.auth === "local" ? v.password : null });
        }
        await api(a ? `/api/v1/access/accounts/${a.id}` : "/api/v1/access/accounts", { method: a ? "PATCH" : "POST", body });
        toast("Acesso salvo."); reload();
      } });
    // Perfil pronto marca as permissões dele e trava as caixas; Personalizado libera
    const dlg = [...document.querySelectorAll("dialog.modal")].pop();
    const role = dlg.querySelector('select[name="role"]');
    const sync = () => {
      const preset = roleOf[role.value];
      meta.permissions.forEach((p) => {
        const box = dlg.querySelector(`input[name="p_${p.key}"]`);
        if (role.value !== "personalizado") box.checked = preset.permissions.includes(p.key);
        box.disabled = role.value !== "personalizado";
      });
    };
    role.addEventListener("change", sync); sync();
    const first = dlg.querySelector(`input[name="p_${meta.permissions[0].key}"]`)?.closest("label");
    if (first) first.before(h("p", { class: "group-title" }, "Permissões"));
    const firstDept = depts.length ? dlg.querySelector(`input[name="d_${depts[0].id}"]`)?.closest("label") : null;
    if (firstDept) firstDept.before(h("p", { class: "group-title" }, "Escopo de setores"));
  };
  const setPassword = (a) => openModal(`Definir senha de ${a.username}`, [
    { name: "password", label: "Nova senha", type: "password", required: true, max: 128, hint: "Mínimo de 10 caracteres. A conta passa a usar login local." },
  ], { onSubmit: async (v) => { await api(`/api/v1/access/accounts/${a.id}/password`, { method: "POST", body: v }); toast("Senha definida."); reload(); } });

  const defs = [
    { key: "q", label: "Buscar", placeholder: "Login, nome ou e-mail", wide: true },
    { key: "role", label: "Perfil", type: "select", options: opt("Todos", meta.roles.map((r) => [r.key, r.label])) },
    { key: "perm", label: "Com a permissão", type: "select", options: opt("Qualquer", meta.permissions.map((p) => [p.key, p.label])) },
    { key: "auth", label: "Autenticação", type: "select", options: [["", "Todas"], ["ad", "Active Directory"], ["local", "Local"]] },
    { key: "active", label: "Situação", type: "select", options: [["", "Ativos e desativados"], ["1", "Somente ativos"], ["0", "Somente desativados"]] },
  ];
  return withFilters(defs, fs("acessos"), (st) => {
    const rows = accounts.filter((a) => has(`${a.username} ${a.display_name} ${a.email}`, st.q) && (!st.role || a.role === st.role)
      && (!st.perm || a.permissions.includes(st.perm)) && (!st.auth || a.auth === st.auth) && (!st.active || a.active === (st.active === "1")));
    return [
      h("div", { class: "card note" }, h("strong", {}, "Como funciona o acesso. "),
        "Quem tem conta aqui entra com as permissões definidas nela. Quem não tem conta, mas está nos grupos do AD configurados no servidor, continua entrando como Administrador ou Consulta. O administrador local do arquivo .env sempre tem acesso total."),
      card(`Acessos ao painel (${int(rows.length)})`, h("div", { class: "toolbar" },
        h("button", { class: "btn primary sm", onclick: () => editor(null) }, "Novo acesso"),
        exportMenu((f) => `/api/v1/access/accounts/export?fmt=${f}`, "Relatório de acessos")),
      table([
        { t: "Pessoa", v: (a) => h("div", {}, h("strong", {}, a.display_name || a.username), h("div", { class: "muted small" }, [a.username, a.email].filter(Boolean).join(" · "))) },
        { t: "Perfil", v: (a) => h("div", {}, pill(a.role === "admin" ? "cor" : "neutral", roleOf[a.role]?.label || a.role), h("div", { class: "muted small" }, a.auth === "ad" ? "Login do AD" : "Login local")) },
        { t: "Permissões", v: (a) => h("div", { class: "perm-list" }, a.permissions.length ? a.permissions.map((p) => h("span", { class: "chip", title: permLabel[p] }, permLabel[p])) : h("span", { class: "muted" }, "Nenhuma")) },
        { t: "Setores", v: (a) => (a.department_ids.length ? a.department_ids.map((id) => deptName[id] || id).join(", ") : h("span", { class: "muted" }, "Todos")) },
        { t: "Último login", v: (a) => (a.last_login_at ? fmtDateTime.format(new Date(a.last_login_at)) : "nunca") },
        { t: "Situação", v: (a) => pill(a.active ? "online" : "neutral", a.active ? "Ativo" : "Desativado") },
        { t: "", cls: "actions", v: (a) => h("div", { class: "toolbar" },
          h("button", { class: "btn sm", onclick: () => editor(a) }, "Editar"),
          h("button", { class: "btn sm", onclick: () => setPassword(a) }, "Senha"),
          h("button", { class: "btn danger sm", onclick: () => confirmBox("Excluir acesso", `Excluir o acesso de ${a.username}? A pessoa perde o acesso na hora.`, "Excluir",
            async () => { await api(`/api/v1/access/accounts/${a.id}`, { method: "DELETE" }); toast("Acesso excluído."); reload(); }, true) }, "Excluir")) },
      ], rows, "Nenhum acesso cadastrado com esses filtros.")),
    ];
  });
}

async function viewDepartments() {
  const depts = await api("/api/v1/departments");
  const reload = () => render();
  const editor = (d) => openModal(d ? `Editar ${d.name}` : "Novo setor", [
    { name: "name", label: "Nome do setor", value: d?.name, required: true, max: 128 },
    { name: "cost_center", label: "Centro de custo", value: d?.cost_center, max: 64 },
    { name: "monthly_page_quota", label: "Cota mensal do setor (páginas)", type: "number", min: 0, step: 1, value: d?.monthly_page_quota, hint: "Vazio = sem cota" },
  ], { onSubmit: async (v) => {
    await api(d ? `/api/v1/departments/${d.id}` : "/api/v1/departments", { method: d ? "PATCH" : "POST", body: v });
    toast("Setor salvo."); reload();
  } });
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Setor ou centro de custo", wide: true },
    { key: "quota", label: "Cota", type: "select", options: [["", "Com ou sem cota"], ["with", "Com cota"], ["without", "Sem cota"]] },
    { key: "cc", label: "Centro de custo", type: "select", options: [["", "Todos"], ["with", "Com centro de custo"], ["without", "Sem centro de custo"]] },
  ];
  return withFilters(defs, fs("setores"), (st) => deptsBody(depts.filter((d) => has(`${d.name} ${d.cost_center}`, st.q)
    && (!st.quota || (st.quota === "with") === (d.monthly_page_quota != null)) && (!st.cc || (st.cc === "with") === !!d.cost_center)), editor, reload));
}
function deptsBody(depts, editor, reload) {
  return card(`Setores (${int(depts.length)})`, h("div", { class: "toolbar" }, can("gerir_setores") ? h("button", { class: "btn primary sm", onclick: () => editor(null) }, "Novo setor") : null,
    exportMenu((f) => `/api/v1/departments/export?fmt=${f}`)), table([
    { t: "Setor", v: (d) => h("strong", {}, d.name) },
    { t: "Centro de custo", v: (d) => d.cost_center || "—" },
    { t: "Cota mensal (pág.)", r: true, v: (d) => (d.monthly_page_quota ? int(d.monthly_page_quota) : h("span", { class: "muted" }, "sem cota")) },
    { t: "", cls: "actions", v: (d) => (can("gerir_setores") ? h("div", { class: "toolbar" },
      h("button", { class: "btn sm", onclick: () => editor(d) }, "Editar"),
      h("button", { class: "btn danger sm", onclick: () => confirmBox("Excluir setor", `Excluir "${d.name}"? Os usuários ficam sem setor.`, "Excluir",
        async () => { await api(`/api/v1/departments/${d.id}`, { method: "DELETE" }); toast("Setor excluído."); reload(); }, true) }, "Excluir")) : null) },
  ], depts, "Nenhum setor encontrado. Eles são importados do AD ou criados aqui."));
}

async function viewServers() {
  const servers = await api("/api/v1/servers");
  const keyArea = h("div");
  const showKey = (r) => keyArea.replaceChildren(h("div", { class: "card", style: "box-shadow:none;border:1px solid var(--linha)" },
    h("p", {}, h("strong", {}, `Chave do agente para ${r.name}`), " · copie agora, ela não será exibida novamente."),
    h("div", { class: "keybox" }, r.api_key)));
  if (state.pendingKey) { showKey(state.pendingKey); state.pendingKey = null; }
  const form = can("gerir_servidores") ? h("form", { class: "toolbar", onsubmit: async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    try { const r = await api("/api/v1/servers", { method: "POST", body: { name: f.get("name"), description: f.get("description") || null } }); state.pendingKey = r; render(); }
    catch (err) { toast(err.message, true); }
  } }, h("input", { name: "name", placeholder: "PRINTSRV01", required: true, pattern: "[A-Za-z0-9._\\-]+" }),
    h("input", { name: "description", placeholder: "Descrição" }), h("button", { class: "btn primary sm" }, "Cadastrar servidor")) : null;
  const fresh = (x) => x.last_seen_at && Date.now() - new Date(x.last_seen_at).getTime() < 15 * 60000;
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Nome ou descrição", wide: true },
    { key: "online", label: "Situação", type: "select", options: [["", "Todos"], ["1", "Online"], ["0", "Sem contato"]] },
    { key: "ver", label: "Versão do agente", type: "select", options: opt("Todas", [...new Set(servers.map((x) => x.agent_version).filter(Boolean))].map((v) => [v, v])) },
  ];
  const filtered = await withFilters(defs, fs("servidores"), (st) => serversTable(servers.filter((x) => has(`${x.name} ${x.description}`, st.q)
    && (!st.online || fresh(x) === (st.online === "1")) && (!st.ver || x.agent_version === st.ver)), form, keyArea, showKey));
  return filtered;
}
function serversTable(servers, form, keyArea, showKey) {
  const root = card(`Servidores com agente (${int(servers.length)})`, h("div", { class: "toolbar" }, form, exportMenu((f) => `/api/v1/servers/export?fmt=${f}`)), table([
    { t: "Servidor", v: (x) => h("strong", {}, x.name) },
    { t: "Descrição", v: (x) => x.description || "—" },
    { t: "Agente", v: (x) => x.agent_version || "—" },
    { t: "Último contato", v: (x) => (x.last_seen_at ? fmtDateTime.format(new Date(x.last_seen_at)) : "nunca") },
    { t: "", v: (x) => (can("gerir_servidores") ? h("button", { class: "btn sm", onclick: async () => {
      try { showKey(await api(`/api/v1/servers/${x.id}/rotate-key`, { method: "POST" })); } catch (err) { toast(err.message, true); }
    } }, "Gerar nova chave") : null) },
  ], servers, "Nenhum servidor encontrado."), keyArea);
  return root;
}

async function viewAudit() {
  const actions = await api("/api/v1/audit/actions");
  const defs = [
    { key: "q", label: "Detalhe contém", placeholder: "Texto do detalhe", wide: true },
    { key: "actor", label: "Quem", placeholder: "login do administrador" },
    { key: "action", label: "Ação", type: "select", options: opt("Todas", actions.map((a) => [a.key, a.label])) },
    { key: "start", label: "De", type: "date" },
    { key: "end", label: "Até", type: "date" },
    { key: "limit", label: "Quantidade", type: "select", sort: true, options: [["100", "100 eventos"], ["300", "300 eventos"], ["1000", "1000 eventos"]] },
  ];
  const st = fs("auditoria");
  st.limit ||= "100";
  return withFilters(defs, st, async () => {
    const rows = await api(`/api/v1/audit?${new URLSearchParams(clean({ q: st.q, actor: st.actor, action: st.action, start: st.start, end: st.end, limit: st.limit }))}`);
    const params = (f) => new URLSearchParams(clean({ q: st.q, actor: st.actor, action: st.action, start: st.start, end: st.end, fmt: f }));
    return card(`Eventos (${int(rows.length)})`, h("div", { class: "toolbar" },
      h("button", { class: "btn primary sm", onclick: () => download(`/api/v1/audit/export?${params("pdf")}`) }, "Relatório PDF"),
      h("button", { class: "btn sm", onclick: () => download(`/api/v1/audit/export?${params("xlsx")}`) }, "Excel"),
      h("button", { class: "btn sm", onclick: () => download(`/api/v1/audit/export?${params("csv")}`) }, "CSV")),
    h("p", { class: "muted small" }, "Os relatórios incluem todos os eventos do filtro (não só os exibidos), um resumo por ação e o hash do conteúdo no rodapé do PDF."),
    table([
      { t: "Quando", v: (r) => fmtDateTime.format(new Date(r.at)) },
      { t: "Quem", v: (r) => h("strong", {}, r.actor) },
      { t: "Ação", v: (r) => pill(r.action === "login_falhou" ? "excedida" : r.action.endsWith("excluido") ? "alerta" : "neutral", r.label || r.action) },
      { t: "Detalhe", cls: "doc", v: (r) => r.detail || "" },
    ], rows, "Nenhum evento com esses filtros."));
  });
}

/* ---------- portal do usuário ---------- */
const REFUND_LABEL = { pendente: "Pendente", aprovado: "Aprovado", recusado: "Recusado" };
const REFUND_PILL = { pendente: "alerta", aprovado: "ok", recusado: "excedida" };
const refundPill = (st) => pill(REFUND_PILL[st] || "neutral", REFUND_LABEL[st] || st);

async function viewMe() {
  const [d, held] = await Promise.all([api("/api/v1/me/summary"), heldCard().catch(() => null)]);
  const u = d.user, m = d.month;
  const quotaBox = d.quota
    ? h("div", {}, h("div", { class: "small num" }, `${int(m.pages)} de ${int(d.quota)} páginas (${fmtPct.format(d.quota_pct)}%)`),
      h("div", { class: `bar ${d.quota_pct >= 100 ? "excedida" : d.quota_pct >= 80 ? "alerta" : "ok"}` }, h("span", { style: `width:${Math.min(100, d.quota_pct)}%` })))
    : h("span", { class: "muted" }, "Sem cota definida");
  const st = fs("meu");
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Documento ou impressora", wide: true },
    { key: "start", label: "De", type: "date" },
    { key: "end", label: "Até", type: "date" },
  ];
  const reload = () => render();
  const jobs = await withFilters(defs, st, async () => {
    st.page ||= 1;
    const data = await api(`/api/v1/me/jobs?${new URLSearchParams(clean({ q: st.q, start: st.start, end: st.end, page: st.page, page_size: 30 }))}`);
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    return card("Minhas impressões", null, table([
      { t: "Data/hora", v: (j) => fmtDateTime.format(new Date(j.printed_at)) },
      { t: "Documento", cls: "doc", v: (j) => h("div", {}, j.document || "—", h("div", { class: "muted small" }, j.printer)) },
      { t: "Páginas", r: true, v: (j) => h("div", {}, h("strong", {}, int(j.total_pages)), h("div", { class: "muted small" }, j.color ? "Cor" : "PB")) },
      { t: "Custo", r: true, v: (j) => money(j.cost) },
      { t: "Reembolso", v: (j) => (j.refund_status ? refundPill(j.refund_status) : j.can_refund
        ? h("button", { class: "btn sm", onclick: () => openModal("Pedir reembolso", [
          { name: "reason", label: "O que aconteceu?", type: "textarea", max: 255, required: true },
        ], { submit: "Enviar pedido", intro: `${j.document || "Impressão"} · ${int(j.total_pages)} páginas · ${money(j.cost)}. O gestor do seu setor analisa o pedido.`,
          onSubmit: async (v) => {
            if (!v.reason) throw new Error("Descreva o motivo");
            await api("/api/v1/me/refunds", { method: "POST", body: { job_id: j.id, reason: v.reason } });
            toast("Pedido enviado."); reload();
          } }) }, "Pedir reembolso") : h("span", { class: "muted small" }, "—")) },
    ], data.items, "Nenhuma impressão nesse período."),
    h("div", { class: "pager" }, h("span", {}, `${int(data.total)} impressões · página ${data.page} de ${pages}`),
      h("div", { class: "toolbar" },
        h("button", { class: "btn sm", disabled: data.page <= 1, onclick: () => { st.page--; render(); } }, "Anterior"),
        h("button", { class: "btn sm", disabled: data.page >= pages, onclick: () => { st.page++; render(); } }, "Próxima"))));
  });
  return [
    h("div", { class: "card me-head" }, h("div", {}, h("p", { class: "eyebrow" }, "Olá"), h("h2", {}, u.display_name || u.username),
      h("p", { class: "muted small" }, [u.username, u.department, ...u.groups].filter(Boolean).join(" · "))),
      u.restricted ? pill("alerta", "Conta restrita") : null),
    held,
    h("div", { class: "grid kpis" },
      kpi("Páginas no mês", int(m.pages), h("span", { class: "delta flat" }, `${int(m.jobs)} impressões`), true),
      kpi("Custo no mês", money(m.cost), h("span", { class: "delta flat" }, `${int(m.color_pages)} páginas coloridas`)),
      kpi("Cota mensal", d.quota ? int(d.quota) : "—", quotaBox),
      kpi("Saldo", d.balance == null ? "—" : money(d.balance), h("span", { class: "delta flat" }, d.balance == null ? "Sem saldo controlado" : "Créditos e reembolsos"))),
    h("div", { class: "grid two" },
      card("Últimos 30 dias", null, stackedBars(d.daily)),
      card("Onde imprimi neste mês", null, rankList(d.top_printers, { sub: (r) => r.detail }))),
    ...jobs,
    card("Meus pedidos de reembolso", null, table([
      { t: "Pedido em", v: (r) => fmtDateTime.format(new Date(r.created_at)) },
      { t: "Motivo", cls: "doc", v: (r) => r.reason },
      { t: "Valor", r: true, v: (r) => money(r.amount) },
      { t: "Situação", v: (r) => h("div", {}, refundPill(r.status), r.decision_comment ? h("div", { class: "muted small" }, r.decision_comment) : null) },
    ], d.refunds, `Nenhum pedido. Você pode pedir reembolso de impressões com problema em até ${d.refund_window_days} dias.`)),
  ];
}

/* ---------- reembolsos ---------- */
function refundModal(j) {
  openModal("Reembolsar impressão", [{ name: "reason", label: "Motivo", type: "textarea", max: 255, required: true }], {
    submit: "Reembolsar", intro: `${j.display_name || j.username} · ${int(j.total_pages)} páginas · ${money(j.cost)} volta como crédito no saldo.`,
    onSubmit: async (v) => {
      if (!v.reason) throw new Error("Informe o motivo");
      await api("/api/v1/refunds", { method: "POST", body: { job_id: j.id, reason: v.reason } });
      toast("Reembolso lançado."); refreshBadge();
    } });
}

async function viewRefunds() {
  const st = fs("reembolsos");
  st.status ??= "pendente";
  const defs = [
    { key: "status", label: "Situação", type: "select", def: "pendente", options: [["", "Todas"], ["pendente", "Pendentes"], ["aprovado", "Aprovados"], ["recusado", "Recusados"]] },
    { key: "q", label: "Buscar", placeholder: "Usuário, documento ou motivo", wide: true },
  ];
  return withFilters(defs, st, async () => {
    const rows = (await api(`/api/v1/refunds?${new URLSearchParams(clean({ status: st.status }))}`))
      .filter((r) => has(`${r.username} ${r.display_name} ${r.reason} ${r.job?.document} ${r.job?.printer}`, st.q));
    const decide = (r, approve) => openModal(approve ? "Aprovar reembolso" : "Recusar reembolso",
      [{ name: "comment", label: approve ? "Comentário (opcional)" : "Motivo da recusa", type: "textarea", max: 255 }], {
        submit: approve ? "Aprovar e creditar" : "Recusar", danger: !approve,
        intro: `${r.display_name || r.username} · ${money(r.amount)} · "${r.reason}"`,
        onSubmit: async (v) => {
          await api(`/api/v1/refunds/${r.id}/decide`, { method: "POST", body: { approve, comment: v.comment } });
          toast(approve ? "Reembolso aprovado e creditado." : "Pedido recusado."); refreshBadge(); render();
        } });
    const total = rows.reduce((a, r) => a + Number(r.amount), 0);
    return card(`Pedidos (${int(rows.length)}) · ${money(total)}`, null, table([
      { t: "Pedido em", v: (r) => h("div", {}, fmtDateTime.format(new Date(r.created_at)), h("div", { class: "muted small" }, `por ${r.requested_by}`)) },
      { t: "Usuário", v: (r) => h("div", {}, h("a", { class: "ulink", href: `#usuario/${r.user_id}` }, r.display_name || r.username), h("div", { class: "muted small" }, r.username)) },
      { t: "Impressão e motivo", cls: "doc", v: (r) => h("div", {}, h("strong", {}, r.reason), h("div", { class: "muted small" },
        `${r.job?.document || "—"} · ${r.job?.printer || ""} · ${int(r.job?.total_pages)} pág · ${fmtDateTime.format(new Date(r.job?.printed_at))}`)) },
      { t: "Valor", r: true, v: (r) => money(r.amount) },
      { t: "Situação", v: (r) => h("div", {}, refundPill(r.status), r.decided_by ? h("div", { class: "muted small" }, `${r.decided_by}${r.decision_comment ? ": " + r.decision_comment : ""}`) : null) },
      { t: "", cls: "actions", v: (r) => (r.status === "pendente" ? h("div", { class: "toolbar" },
        h("button", { class: "btn primary sm", onclick: () => decide(r, true) }, "Aprovar"),
        h("button", { class: "btn danger sm", onclick: () => decide(r, false) }, "Recusar")) : null) },
    ], rows, st.status === "pendente" ? "Nenhum pedido aguardando análise." : "Nenhum pedido com esses filtros.",
    { onRow: (r) => jobDetail(r.job_id).catch((err) => toast(err.message, true)) }));
  });
}

/* ---------- grupos ---------- */
async function viewGroups() {
  const groups = await api("/api/v1/groups");
  const manage = can("gerir_grupos");
  const editor = (g) => openModal(g ? `Editar ${g.name}` : "Novo grupo", [
    { name: "name", label: "Nome do grupo", value: g?.name, required: true, max: 128, placeholder: "Ex.: Enfermagem, Diretoria, Estagiários" },
    { name: "description", label: "Descrição", value: g?.description, max: 255 },
    { name: "monthly_page_quota", label: "Cota mensal do grupo (páginas)", type: "number", min: 0, step: 1, value: g?.monthly_page_quota, hint: "Soma das impressões dos membros. Vazio = sem cota" },
  ], { onSubmit: async (v) => {
    await api(g ? `/api/v1/groups/${g.id}` : "/api/v1/groups", { method: g ? "PATCH" : "POST", body: v });
    toast("Grupo salvo."); render();
  } });
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Nome ou descrição", wide: true },
    { key: "quota", label: "Cota", type: "select", options: [["", "Com ou sem cota"], ["with", "Com cota"], ["without", "Sem cota"]] },
  ];
  return withFilters(defs, fs("grupos"), (st) => {
    const rows = groups.filter((g) => has(`${g.name} ${g.description}`, st.q) && (!st.quota || (st.quota === "with") === (g.monthly_page_quota != null)));
    return card(`Grupos (${int(rows.length)})`, manage ? h("button", { class: "btn primary sm", onclick: () => editor(null) }, "Novo grupo") : null,
      h("p", { class: "muted small" }, "Grupos juntam pessoas de setores diferentes (ex.: plantonistas, residentes) para relatórios, filtros e cotas próprias. Clique num grupo para ver e editar os membros."),
      table([
        { t: "Grupo", v: (g) => h("div", {}, h("strong", {}, g.name), g.description ? h("div", { class: "muted small" }, g.description) : null) },
        { t: "Membros", r: true, v: (g) => int(g.members) },
        { t: "Uso no mês", v: (g) => usageCell(g.month_pages, g.monthly_page_quota) },
        { t: "", cls: "actions", v: (g) => h("div", { class: "toolbar" },
          h("button", { class: "btn sm", onclick: () => goJobs({ group_id: String(g.id) }) }, "Impressões"),
          manage ? h("button", { class: "btn sm", onclick: () => editor(g) }, "Editar") : null,
          manage ? h("button", { class: "btn danger sm", onclick: () => confirmBox("Excluir grupo", `Excluir "${g.name}"? Os usuários continuam cadastrados.`, "Excluir",
            async () => { await api(`/api/v1/groups/${g.id}`, { method: "DELETE" }); toast("Grupo excluído."); render(); }, true) }, "Excluir") : null) },
      ], rows, "Nenhum grupo. Crie um para agrupar usuários de setores diferentes.", { onRow: (g) => groupMembers(g, manage) }));
  });
}

async function groupMembers(g, manage) {
  const dlg = h("dialog", { class: "modal wide" });
  const list = h("div");
  const filter = h("input", { type: "search", placeholder: "Filtrar membros", "aria-label": "Filtrar membros", autocomplete: "off" });
  let members = [];
  const paint = () => list.replaceChildren(table([
    { t: "Usuário", v: (u) => h("div", {}, h("strong", {}, u.display_name || u.username), h("div", { class: "muted small" }, u.username, !u.active ? pill("neutral", "Inativo") : null)) },
    { t: "", cls: "actions", v: (u) => (manage ? h("button", { class: "btn danger sm", onclick: async () => {
      await api(`/api/v1/groups/${g.id}/members/${u.id}`, { method: "DELETE" }); load(); } }, "Remover") : null) },
  ], members.filter((u) => has(`${u.username} ${u.display_name}`, filter.value)), "Nenhum membro."));
  const load = async () => { members = await api(`/api/v1/groups/${g.id}/members`); paint(); };
  filter.addEventListener("input", paint);
  const area = h("textarea", { rows: 3, placeholder: "Logins separados por vírgula, espaço ou linha. Ex.: maria.souza, joao.silva" });
  const add = manage ? h("form", { class: "add-members", onsubmit: async (e) => {
    e.preventDefault();
    const usernames = area.value.split(/[\s,;]+/).map((x) => x.trim()).filter(Boolean);
    if (!usernames.length) return;
    try {
      const r = await api(`/api/v1/groups/${g.id}/members`, { method: "POST", body: { usernames } });
      toast(`${r.added} adicionado(s).${r.not_found.length ? ` Não encontrados: ${r.not_found.join(", ")}` : ""}`, r.not_found.length > 0);
      area.value = ""; load();
    } catch (err) { toast(err.message, true); }
  } }, h("label", {}, "Adicionar membros", area), h("button", { class: "btn primary sm" }, "Adicionar"),
  h("p", { class: "muted small" }, "Para adicionar muitos de uma vez, use também Usuários › selecionar › \"Adicionar a um grupo\".")) : null;
  dlg.append(h("div", { class: "modal-body" }, h("h2", {}, `Membros de ${g.name}`), add, filter, list,
    h("div", { class: "modal-actions" }, h("button", { type: "button", class: "btn primary", onclick: () => dlg.close() }, "Fechar"))));
  dlg.addEventListener("close", () => { dlg.remove(); if (state.view === "grupos") render(); });
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  document.body.append(dlg);
  await load();
  dlg.showModal();
}

/* ---------- relatórios agendados ---------- */
const SCHEDULE_KINDS = [...REPORT_KINDS, ["jobs", "Extrato de impressões"], ["quotas", "Cotas do mês"], ["audit", "Auditoria"]];
const FREQS = [["daily", "Diário (dia anterior)"], ["weekly", "Semanal (semana anterior, seg a dom)"], ["monthly", "Mensal (mês anterior)"]];
async function viewSchedules() {
  const [list, lk] = await Promise.all([api("/api/v1/schedules"), lookups()]);
  const editor = (r) => {
    const f = r?.filters || {};
    const kinds = SCHEDULE_KINDS.filter(([k]) => k !== "audit" || can("ver_auditoria"));
    openModal(r ? `Editar ${r.name}` : "Novo relatório agendado", [
      { name: "name", label: "Nome", value: r?.name, required: true, max: 128, placeholder: "Ex.: Consumo mensal por setor" },
      ...(r ? [] : [{ name: "kind", label: "Relatório", type: "select", value: "department", options: kinds }]),
      { name: "frequency", label: "Frequência", type: "select", value: r?.frequency || "monthly", options: FREQS },
      { name: "fmt", label: "Formato", type: "select", value: r?.fmt || "pdf", options: [["pdf", "PDF"], ["xlsx", "Excel (.xlsx)"]] },
      { name: "recipients", label: "Destinatários", value: r?.recipients.join(", "), required: true, max: 2000, placeholder: "gestor@empresa.com.br, financeiro@empresa.com.br", hint: "Separe por vírgula" },
      { name: "department_id", label: "Filtrar setor (opcional)", type: "select", value: f.department_id, options: opt("Todos os setores", lk.departments.map((d) => [d.id, d.name])) },
      ...(lk.groups.length ? [{ name: "group_id", label: "Filtrar grupo (opcional)", type: "select", value: f.group_id, options: opt("Todos os grupos", lk.groups.map((g) => [g.id, g.name])) }] : []),
      { name: "printer_id", label: "Filtrar impressora (opcional)", type: "select", value: f.printer_id, options: opt("Todas as impressoras", lk.printers.map((p) => [p.id, p.name])) },
      { name: "color", label: "Cor", type: "select", value: f.color, options: [["", "PB e cor"], ["false", "Somente PB"], ["true", "Somente cor"]] },
      { name: "active", label: "Ativo", type: "checkbox", value: r ? r.active : true },
    ], { intro: "O envio acontece a partir das 7h, depois que o período termina. Os filtros valem para os relatórios de consumo e para o extrato.",
      onSubmit: async (v) => {
        const body = { name: v.name, frequency: v.frequency, fmt: v.fmt, active: v.active,
          recipients: (v.recipients || "").split(/[\s,;]+/).filter(Boolean),
          filters: clean({ department_id: v.department_id, group_id: v.group_id, printer_id: v.printer_id, color: v.color }) };
        if (!r) body.kind = v.kind;
        await api(r ? `/api/v1/schedules/${r.id}` : "/api/v1/schedules", { method: r ? "PATCH" : "POST", body });
        toast("Agendamento salvo."); render();
      } });
  };
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Nome ou destinatário", wide: true },
    { key: "kind", label: "Relatório", type: "select", options: opt("Todos", SCHEDULE_KINDS) },
    { key: "frequency", label: "Frequência", type: "select", options: opt("Todas", FREQS.map(([k, l]) => [k, l.split(" ")[0]])) },
    { key: "active", label: "Situação", type: "select", options: [["", "Ativos e pausados"], ["true", "Ativos"], ["false", "Pausados"]] },
  ];
  const fmtD = (x) => x.split("-").reverse().join("/");
  return withFilters(defs, fs("agendados"), (st) => {
    const rows = list.filter((r) => has(`${r.name} ${r.recipients.join(" ")}`, st.q) && (!st.kind || r.kind === st.kind)
      && (!st.frequency || r.frequency === st.frequency) && (!st.active || String(r.active) === st.active));
    return card(`Agendamentos (${int(rows.length)})`, h("button", { class: "btn primary sm", onclick: () => editor(null) }, "Novo agendamento"),
      h("p", { class: "muted small" }, "Relatórios enviados por e-mail com o arquivo em anexo. Precisa do SMTP configurado (o mesmo dos alertas)."),
      table([
        { t: "Agendamento", v: (r) => h("div", {}, h("strong", {}, r.name), h("div", { class: "muted small" }, `${r.kind_label} · ${r.frequency_label} · ${r.fmt.toUpperCase()}`)) },
        { t: "Destinatários", cls: "doc", v: (r) => r.recipients.join(", ") },
        { t: "Último envio", v: (r) => h("div", {}, r.last_status || "Aguardando o primeiro período",
          h("div", { class: "muted small" }, `Próximo período: ${fmtD(r.next_period.start)} a ${fmtD(r.next_period.end)}`)) },
        { t: "Situação", v: (r) => (r.active ? pill("ok", "Ativo") : pill("neutral", "Pausado")) },
        { t: "", cls: "actions", v: (r) => h("div", { class: "toolbar" },
          h("button", { class: "btn sm", onclick: () => download(`/api/v1/schedules/${r.id}/preview`) }, "Baixar prévia"),
          h("button", { class: "btn sm", onclick: async (e) => {
            e.target.disabled = true;
            try { const x = await api(`/api/v1/schedules/${r.id}/send`, { method: "POST" }); toast(x.status, x.status.startsWith("Falha")); render(); }
            catch (err) { toast(err.message, true); e.target.disabled = false; }
          } }, "Enviar agora"),
          h("button", { class: "btn sm", onclick: () => editor(r) }, "Editar"),
          h("button", { class: "btn danger sm", onclick: () => confirmBox("Excluir agendamento", `Excluir "${r.name}"?`, "Excluir",
            async () => { await api(`/api/v1/schedules/${r.id}`, { method: "DELETE" }); toast("Agendamento excluído."); render(); }, true) }, "Excluir")) },
      ], rows, "Nenhum relatório agendado."));
  });
}

/* ---------- controle de impressão ---------- */
const CTRL_MODES = [["off", "Desligado"], ["monitor", "Só monitorar (simulação)"], ["enforce", "Aplicar regras"], ["release", "Reter até liberar"]];
const CTRL_MODE_LABEL = Object.fromEntries(CTRL_MODES);
const CTRL_STATUS_PILL = { held: "alerta", released: "ok", allowed: "ok", denied: "excedida", cancelled: "neutral", expired: "neutral", gone: "neutral", simulated: "cor" };
const RULE_SCOPES = [["all", "Todos"], ["department", "Um setor"], ["group", "Um grupo"], ["printer", "Uma impressora"], ["user", "Um usuário"]];
const RULE_COLORS = [["any", "PB ou cor"], ["color", "Só coloridos"], ["mono", "Só PB"]];

async function viewControl() {
  const [meta, rules, printers, lk] = await Promise.all([api("/api/v1/control/meta"), api("/api/v1/rules"), api("/api/v1/printers"), lookups()]);
  const CONDS = meta.conditions.map((c) => [c.key, c.label]), ACTS = meta.actions.map((a) => [a.key, a.label]);
  const manage = can("gerir_regras");
  const queues = printers.filter((p) => p.server_id && lk.servers.some((x) => x.id === p.server_id && x.name !== "MANUAL"));
  const srv = Object.fromEntries(lk.servers.map((x) => [x.id, x.name]));

  const ruleEditor = async (r) => {
    const scopeOpts = { department: lk.departments.map((d) => [d.id, d.name]), group: lk.groups.map((g) => [g.id, g.name]),
      printer: queues.map((p) => [p.id, `${p.name} (${srv[p.server_id]})`]) };
    openModal(r ? `Editar regra` : "Nova regra de impressão", [
      { name: "name", label: "Nome", value: r?.name, required: true, max: 128, placeholder: "Ex.: Estagiários sem cor" },
      { name: "scope_kind", label: "Vale para", type: "select", value: r?.scope_kind || "all", options: RULE_SCOPES },
      { name: "scope_ref", label: "Qual (setor, grupo, impressora ou login do usuário)", value: r?.scope_kind === "user" ? r.scope_name : r?.scope_id,
        hint: "Setor, grupo ou impressora: escreva o nome ou o número. Usuário: o login.", max: 128,
        placeholder: "Deixe vazio quando vale para todos" },
      { name: "condition", label: "Quando", type: "select", value: r?.condition || "always", options: CONDS },
      { name: "color", label: "Tipo de impressão", type: "select", value: r?.color || "any", options: RULE_COLORS },
      { name: "min_pages", label: "A partir de quantas páginas (opcional)", type: "number", min: 1, step: 1, value: r?.min_pages },
      { name: "document_contains", label: "Nome do documento contém (opcional)", value: r?.document_contains, max: 128 },
      { name: "outside_hours", label: "Só fora do horário (opcional)", value: r?.outside_hours, placeholder: "07:00-19:00", pattern: "\\d{2}:\\d{2}-\\d{2}:\\d{2}" },
      { name: "action", label: "Então", type: "select", value: r?.action || "deny", options: ACTS },
      { name: "message", label: "Mensagem mostrada ao usuário", value: r?.message, max: 255 },
      { name: "priority", label: "Prioridade", type: "number", min: 0, step: 1, value: r?.priority ?? 100, hint: "Menor número é avaliado primeiro. A primeira regra que casar decide." },
      { name: "active", label: "Ativa", type: "checkbox", value: r ? r.active : true },
    ], { onSubmit: async (v) => {
      let scope_id = null;
      if (v.scope_kind !== "all") {
        const ref = String(v.scope_ref ?? "").trim();
        if (!ref) throw new Error("Informe a quem a regra se aplica");
        if (v.scope_kind === "user") {
          const found = (await api(`/api/v1/users?${new URLSearchParams({ q: ref, page_size: 5 })}`)).items.find((u) => u.username === ref.toLowerCase());
          if (!found) throw new Error(`Usuário ${ref} não encontrado`);
          scope_id = found.id;
        } else {
          const hit = scopeOpts[v.scope_kind].find(([id, name]) => String(id) === ref || norm(name).startsWith(norm(ref)));
          if (!hit) throw new Error(`Não encontrei "${ref}"`);
          scope_id = hit[0];
        }
      }
      const body = { name: v.name, scope_kind: v.scope_kind, scope_id, condition: v.condition, color: v.color, min_pages: v.min_pages,
        document_contains: v.document_contains, outside_hours: v.outside_hours, action: v.action, message: v.message,
        priority: v.priority ?? 100, active: v.active };
      await api(r ? `/api/v1/rules/${r.id}` : "/api/v1/rules", { method: r ? "PUT" : "POST", body });
      toast("Regra salva."); render();
    } });
  };

  const modeSelect = (p) => {
    const sel = h("select", { "aria-label": `Controle de ${p.name}`, disabled: !manage }, CTRL_MODES.map(([k, l]) => h("option", { value: k, selected: p.control_mode === k }, l)));
    sel.addEventListener("change", () => {
      const next = sel.value, prev = p.control_mode;
      const apply = async () => { await api(`/api/v1/printers/${p.id}`, { method: "PATCH", body: { control_mode: next } }); p.control_mode = next; toast(`${p.name}: ${CTRL_MODE_LABEL[next]}.`); };
      if (next === "enforce" || next === "release") {
        confirmBox(`Ligar controle em ${p.name}`, next === "release"
          ? "Todas as impressões desta fila vão ficar paradas até o usuário liberar no portal (ou um operador liberar). Teste primeiro com uma fila e avise os usuários."
          : "As regras ativas vão bloquear ou reter impressões desta fila de verdade. Recomendado: deixar alguns dias em \"Só monitorar\" antes.", "Ligar", apply);
        sel.value = prev;
      } else apply().catch((e) => { toast(e.message, true); sel.value = prev; });
    });
    return sel;
  };

  const queueCard = card(`Filas e modo de controle (${int(queues.filter((p) => p.control_mode !== "off").length)} ligadas)`, null,
    h("p", { class: "muted small" }, "Só as filas com controle ligado são tocadas pelo agente de controle. \"Só monitorar\" registra o que aconteceria sem parar nada: use para validar as regras."),
    await withFilters([
      { key: "q", label: "Buscar fila", placeholder: "Nome da impressora", wide: true },
      { key: "mode", label: "Modo", type: "select", options: opt("Todos", CTRL_MODES) },
      { key: "server_id", label: "Servidor", type: "select", options: opt("Todos", lk.servers.filter((x) => x.name !== "MANUAL").map((x) => [x.id, x.name])) },
    ], fs("controle-filas"), (st) => table([
      { t: "Fila", v: (p) => h("div", {}, h("strong", {}, p.name), h("div", { class: "muted small" }, [srv[p.server_id], p.location].filter(Boolean).join(" · "))) },
      { t: "Modo", v: modeSelect },
    ], queues.filter((p) => has(`${p.name} ${p.location}`, st.q) && (!st.mode || p.control_mode === st.mode) && (!st.server_id || p.server_id === Number(st.server_id)))
      .sort((a, b) => (a.control_mode === "off") - (b.control_mode === "off") || a.name.localeCompare(b.name)),
    "Nenhuma fila. Elas aparecem depois que o agente coleta impressões.")));

  const rulesCard = card(`Regras (${int(rules.length)})`, manage ? h("button", { class: "btn primary sm", onclick: () => ruleEditor(null) }, "Nova regra") : null,
    h("p", { class: "muted small" }, "Avaliadas em ordem de prioridade nas filas com controle. A primeira que casar decide; sem regra, a impressão sai (ou fica retida, nas filas \"Reter até liberar\")."),
    table([
      { t: "Regra", v: (r) => h("div", {}, h("strong", {}, r.name), !r.active ? pill("neutral", "Pausada") : null, h("div", { class: "muted small" }, `Prioridade ${r.priority}`)) },
      { t: "Vale para", v: (r) => (r.scope_kind === "all" ? "Todos" : `${RULE_SCOPES.find(([k]) => k === r.scope_kind)[1]}: ${r.scope_name || "?"}`) },
      { t: "Quando", cls: "doc", v: (r) => [r.condition_label, r.color !== "any" ? RULE_COLORS.find(([k]) => k === r.color)[1] : null,
        r.min_pages ? `${int(r.min_pages)}+ páginas` : null, r.document_contains ? `documento com "${r.document_contains}"` : null,
        r.outside_hours ? `fora de ${r.outside_hours}` : null].filter(Boolean).join(" · ") },
      { t: "Então", v: (r) => pill(r.action === "deny" ? "excedida" : r.action === "hold" ? "alerta" : "ok", r.action_label) },
      { t: "", cls: "actions", v: (r) => (manage ? h("div", { class: "toolbar" },
        h("button", { class: "btn sm", onclick: () => ruleEditor(r) }, "Editar"),
        h("button", { class: "btn danger sm", onclick: () => confirmBox("Excluir regra", `Excluir "${r.name}"?`, "Excluir",
          async () => { await api(`/api/v1/rules/${r.id}`, { method: "DELETE" }); toast("Regra excluída."); render(); }, true) }, "Excluir")) : null) },
    ], rules, "Nenhuma regra. Exemplos: bloquear cor para um grupo, bloquear quem estourou a cota, reter trabalhos acima de 50 páginas."));

  const st = fs("controle");
  st.status ??= "";
  const jobs = await withFilters([
    { key: "status", label: "Situação", type: "select", options: opt("Todas", meta.statuses.map((x) => [x.key, x.label])) },
    { key: "q", label: "Buscar", placeholder: "Usuário, documento ou fila", wide: true },
    { key: "days", label: "Período", type: "select", sort: true, def: "7", options: [["1", "Hoje e ontem"], ["7", "7 dias"], ["30", "30 dias"], ["90", "90 dias"]] },
  ], st, async () => {
    const rows = await api(`/api/v1/control/jobs?${new URLSearchParams(clean({ status: st.status, q: st.q, days: st.days || 7 }))}`);
    const op = (j, o) => api(`/api/v1/control/jobs/${j.id}/${o}`, { method: "POST" }).then(() => { toast(o === "release" ? "Liberada: imprime em segundos." : "Cancelada."); render(); }, (e) => toast(e.message, true));
    return card(`Trabalhos nas filas controladas (${int(rows.length)})`, null, table([
      { t: "Usuário", v: (j) => h("div", {}, j.user_id ? h("a", { class: "ulink", href: `#usuario/${j.user_id}` }, j.username) : j.username,
        h("div", { class: "muted small" }, fmtDateTime.format(new Date(j.seen_at)))) },
      { t: "Documento", cls: "doc", v: (j) => h("div", {}, j.document || "—", h("div", { class: "muted small" }, `${j.printer}${j.client_host ? " · " + j.client_host : ""}`)) },
      { t: "Páginas", r: true, v: (j) => h("div", {}, h("strong", {}, int(j.pages)), h("div", { class: "muted small" }, `${j.color ? "Cor" : "PB"} · ${money(j.cost)}`)) },
      { t: "Situação", v: (j) => h("div", {}, pill(CTRL_STATUS_PILL[j.status] || "neutral", j.status_label), j.reason ? h("div", { class: "muted small" }, j.reason) : null) },
      { t: "", cls: "actions", v: (j) => (j.status === "held" && can("liberar_impressoes") ? h("div", { class: "toolbar" },
        h("button", { class: "btn primary sm", onclick: () => op(j, "release") }, "Liberar"),
        h("button", { class: "btn danger sm", onclick: () => op(j, "cancel") }, "Cancelar")) : null) },
    ], rows, "Nada nas filas controladas nesse período."));
  });
  return [rulesCard, ...jobs, queueCard];
}

async function heldCard() {
  const rows = await api("/api/v1/me/held");
  if (!rows.length) return null;
  const op = (j, o) => api(`/api/v1/me/held/${j.id}/${o}`, { method: "POST" })
    .then(() => { toast(o === "release" ? "Liberada. Retire na impressora." : "Impressão cancelada."); render(); }, (e) => toast(e.message, true));
  const waiting = rows.filter((j) => j.status === "held");
  return card(waiting.length ? `Aguardando sua liberação (${waiting.length})` : "Impressões retidas ou bloqueadas", null,
    waiting.length ? h("p", { class: "muted small" }, "Libere quando estiver perto da impressora. Impressões não liberadas são descartadas automaticamente.") : null,
    table([
      { t: "Enviada em", v: (j) => fmtDateTime.format(new Date(j.seen_at)) },
      { t: "Documento", cls: "doc", v: (j) => h("div", {}, j.document || "—", h("div", { class: "muted small" }, j.printer)) },
      { t: "Páginas", r: true, v: (j) => h("div", {}, h("strong", {}, int(j.pages)), h("div", { class: "muted small" }, money(j.cost))) },
      { t: "Situação", v: (j) => h("div", {}, pill(CTRL_STATUS_PILL[j.status] || "neutral", j.status_label), j.reason && j.status !== "held" ? h("div", { class: "muted small" }, j.reason) : null) },
      { t: "", cls: "actions", v: (j) => (j.status === "held" ? h("div", { class: "toolbar" },
        h("button", { class: "btn primary sm", onclick: () => op(j, "release") }, "Imprimir agora"),
        h("button", { class: "btn sm", onclick: () => op(j, "cancel") }, "Cancelar")) : null) },
    ], rows));
}

/* ---------- identidade dos relatórios ---------- */
async function viewBranding() {
  const b = await api("/api/v1/branding");
  const preview = h("div", { class: "logo-preview" });
  const paintLogo = (has) => preview.replaceChildren(has
    ? h("img", { src: `/api/v1/branding/logo?t=${Date.now()}`, alt: "Logo atual dos relatórios" })
    : h("span", { class: "muted small" }, "Nenhum logo cadastrado. Os relatórios saem com o nome da instituição e uma faixa verde."));
  paintLogo(b.has_logo);
  const file = h("input", { type: "file", accept: "image/png,image/jpeg", "aria-label": "Arquivo do logo" });
  file.addEventListener("change", async () => {
    const f = file.files[0];
    if (!f) return;
    try {
      const res = await fetch("/api/v1/branding/logo", { method: "POST", credentials: "same-origin", headers: { "Content-Type": f.type || "image/png" }, body: f });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `Erro ${res.status}`);
      toast("Logo atualizado."); paintLogo(true);
    } catch (err) { toast(err.message, true); }
    file.value = "";
  });
  const form = h("form", { class: "brand-form", onsubmit: async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    try {
      await api("/api/v1/branding", { method: "PUT", body: { org_name: f.get("org_name"), unit_name: f.get("unit_name"), footer_text: f.get("footer_text") || null } });
      toast("Identidade salva."); applyBrand();
    } catch (err) { toast(err.message, true); }
  } },
  h("label", {}, "Instituição", h("input", { name: "org_name", value: b.org_name, required: true, maxlength: 128 })),
  h("label", {}, "Área responsável", h("input", { name: "unit_name", value: b.unit_name, required: true, maxlength: 160 })),
  h("label", {}, "Rodapé (classificação do documento)", h("input", { name: "footer_text", value: b.footer_text || "", maxlength: 255, placeholder: "Documento interno - uso restrito" })),
  h("div", { class: "toolbar" }, h("button", { class: "btn primary sm" }, "Salvar"),
    h("button", { type: "button", class: "btn sm", onclick: () => download(`/api/v1/reports/department?${qs({ fmt: "pdf" })}`) }, "Baixar PDF de exemplo"),
    h("button", { type: "button", class: "btn sm", onclick: () => download(`/api/v1/reports/department?${qs({ fmt: "xlsx" })}`) }, "Excel de exemplo")));
  return h("div", { class: "grid two" },
    card("Cabeçalho e rodapé", null, h("p", { class: "muted small" }, "Aparece em todos os PDFs e planilhas: relatórios, extrato, auditoria, cotas e os enviados por e-mail."), form),
    card("Logo", null, preview,
      h("label", { class: "btn sm file-btn" }, "Enviar logo (PNG ou JPEG, até 1 MB)", file),
      h("p", { class: "muted small" }, "Use o arquivo oficial fornecido pelo Marketing, de preferência PNG com fundo transparente, na horizontal. A imagem é regravada e reduzida para 600 px."),
      h("button", { class: "btn danger sm", onclick: () => confirmBox("Remover logo", "Os relatórios voltam a sair só com o nome da instituição.", "Remover",
        async () => { await api("/api/v1/branding/logo", { method: "DELETE" }); toast("Logo removido."); paintLogo(false); }, true) }, "Remover logo")));
}
async function applyBrand() {
  try { const b = await api("/api/v1/branding"); $(".brand span").textContent = b.org_name; } catch { /* portal ou offline */ }
}

/* ---------- cópias das impressões (rodízio por prazo) ---------- */
const fmtBytes = (b) => {
  if (b == null) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = Number(b);
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${fmtNum1.format(v)} ${u[i]}`;
};
const PDF_STATUS = { fila: "Convertendo para PDF…", convertendo: "Convertendo para PDF…", falhou: "Não foi possível gerar o PDF",
  indisponivel: "Formato sem visualização" };
function archiveDownload(id, formato = "original") {
  confirmBox(formato === "pdf" ? "Baixar cópia em PDF" : "Baixar arquivo original",
    "O download fica registrado na auditoria com seu login, data e hora. Use só para a finalidade autorizada (auditoria, segurança ou pedido formal).",
    "Baixar", async () => { download(`/api/v1/archive/${id}/download?formato=${formato}`); });
}
/* Visualiza o PDF dentro do painel, antes de qualquer download. A abertura também vai para a auditoria. */
function archiveViewer(c) {
  const dlg = h("dialog", { class: "modal wide viewer" });
  const close = () => dlg.close();
  const body = c.pdf
    ? h("iframe", { class: "pdf-frame", src: `/api/v1/archive/${c.id}/view#toolbar=1&navpanes=0`, title: `Cópia da impressão ${c.document || ""}` })
    : h("div", { class: "card empty" }, h("strong", {}, PDF_STATUS[c.pdf_status] || "Sem visualização"),
      h("p", { class: "muted small" }, c.pdf_status === "indisponivel"
        ? `${c.pdf_error || "Este formato não tem visualização."} O arquivo original continua disponível para download.`
        : c.pdf_status === "falhou" ? (c.pdf_error || "O conversor recusou o arquivo.") : "A conversão roda em segundo plano. Tente de novo em instantes."));
  const isLabel = c.format === "zpl" || c.format === "epl";
  dlg.append(h("div", { class: "modal-body" },
    h("div", { class: "job-head" }, h("div", {}, h("p", { class: "eyebrow" }, `Cópia da impressão · ${fmtDateTime.format(new Date(c.printed_at))}`),
      h("h2", {}, c.document || "Documento"), h("p", { class: "muted small" }, [c.display_name || c.username, c.printer, `${int(c.pages)} pág.`].filter(Boolean).join(" · "))),
      h("div", { class: "job-total" }, h("strong", {}, c.format_label), h("span", {}, fmtBytes(c.size_bytes)))),
    body,
    h("p", { class: "muted small" }, c.pdf ? (isLabel
      ? "Etiqueta desenhada pelo Bilhetador a partir dos comandos enviados à impressora: textos, códigos e posições são os do arquivo, e a fonte pode diferir um pouco da impressa. Esta visualização foi registrada na Auditoria."
      : "Esta visualização foi registrada na Auditoria.") : null),
    h("div", { class: "modal-actions" },
      c.pdf ? h("a", { class: "btn", href: `/api/v1/archive/${c.id}/view`, target: "_blank", rel: "noopener" }, "Abrir em nova aba") : null,
      c.pdf ? h("button", { type: "button", class: "btn", onclick: () => { close(); archiveDownload(c.id, "pdf"); } }, "Baixar PDF") : null,
      h("button", { type: "button", class: "btn", onclick: () => { close(); archiveDownload(c.id, "original"); } }, "Baixar original"),
      h("button", { type: "button", class: "btn primary", onclick: close }, "Fechar"))));
  dlg.addEventListener("close", () => dlg.remove());
  dlg.addEventListener("click", (e) => { if (e.target === dlg) close(); });
  document.body.append(dlg);
  dlg.showModal();
}
function archiveSettingsForm(s, reload) {
  const u = s.usage;
  const status = !s.enabled ? pill("neutral", "Desligado") : u.accepting ? pill("ok", "Ligado") : pill("alerta", "Pausado");
  if (!isAdmin()) {
    return card("Rodízio das cópias", status,
      h("p", {}, s.enabled ? `As cópias ficam guardadas por ${s.retention_days} dias. Depois disso, as mais antigas são apagadas todos os dias para dar lugar às novas.` : "As cópias estão desligadas."),
      h("p", { class: "muted small" }, "Só quem gere os acessos do painel pode alterar o prazo."));
  }
  const ack = h("input", { type: "checkbox", name: "lgpd_ack" });
  const ackRow = h("label", { class: "check", hidden: s.enabled }, ack,
    h("span", {}, "Os colaboradores foram informados de que as impressões são copiadas e guardadas por um prazo (LGPD).",
      h("small", { class: "hint" }, "Exigido só ao ligar. Recomenda-se aviso na política interna e no termo de uso dos recursos de TI.")));
  const enabled = h("input", { type: "checkbox", name: "enabled", checked: s.enabled, onchange: () => { ackRow.hidden = s.enabled || !enabled.checked; } });
  const num = (name, value, min, max) => h("input", { type: "number", name, value, min, max, step: 1, required: true, inputmode: "numeric" });
  const form = h("form", { class: "brand-form", onsubmit: async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    try {
      await api("/api/v1/archive/settings", { method: "PUT", body: { enabled: enabled.checked, lgpd_ack: ack.checked,
        retention_days: Number(f.get("retention_days")), max_file_mb: Number(f.get("max_file_mb")), min_free_gb: Number(f.get("min_free_gb")) } });
      toast("Configuração das cópias salva."); reload();
    } catch (err) { toast(err.message, true); }
  } },
  h("label", { class: "check" }, enabled, h("span", {}, "Guardar cópias das impressões",
    h("small", { class: "hint" }, "Só vale nos servidores de impressão com o agente instalado com -EnableArchive."))),
  ackRow,
  h("label", {}, "Prazo de guarda (dias)", num("retention_days", s.retention_days, 1, 3650),
    h("small", { class: "hint" }, "Padrão 30. Passado o prazo, a rotina diária apaga as cópias mais antigas e o espaço é reaproveitado.")),
  h("label", {}, "Tamanho máximo por arquivo (MB)", num("max_file_mb", s.max_file_mb, 1, 500),
    h("small", { class: "hint" }, "Trabalhos maiores são registrados no extrato normalmente, só sem a cópia.")),
  h("label", {}, "Espaço livre mínimo no disco (GB)", num("min_free_gb", s.min_free_gb, 0, 100000),
    h("small", { class: "hint" }, "Abaixo disso o servidor pausa as cópias novas para não encher o disco. Nada é apagado antes do prazo.")),
  h("div", { class: "toolbar" }, h("button", { class: "btn primary sm" }, "Salvar"),
    h("button", { type: "button", class: "btn sm", onclick: () => confirmBox("Executar o rodízio agora",
      `Apaga agora as cópias guardadas há mais de ${s.retention_days} dias. O extrato e os relatórios não são afetados.`, "Executar",
      async () => { const r = await api("/api/v1/archive/purge", { method: "POST" }); toast(`${int(r.deleted || 0)} cópia(s) apagada(s), ${fmtBytes(r.freed_bytes || 0)} liberados.`); reload(); }) }, "Executar rodízio agora")));
  return card("Rodízio das cópias", status, form,
    u.reason && s.enabled ? h("p", { class: "form-error" }, `Pausado: ${u.reason}.`) : null,
    h("p", { class: "muted small" }, u.last_purge_at
      ? `Última limpeza: ${fmtDateTime.format(new Date(u.last_purge_at))}, ${int(u.last_purge_files || 0)} arquivo(s), ${fmtBytes(u.last_purge_bytes || 0)}. Roda todo dia a partir das 02:00.`
      : "A limpeza roda todo dia a partir das 02:00."));
}
function archiveUsageCards(s) {
  const u = s.usage;
  const diskUsed = u.disk_total_bytes ? u.disk_total_bytes - u.disk_free_bytes : null;
  const diskPct = u.disk_total_bytes ? (100 * diskUsed) / u.disk_total_bytes : 0;
  const low = u.disk_free_bytes != null && u.disk_free_bytes < u.min_free_bytes;
  const tile = (label, value, sub, bar) => h("div", { class: "card kpi" },
    h("div", { class: "kpi-top" }, h("div", { class: "label" }, label), kpiIcon(label)),
    h("div", { class: "value num" }, value), sub ? h("div", { class: "muted small" }, sub) : null, bar || null);
  return h("div", { class: "grid kpis" },
    tile("Espaço usado pelas cópias", fmtBytes(u.stored_bytes), `${fmtBytes(u.original_bytes)} antes da compressão`),
    tile("Cópias guardadas", int(u.count), u.oldest_at ? `Desde ${fmtDateTime.format(new Date(u.oldest_at))}` : "Nenhuma ainda"),
    tile("Média por dia", fmtBytes(u.per_day_bytes), `Previsão para ${s.retention_days} dias: ${fmtBytes(u.projected_bytes)}`),
    tile("Disco do servidor central", u.disk_free_bytes == null ? "—" : `${fmtBytes(u.disk_free_bytes)} livres`,
      u.disk_total_bytes ? `de ${fmtBytes(u.disk_total_bytes)}${low ? " · abaixo do mínimo" : ""}` : null,
      u.disk_total_bytes ? h("div", { class: `bar ${low ? "excedida" : diskPct >= 85 ? "alerta" : "ok"}` }, h("span", { style: `width:${Math.min(100, diskPct)}%` })) : null));
}
async function viewArchive() {
  const s = await api("/api/v1/archive/settings");
  const reload = () => render();
  const top = [archiveUsageCards(s), h("div", { class: "grid two" }, archiveSettingsForm(s, reload),
    card("Como funciona", null,
      h("ul", { class: "steps" },
        h("li", {}, "O agente de cada servidor de impressão liga \"Manter documentos impressos\" nas filas e envia o arquivo de cada impressão ao servidor central."),
        h("li", {}, "Aqui a cópia é comprimida e criptografada, sem o nome do usuário no arquivo. O trabalho guardado sai da fila do Windows logo depois do envio."),
        h("li", {}, `Todo dia, as cópias com mais de ${s.retention_days} dias são apagadas. O extrato, as cotas e os relatórios continuam com todo o histórico.`),
        h("li", {}, "Ver e baixar cópias exige a permissão própria, e cada download fica na Auditoria.")),
      h("p", { class: "muted small" }, "Para permitir num servidor de impressão, reinstale o agente com -EnableArchive. Cada cópia em PCL, PostScript, XPS ou etiqueta (ZPL e EPL) é convertida para PDF e pode ser vista aqui antes de baixar. O arquivo original continua disponível. Filas que enviam EMF (recursos avançados de impressão ligados no Windows) não têm visualização."),
      s.usage.pdf ? h("p", { class: "muted small" }, `PDF: ${int(s.usage.pdf.ok)} prontos, ${int(s.usage.pdf.queued)} na fila, ${int(s.usage.pdf.failed)} com falha, ${int(s.usage.pdf.unavailable)} sem conversor.`
        + (Object.values(s.usage.pdf.tools).every(Boolean) ? "" : " Conversores ausentes neste servidor: atualize pela imagem Docker.")) : null,
      s.usage.formats.length ? table([
        { t: "Formato", v: (f) => f.label }, { t: "Cópias", r: true, v: (f) => int(f.count) }, { t: "Espaço", r: true, v: (f) => fmtBytes(f.bytes) },
      ], s.usage.formats) : null))];
  if (!can("ver_copias")) return top;
  const st = fs("copias");
  const defs = [
    { key: "q", label: "Buscar", placeholder: can("ver_documentos") ? "Usuário, impressora ou documento" : "Usuário ou impressora", wide: true },
    { key: "start", label: "De", type: "date" },
    { key: "end", label: "Até", type: "date" },
  ];
  const list = await withFilters(defs, st, async () => {
    st.page ||= 1;
    const data = await api(`/api/v1/archive?${new URLSearchParams(clean({ q: st.q, start: st.start, end: st.end, page: st.page, page_size: 50 }))}`);
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    return card("Cópias guardadas", null,
      table([
        { t: "Impressa em", v: (c) => fmtDateTime.format(new Date(c.printed_at)) },
        { t: "Usuário", v: (c) => h("div", {}, h("strong", {}, c.display_name || c.username), h("div", { class: "muted small" }, c.username)) },
        { t: "Documento", cls: "doc", v: (c) => h("div", {}, c.document || "—", h("div", { class: "muted small" }, c.printer)) },
        { t: "Páginas", r: true, v: (c) => int(c.pages) },
        { t: "Arquivo", v: (c) => h("div", {}, c.format_label, h("div", { class: "muted small" }, fmtBytes(c.size_bytes))) },
        { t: "Apagada em", v: (c) => h("div", {}, fmtDate(c.expires_at), c.downloads || c.views ? h("div", { class: "muted small" },
          [c.views ? `${int(c.views)} visualização(ões)` : null, c.downloads ? `${int(c.downloads)} download(s)` : null].filter(Boolean).join(" · ")) : null) },
        { t: "", v: (c) => h("button", { class: `btn sm${c.pdf ? " primary" : ""}`, onclick: () => archiveViewer(c),
          title: c.pdf ? "Ver no navegador" : PDF_STATUS[c.pdf_status] }, c.pdf ? "Visualizar" : "Detalhes") },
      ], data.items, s.enabled ? "Nenhuma cópia com esses filtros." : "As cópias estão desligadas. Ligue acima para começar a guardar."),
      h("div", { class: "pager" }, h("span", {}, `${int(data.total)} cópias · página ${data.page} de ${pages}`),
        h("div", { class: "toolbar" },
          h("button", { class: "btn sm", disabled: data.page <= 1, onclick: () => { st.page--; reload(); } }, "Anterior"),
          h("button", { class: "btn sm", disabled: data.page >= pages, onclick: () => { st.page++; reload(); } }, "Próxima"))));
  });
  return [...top, ...list];
}

/* ---------- fichas detalhadas: impressora, item de estoque e alerta ---------- */
function ago(dt) {
  if (!dt) return "—";
  const m = Math.max(0, Math.round((Date.now() - new Date(dt).getTime()) / 60000));
  return m < 1 ? "agora" : m < 60 ? `há ${m} min` : m < 1440 ? `há ${Math.floor(m / 60)} h ${m % 60 ? `${m % 60} min` : ""}` : `há ${Math.floor(m / 1440)} dia(s)`;
}
const dur = (m) => (m >= 1440 ? `${Math.floor(m / 1440)}d ${Math.floor((m % 1440) / 60)}h` : m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}min` : `${m} min`);
const fmtDate = (d) => (d ? new Date(`${String(d).slice(0, 10)}T12:00:00`).toLocaleDateString("pt-BR") : "—");

function sheet(eyebrow, title, aside, ...body) {
  const dlg = h("dialog", { class: "modal wide sheet" });
  dlg.append(h("div", { class: "modal-body" },
    h("div", { class: "job-head" }, h("div", {}, h("p", { class: "eyebrow" }, eyebrow), h("h2", {}, title)), aside || null),
    ...body,
    h("div", { class: "modal-actions" }, h("button", { type: "button", class: "btn primary", onclick: () => dlg.close() }, "Fechar"))));
  dlg.addEventListener("close", () => dlg.remove());
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  document.body.append(dlg);
  dlg.showModal();
  return dlg;
}
const section = (title, ...nodes) => h("section", { class: "sheet-sec" }, h("h3", {}, title), ...nodes);
const kvRow = (label, value) => h("div", { class: "kv" }, h("span", {}, label), h("strong", {}, value ?? "—"));
const stat = (label, value, sub, cls = "") => h("div", { class: `stat ${cls}` }, h("span", {}, label), h("strong", {}, value), sub ? h("small", {}, sub) : null);

function sparkline(points, sev) {
  const W = 240, H = 46;
  if (!points || points.length < 2) return h("span", { class: "muted small" }, "Sem histórico suficiente para tendência");
  const t0 = new Date(points[0].at).getTime(), t1 = new Date(points.at(-1).at).getTime() || t0 + 1;
  const x = (p) => 2 + ((new Date(p.at).getTime() - t0) / Math.max(1, t1 - t0)) * (W - 4);
  const y = (p) => H - 3 - (p.pct / 100) * (H - 6);
  const color = sev === "critico" ? "#d6103f" : sev === "atencao" ? "#e8710a" : "#00995d";
  const d = points.map((p, i) => `${i ? "L" : "M"}${x(p).toFixed(1)},${y(p).toFixed(1)}`).join(" ");
  return s("svg", { class: "spark", viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img", "aria-label": "Nível nos últimos dias" },
    s("line", { x1: 0, x2: W, y1: y({ pct: 10 }), y2: y({ pct: 10 }), stroke: "#f3c2cd", "stroke-dasharray": "3 3" }),
    s("path", { d: `${d} L${x(points.at(-1)).toFixed(1)},${H} L${x(points[0]).toFixed(1)},${H} Z`, fill: color, opacity: ".10" }),
    s("path", { d, fill: "none", stroke: color, "stroke-width": 2, "stroke-linejoin": "round" }));
}

function forecastText(sp) {
  if (sp.level_pct == null) return "Sem leitura de nível";
  if (sp.days_left == null) return sp.pct_per_day === 0 ? "Sem consumo perceptível no período" : "Coletando leituras para prever a troca";
  const d = sp.days_left;
  return `Consome ${fmtNum1.format(sp.pct_per_day)}% por dia · ${d < 1 ? "acaba hoje" : `acaba em ~${Math.round(d)} dia(s) (${fmtDate(sp.empty_on)})`}`;
}

async function stockMove(item, sign, printers, presetPrinter, done) {
  openModal(`${sign > 0 ? "Entrada" : "Saída"} · ${item.name}`, [
    { name: "quantity", label: `Quantidade (${item.unit})`, type: "number", min: 1, step: 1, required: true, value: sign < 0 && presetPrinter ? 1 : null, hint: `Saldo atual: ${int(item.quantity)} ${item.unit}` },
    ...(sign < 0 ? [{ name: "printer_id", label: "Impressora que recebeu", type: "select", value: presetPrinter, options: [["", "—"], ...printers.map((p) => [p.id, p.name])] }] : []),
    { name: "comment", label: "Observação", max: 255, placeholder: sign > 0 ? "Nota fiscal / fornecedor" : "Chamado / motivo da troca" },
  ], { submit: sign > 0 ? "Registrar entrada" : "Registrar saída", onSubmit: async (v) => {
    await api(`/api/v1/supplies/items/${item.id}/movements`, { method: "POST", body: { quantity: sign * v.quantity, printer_id: v.printer_id ? Number(v.printer_id) : null, comment: v.comment } });
    toast("Movimentação registrada."); done?.();
  } });
}

async function printerHealth(id) {
  const d = await api(`/api/v1/supplies/printers/${id}`);
  const p = d.printer;
  const worst = d.supplies.some((x) => x.severity === "critico") ? "critico" : d.supplies.some((x) => x.severity === "atencao") ? "atencao" : "ok";
  const open = d.incidents.filter((i) => !i.resolved_at);
  let dlg;
  const refresh = () => { dlg?.close(); printerHealth(id).catch((e) => toast(e.message, true)); };
  const swap = can("gerir_insumos") ? async () => {
    const items = d.compatible_stock.length ? d.compatible_stock : (await api("/api/v1/supplies/items")).filter((i) => i.active);
    if (!items.length) { toast("Cadastre o insumo no estoque primeiro (Insumos > Novo item).", true); return; }
    openModal(`Registrar troca em ${p.name}`, [
      { name: "item", label: "Insumo usado", type: "select", options: items.map((i) => [i.id, `${i.name} (saldo ${i.quantity} ${i.unit})`]) },
      { name: "quantity", label: "Quantidade", type: "number", min: 1, step: 1, value: 1, required: true },
      { name: "comment", label: "Observação", max: 255, placeholder: "Chamado / técnico" },
    ], { submit: "Registrar troca", intro: d.compatible_stock.length ? "Mostrando os itens compatíveis com o modelo desta impressora." : "Nenhum item marcado como compatível com este modelo; mostrando todo o estoque.",
      onSubmit: async (v) => {
        await api(`/api/v1/supplies/items/${v.item}/movements`, { method: "POST", body: { quantity: -v.quantity, printer_id: p.id, comment: v.comment || "Troca de insumo" } });
        toast("Troca registrada e estoque baixado."); refresh();
      } });
  } : null;
  dlg = sheet(`${p.server || "Sem servidor"}${p.location ? " · " + p.location : ""}`, p.name,
    h("div", { class: "sheet-badges" }, pill(`sev-${worst}`, worst === "ok" ? "Insumos OK" : SEV[worst]),
      p.status ? pill(p.status === "Normal" ? "online" : "alerta", PSTATUS[p.status] || p.status) : null),
    h("div", { class: "stats" },
      stat("Páginas (30 dias)", int(d.usage.pages_30d), `${int(d.usage.color_30d)} coloridas · ${money(d.usage.cost_30d)}`),
      stat("Falhas em aberto", int(open.length), open.length ? open[0].title : "Nenhuma", open.length ? "bad" : ""),
      stat("Ocorrências (histórico)", int(d.incidents.length), d.incidents[0] ? `última ${ago(d.incidents[0].opened_at)}` : "sem registro"),
      stat("Última leitura", p.inventory_at ? ago(p.inventory_at) : "nunca", p.inventory_at ? fmtDateTime.format(new Date(p.inventory_at)) : "aguardando agente")),
    section("Insumos e previsão de troca",
      d.supplies.length ? h("div", { class: "supply-rows" }, ...d.supplies.map((sp) => h("div", { class: `supply-row ${sp.severity}` },
        h("div", { class: "supply-main" }, supplyMeter(sp),
          h("p", { class: "muted small" }, forecastText(sp), sp.last_refill ? ` · última troca ${fmtDate(sp.last_refill)}` : "")),
        sparkline(sp.history, sp.severity))))
        : h("p", { class: "muted" }, "Sem leitura de insumos. Confira se a impressora responde SNMP (comunidade configurada no agente).")),
    h("div", { class: "toolbar sheet-actions" },
      can("abrir_chamados") ? h("button", { class: "btn primary sm", onclick: () => { dlg.close(); ticketDialog({ kind: "manutencao", printer_id: p.id,
        title: open[0] ? open[0].title : "", priority: open.some((i) => i.severity === "critico") ? "urgente" : "normal" }, refresh); } }, "Abrir chamado") : null,
      can("abrir_chamados") ? h("button", { class: "btn sm", onclick: () => { const low = d.supplies.find((x) => x.severity !== "ok" && x.severity !== "desconhecido");
        dlg.close(); ticketDialog({ kind: "insumo", printer_id: p.id, supply_name: low?.name || "", title: low ? `${low.name} em ${low.level_pct}% — ${p.name}` : `Solicitação de insumo — ${p.name}` }, refresh); } }, "Solicitar insumo") : null,
      swap ? h("button", { class: "btn sm", onclick: swap }, "Registrar troca de insumo") : null,
      h("button", { class: "btn sm", onclick: () => { dlg.close(); goJobs({ printer_id: String(p.id) }); } }, "Ver impressões"),
      h("button", { class: "btn sm", onclick: () => { dlg.close(); location.hash = "#impressoras"; } }, "Tarifa e cadastro")),
    section("Dados da impressora", h("div", { class: "kv-grid" },
      kvRow("Modelo / driver", p.driver), kvRow("Endereço IP", p.host_address), kvRow("Porta", p.port_name),
      kvRow("Compartilhamento", p.share_name ? `\\\\${p.server}\\${p.share_name}` : null), kvRow("Colorida", p.is_color ? "Sim" : "Não"),
      kvRow("Controle de impressão", CTRL_MODE_LABEL[p.control_mode] || "Desligado"),
      kvRow("Fornecedor", p.vendor), kvRow("Nº de série", p.serial_number), kvRow("Patrimônio", p.asset_tag)),
      can("gerir_impressoras") ? h("div", { class: "toolbar" }, h("button", { class: "btn sm", onclick: () => contractEditor(p, refresh) }, "Editar fornecedor, série e patrimônio")) : null),
    section(`Chamados ao fornecedor (${d.tickets.length})`, table([
      { t: "Protocolo", v: (t) => h("div", {}, h("strong", {}, t.protocol), h("div", { class: "muted small" }, fmtDateTime.format(new Date(t.opened_at)))) },
      { t: "Chamado", cls: "doc", v: (t) => h("div", {}, h("strong", {}, t.title), h("div", { class: "muted small" }, TICKET_KIND[t.kind])) },
      { t: "Situação", v: (t) => ticketPill(t) },
      { t: "Tempo", v: (t) => hoursText(t.hours_open) },
    ], d.tickets, "Nenhum chamado aberto para esta impressora.", { onRow: (t) => { dlg.close(); ticketDetail(t.id); } })),
    section("Uso nos últimos 30 dias", stackedBars(d.usage.days)),
    section(`Falhas e alertas (${d.incidents.length})`, table([
      { t: "Abertura", v: (i) => fmtDateTime.format(new Date(i.opened_at)) },
      { t: "Ocorrência", cls: "doc", v: (i) => h("div", {}, h("strong", {}, i.title), i.ack_comment ? h("div", { class: "muted small" }, `${i.acknowledged_by}: ${i.ack_comment}`) : null) },
      { t: "Duração", v: (i) => (i.resolved_at ? dur(i.duration_min) : h("span", { class: "neg" }, `aberta há ${dur(i.duration_min)}`)) },
      { t: "Gravidade", v: (i) => pill(`sev-${i.severity}`, SEV[i.severity]) },
    ], d.incidents, "Nenhuma falha registrada para esta impressora.")),
    section(`Trocas de insumo registradas (${d.movements.length})`, table([
      { t: "Quando", v: (m) => fmtDateTime.format(new Date(m.at)) },
      { t: "Item", v: (m) => m.item },
      { t: "Qtd.", r: true, v: (m) => `${Math.abs(m.quantity)} ${m.unit}` },
      { t: "Observação", cls: "doc", v: (m) => m.comment || "—" },
      { t: "Por", v: (m) => m.actor },
    ], d.movements, "Nenhuma troca registrada. Use \"Registrar troca de insumo\" para baixar o estoque e manter o histórico.")),
    d.compatible_stock.length ? section("Estoque compatível", table([
      { t: "Item", v: (i) => h("strong", {}, i.name) },
      { t: "Saldo", r: true, v: (i) => `${int(i.quantity)} ${i.unit}` },
      { t: "Situação", v: (i) => pill(`sev-${i.severity}`, i.quantity <= 0 ? "Zerado" : SEV[i.severity]) },
    ], d.compatible_stock, "", { onRow: (i) => { dlg.close(); itemDetail(i.id); } })) : null);
}

async function itemDetail(id) {
  const [d, printers] = await Promise.all([api(`/api/v1/supplies/items/${id}/detail`), api("/api/v1/printers")]);
  const it = d.item;
  let dlg;
  const refresh = () => { dlg?.close(); itemDetail(id).catch((e) => toast(e.message, true)); if (state.view === "insumos") render(); };
  const maxM = Math.max(1, ...d.months.map((m) => Math.max(m.in, m.out)));
  const months = d.months.length ? h("div", { class: "mbars" }, ...d.months.map((m) => h("div", { class: "mbar", title: `${monthLabel(m.month)}: +${m.in} / -${m.out}` },
    h("div", { class: "mbar-cols" }, h("span", { class: "in", style: `height:${(m.in / maxM) * 100}%` }), h("span", { class: "out", style: `height:${(m.out / maxM) * 100}%` })),
    h("small", {}, m.month.slice(5) + "/" + m.month.slice(2, 4)))))
    : h("p", { class: "muted" }, "Sem movimentações ainda.");
  dlg = sheet(`${KIND_LABEL[it.kind] || it.kind}${it.compatible_models ? " · " + it.compatible_models : ""}`, it.name,
    h("div", { class: "sheet-badges" }, pill(`sev-${it.severity}`, it.quantity <= 0 ? "Zerado" : it.severity === "ok" ? "Estoque normal" : "Abaixo do mínimo"), it.active ? null : pill("neutral", "Inativo")),
    h("div", { class: "stats" },
      stat("Saldo", `${int(it.quantity)} ${it.unit}`, `mínimo ${int(it.min_quantity)}`, it.severity !== "ok" ? "bad" : ""),
      stat("Cobertura", d.coverage_days == null ? "—" : `${int(d.coverage_days)} dias`, d.coverage_days == null ? "sem saídas nos últimos 90 dias" : `consumo de ~${fmtNum1.format(d.per_month)} por mês`),
      stat("Sugestão de compra", d.suggested_order ? `${int(d.suggested_order)} ${it.unit}` : "—", d.suggested_order ? "para 60 dias + mínimo" : "estoque suficiente"),
      stat("Valor em estoque", d.stock_value == null ? "—" : money(d.stock_value), it.unit_cost ? `${money(it.unit_cost)} por ${it.unit}` : "custo unitário não informado")),
    can("gerir_insumos") ? h("div", { class: "toolbar sheet-actions" },
      h("button", { class: "btn primary sm", onclick: () => stockMove(it, 1, printers, null, refresh) }, "Registrar entrada"),
      h("button", { class: "btn sm", onclick: () => stockMove(it, -1, printers, null, refresh) }, "Registrar saída")) : null,
    section("Entradas e saídas por mês", h("div", { class: "legend" }, h("span", {}, h("i", { style: "background:var(--verde)" }), "Entradas"),
      h("span", {}, h("i", { style: "background:#e8710a" }), "Saídas")), months),
    d.printers.length ? section("Impressoras que mais consumiram", rankList(d.printers.map((x) => ({ name: x.printer, pages: x.quantity })),
      { fmt: (r) => `${int(r.pages)} ${it.unit}` })) : null,
    section(`Movimentações (${d.movements.length})`, table([
      { t: "Quando", v: (m) => fmtDateTime.format(new Date(m.at)) },
      { t: "Qtd.", r: true, v: (m) => h("strong", { class: m.quantity > 0 ? "pos" : "neg" }, `${m.quantity > 0 ? "+" : ""}${m.quantity}`) },
      { t: "Impressora", v: (m) => m.printer || "—" },
      { t: "Observação", cls: "doc", v: (m) => m.comment || "—" },
      { t: "Por", v: (m) => m.actor },
    ], d.movements, "Nenhuma movimentação.")));
}

const REF_ACTIONS = {
  printer: (a, close) => h("button", { class: "btn primary sm", onclick: () => { close(); printerHealth(a.ref_id).catch((e) => toast(e.message, true)); } }, "Abrir ficha da impressora"),
  item: (a, close) => h("button", { class: "btn primary sm", onclick: () => { close(); itemDetail(a.ref_id).catch((e) => toast(e.message, true)); } }, "Abrir item do estoque"),
  server: (a, close) => h("button", { class: "btn primary sm", onclick: () => { close(); location.hash = "#servidores"; } }, "Abrir servidores"),
  department: (a, close) => h("button", { class: "btn primary sm", onclick: () => { close(); goJobs({ department_id: String(a.ref_id) }); } }, "Ver impressões do setor"),
  quota: (a, close) => h("button", { class: "btn primary sm", onclick: () => { close(); location.hash = "#cotas"; } }, "Abrir cotas"),
};

function alertDetail(a, reload) {
  let dlg;
  const close = () => dlg.close();
  const ack = () => openModal("Reconhecer alerta", [{ name: "comment", label: "Comentário (opcional)", max: 255, placeholder: "Ex.: chamado 4521 aberto, técnico a caminho" }], {
    submit: "Reconhecer", intro: "Indica que alguém já está tratando. Os lembretes diários por e-mail param até o alerta piorar ou ser resolvido.",
    onSubmit: async (v) => { await api("/api/v1/alerts/ack", { method: "POST", body: { key: a.key, comment: v.comment } }); toast("Alerta reconhecido."); close(); reload(); } });
  const unack = async () => { await api(`/api/v1/alerts/ack?key=${encodeURIComponent(a.key)}`, { method: "DELETE" }); toast("Reconhecimento desfeito."); close(); reload(); };
  dlg = sheet(a.topic_label || a.topic, a.title,
    h("div", { class: "sheet-badges" }, pill(`sev-${a.severity}`, SEV[a.severity]), a.acknowledged_at ? pill("neutral", "Reconhecido") : null),
    a.detail ? h("p", {}, a.detail) : null,
    a.lines?.length ? h("ul", { class: "alert-lines" }, ...a.lines.map((l) => h("li", {}, l))) : null,
    a.action ? h("div", { class: `action-box ${a.severity}` }, h("strong", {}, "O que fazer"), h("p", {}, a.action)) : null,
    h("div", { class: "kv-grid" },
      kvRow("Ativo desde", a.first_seen ? `${fmtDateTime.format(new Date(a.first_seen))} (${ago(a.first_seen)})` : "Primeira verificação automática ainda não rodou"),
      kvRow("Avisos por e-mail", a.notify_count ? `${a.notify_count} (último ${ago(a.last_sent)})` : "Nenhum ainda"),
      kvRow("Reconhecido por", a.acknowledged_by ? `${a.acknowledged_by} · ${ago(a.acknowledged_at)}` : "Ninguém"),
      kvRow("Comentário", a.ack_comment)),
    h("div", { class: "toolbar sheet-actions" },
      a.ref_kind && REF_ACTIONS[a.ref_kind] ? REF_ACTIONS[a.ref_kind](a, close) : null,
      a.ref_kind === "printer" && can("abrir_chamados") ? h("button", { class: "btn sm", onclick: () => { close();
        const insumo = a.topic === "insumos";
        ticketDialog({ kind: insumo ? "insumo" : "manutencao", printer_id: a.ref_id, title: a.title, alert_key: a.key,
          supply_name: insumo ? a.title.split(" em ")[0] : "", priority: a.severity === "critico" && !insumo ? "urgente" : "normal",
          description: [a.detail, a.action ? `Orientação: ${a.action}` : ""].filter(Boolean).join("\n") }, reload); } },
        a.topic === "insumos" ? "Solicitar insumo ao fornecedor" : "Abrir chamado ao fornecedor") : null,
      can("gerir_alertas") ? (a.acknowledged_at ? h("button", { class: "btn sm", onclick: () => unack().catch((e) => toast(e.message, true)) }, "Desfazer reconhecimento")
        : h("button", { class: "btn sm", onclick: ack }, "Reconhecer")) : null));
}

$("#menu")?.addEventListener("click", () => $("#shell").classList.toggle("nav-open"));
/* menu recolhível: trilho de ícones que abre ao passar o mouse; o botão fixa aberto (preferência local) */
function setPinned(on) {
  $("#shell").classList.toggle("nav-pinned", on);
  const pin = $("#pin");
  if (pin) { pin.setAttribute("aria-pressed", String(on)); pin.title = pin.ariaLabel = on ? "Recolher o menu" : "Manter o menu aberto"; }
  try { localStorage.setItem("bilhetador.menu", on ? "aberto" : "recolhido"); } catch { /* armazenamento indisponível */ }
}
/* aparência: modo claro/escuro/sistema e cor de destaque, guardados no navegador (theme.js aplica antes da pintura) */
function rerender() { if (!state.me) return; clearInterval(state.timer); render(); }
function setupTheme() {
  const box = $("#theme"); if (!box) return;
  const sync = () => {
    const pref = window.bilhetadorTema.get();
    box.querySelectorAll("[data-modo]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.modo === pref.modo)));
    box.querySelectorAll("[data-cor]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.cor === pref.cor)));
    box.querySelectorAll("[data-menu]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.menu === pref.menu)));
  };
  box.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-modo],button[data-cor],button[data-menu]"); if (!b || !box.contains(b)) return;
    window.bilhetadorTema.set(b.dataset.modo ? { modo: b.dataset.modo } : b.dataset.cor ? { cor: b.dataset.cor } : { menu: b.dataset.menu });
    sync();
    rerender(); // redesenha os gráficos com as cores novas
  });
  document.addEventListener("click", (e) => { if (box.open && !box.contains(e.target)) box.open = false; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && box.open) { box.open = false; box.querySelector("summary").focus(); } });
  window.addEventListener("bilhetador:tema", rerender);
  sync();
}
setupTheme();
/* grupos do menu recolhíveis (só visual; o item da tela aberta continua à vista) */
function setupNavGroups() {
  const nav = $("#nav"); if (!nav) return;
  const KEY = "bilhetador.menu.grupos";
  let closed = [];
  try { closed = JSON.parse(localStorage.getItem(KEY) || "[]").filter((c) => typeof c === "string"); } catch { closed = []; }
  const apply = () => {
    nav.dataset.fechado = closed.join(" ");
    nav.querySelectorAll(".nav-label").forEach((l) => l.setAttribute("aria-expanded", String(!closed.includes(l.dataset.cat))));
  };
  nav.addEventListener("click", (e) => {
    const l = e.target.closest(".nav-label"); if (!l) return;
    const cat = l.dataset.cat;
    closed = closed.includes(cat) ? closed.filter((c) => c !== cat) : [...closed, cat];
    try { localStorage.setItem(KEY, JSON.stringify(closed)); } catch { /* armazenamento indisponível */ }
    apply();
  });
  apply();
}
setupNavGroups();
$("#pin")?.addEventListener("click", () => setPinned(!$("#shell").classList.contains("nav-pinned")));
try { setPinned(localStorage.getItem("bilhetador.menu") === "aberto"); } catch { setPinned(false); }
$("#scrim")?.addEventListener("click", () => $("#shell").classList.remove("nav-open"));
boot();
