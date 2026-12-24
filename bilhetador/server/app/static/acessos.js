/* Bilhetador — administração de usuários do painel (contas, perfis, sessões e política) e "Minha conta". */
"use strict";

const ACCESS_TABS = [["contas", "Contas"], ["perfis", "Perfis"], ["sessoes", "Sessões"], ["politica", "Política de segurança"]];
const ACCESS_STATE = { ativo: ["online", "Ativo"], bloqueado: ["excedida", "Bloqueado"], vencido: ["alerta", "Vencido"], desativado: ["neutral", "Desativado"] };
const SESSION_KIND = { env: "Administrador do servidor", acct: "Conta do painel", group: "Grupo do AD", self: "Portal do colaborador" };
const REQUIRE_2FA = [["none", "Opcional para todos"], ["admins", "Obrigatória para quem administra acessos"], ["all", "Obrigatória para todas as contas"]];
const initialsOf = (name) => String(name || "?").split(/[\s._-]+/).filter(Boolean).map((p) => p[0]).slice(0, 2).join("").toUpperCase();
const field = (label, input, hint) => h("label", {}, label, input, hint ? h("small", { class: "hint" }, hint) : null);
const toggle = (label, checked, hint, attrs = {}) => {
  const input = h("input", { type: "checkbox", role: "switch", checked, ...attrs });
  return { input, el: h("label", { class: "switch" }, h("span", { class: "switch-text" }, label, hint ? h("small", { class: "hint" }, hint) : null), input) };
};
/* "Chrome no Windows" a partir do user-agent: só para a pessoa reconhecer o aparelho */
function deviceName(ua) {
  if (!ua) return "Aparelho não identificado";
  const find = (list) => list.find(([re]) => re.test(ua))?.[1];
  const app = find([[/Edg\//, "Edge"], [/OPR\//, "Opera"], [/Firefox\//, "Firefox"], [/Chrome\//, "Chrome"], [/Safari\//, "Safari"]]);
  const os = find([[/Windows/, "Windows"], [/Android/, "Android"], [/iPhone|iPad/, "iOS"], [/Mac OS/, "macOS"], [/Linux/, "Linux"]]);
  return app && os ? `${app} no ${os}` : app || os || ua.slice(0, 40);
}
async function copyText(text, done = "Copiado.") {
  try { await navigator.clipboard.writeText(text); toast(done); }
  catch { toast("O navegador não deixou copiar. Selecione o texto e use Ctrl+C.", true); }
}
/* senha forte sem caracteres que se confundem (0/O, 1/l/I) */
function strongPassword(size) {
  const sets = ["ABCDEFGHJKLMNPQRSTUVWXYZ", "abcdefghijkmnopqrstuvwxyz", "23456789", "#@%+=?!"];
  const pick = (n) => { const max = Math.floor(2 ** 32 / n) * n, buf = new Uint32Array(1); do crypto.getRandomValues(buf); while (buf[0] >= max); return buf[0] % n; };
  const all = sets.join(""), out = sets.map((x) => x[pick(x.length)]);
  while (out.length < Math.max(size, 14)) out.push(all[pick(all.length)]);
  for (let i = out.length - 1; i > 0; i--) { const j = pick(i + 1); [out[i], out[j]] = [out[j], out[i]]; }
  return out.join("");
}
function passwordField(pol, label = "Senha") {
  const input = h("input", { type: "text", autocomplete: "off", spellcheck: "false", maxlength: 128, class: "mono" });
  const rule = `Mínimo de ${pol.password_min_length} caracteres${pol.password_mixed ? ", com maiúscula, minúscula, número e símbolo" : ""}.`;
  return { input, el: h("div", { class: "pwd" }, field(label, input, rule), h("div", { class: "toolbar" },
    h("button", { type: "button", class: "btn sm", onclick: () => { input.value = strongPassword(pol.password_min_length); input.dispatchEvent(new Event("input", { bubbles: true })); } }, "Gerar senha"),
    h("button", { type: "button", class: "btn sm", onclick: () => (input.value ? copyText(input.value, "Senha copiada.") : toast("Digite ou gere uma senha primeiro.", true)) }, "Copiar"))) };
}
const sessionCells = (reload, close) => [
  { t: "Aparelho", v: (x) => h("div", {}, h("strong", {}, deviceName(x.user_agent)), h("div", { class: "muted small" }, x.ip || "IP não informado")) },
  { t: "Entrou", v: (x) => fmtDateTime.format(new Date(x.created_at)) },
  { t: "Última atividade", v: (x) => ago(x.last_seen_at) },
  { t: "", cls: "actions", v: (x) => (x.current ? pill("online", "Esta sessão") : h("button", { type: "button", class: "btn sm", onclick: async () => {
    try { await close(x); toast("Sessão encerrada."); reload(); } catch (e) { toast(e.message, true); }
  } }, "Encerrar")) },
];

/* ---------- administração ---------- */
async function viewAccess() {
  const tab = ACCESS_TABS.some(([k]) => k === state.param) ? state.param : "contas";
  const nav = h("nav", { class: "tabs", "aria-label": "Administração de usuários" }, ACCESS_TABS.map(([k, label]) =>
    h("a", { href: `#acessos/${k}`, "aria-current": k === tab ? "page" : null }, label)));
  const body = await { contas: accessAccounts, perfis: accessRoles, sessoes: accessSessions, politica: accessPolicy }[tab]();
  return [nav, ...[body].flat()];
}

const accountsCard = (...args) => { const el = card(...args); el.classList.add("accounts"); return el; };
async function accessAccounts() {
  const [meta, accounts, depts, view, pol] = await Promise.all([api("/api/v1/access/meta"), api("/api/v1/access/accounts"),
    api("/api/v1/departments"), api("/api/v1/access/overview"), api("/api/v1/access/policy")]);
  const deptName = Object.fromEntries(depts.map((d) => [d.id, d.name]));
  const ctx = { meta, depts, pol };
  const st = fs("acessos"), selected = new Set();
  const leave = () => { if (state.extra) history.replaceState(null, "", "#acessos/contas"); state.extra = null; };
  const open = (a, preset) => accountDrawer(a, ctx, preset, leave);

  const old = Date.now() - view.stale_days * 864e5;
  const FLAGS = { ad: (a) => a.auth === "ad", local: (a) => a.auth === "local", online: (a) => a.online, admins: (a) => a.permissions.includes("gerir_acessos"), no2fa: (a) => a.active && !a.totp_enabled,
    locked: (a) => a.state === "bloqueado", stale: (a) => ["ativo", "bloqueado"].includes(a.state) && new Date(a.last_login_at || a.created_at) < old,
    expiring: (a) => a.active && a.expires_at && new Date(a.expires_at) < Date.now() + 7 * 864e5 };
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Login, nome, e-mail ou cargo", wide: true },
    { key: "role", label: "Perfil", type: "select", options: opt("Todos", meta.roles.map((r) => [r.key, r.label])) },
    { key: "state", label: "Situação", type: "select", options: opt("Todas", Object.entries(ACCESS_STATE).map(([k, [, l]]) => [k, l])) },
    { key: "flag", label: "Mostrar", type: "select", options: [["", "Todas as contas"], ["online", "Online agora"], ["admins", "Quem administra acessos"], ["no2fa", "Sem duas etapas"],
      ["locked", "Bloqueadas por tentativas"], ["stale", `Sem uso há ${view.stale_days} dias`], ["expiring", "Vencem em até 7 dias"], ["ad", "Entram com a senha da rede"], ["local", "Entram com senha do painel"]] },
    { key: "perm", label: "Com a permissão", type: "select", options: opt("Qualquer", meta.permissions.map((p) => [p.key, p.label])) },
  ];
  const show = (patch) => { Object.assign(st, { q: "", role: "", state: "", flag: "", perm: "" }, patch); render(); };
  const metric = (value, label, act) => h(act ? "button" : "div", { type: act ? "button" : null, class: "metric", onclick: act }, h("strong", { class: "num" }, value), h("span", {}, label));
  const notices = [
    view.locked && [`${int(view.locked)} ${view.locked === 1 ? "conta bloqueada" : "contas bloqueadas"} por excesso de tentativas`, "locked"],
    view.expiring && [`${int(view.expiring)} ${view.expiring === 1 ? "acesso vence" : "acessos vencem"} em até 7 dias`, "expiring"],
    view.stale && [`${int(view.stale)} ${view.stale === 1 ? "conta sem uso" : "contas sem uso"} há mais de ${view.stale_days} dias`, "stale"],
  ].filter(Boolean);

  const bulkSelect = h("select", { "aria-label": "Ação em lote" }, [["set_role", "Mudar o perfil"], ["activate", "Ativar"], ["deactivate", "Desativar"],
    ["require_password", "Exigir troca de senha"], ["close_sessions", "Encerrar sessões"]].map(([v, l]) => h("option", { value: v }, l)));
  const count = h("strong");
  const bar = h("div", { class: "bulkbar", hidden: true }, count, bulkSelect,
    h("button", { type: "button", class: "btn primary sm", onclick: () => runBulk() }, "Aplicar"),
    h("button", { type: "button", class: "btn sm", onclick: () => { selected.clear(); render(); } }, "Limpar seleção"));
  const sync = () => { bar.hidden = !selected.size; count.textContent = `${int(selected.size)} selecionada(s)`; };
  function runBulk() {
    const action = bulkSelect.value, label = bulkSelect.selectedOptions[0].textContent;
    const send = async (role) => { const r = await api("/api/v1/access/accounts/bulk", { method: "POST", body: { ids: [...selected], action, role } });
      toast(`${int(r.affected)} conta(s) atualizada(s).`); render(); };
    if (action === "set_role") openModal(label, [{ name: "role", label: "Perfil", type: "select", options: meta.roles.filter((r) => r.key !== "personalizado").map((r) => [r.key, r.label]) }],
      { submit: "Mudar o perfil", onSubmit: (v) => send(v.role) });
    else confirmBox(label, { activate: "As contas voltam a entrar no painel.", deactivate: "As contas perdem o acesso na hora.", close_sessions: "As pessoas precisam entrar de novo.",
      require_password: "Vale para contas com senha do painel. A senha do AD é trocada no Windows." }[action], label, () => send(), action === "deactivate");
  }

  const result = await withFilters(defs, st, () => {
    const rows = accounts.filter((a) => has(`${a.username} ${a.display_name} ${a.email} ${a.job_title}`, st.q) && (!st.role || a.role === st.role) && (!st.state || a.state === st.state)
      && (!st.flag || FLAGS[st.flag](a)) && (!st.perm || a.permissions.includes(st.perm)));
    selected.clear(); sync();
    const boxes = [];
    const box = (a) => { const c = h("input", { type: "checkbox", "aria-label": `Selecionar ${a.username}` });
      c.addEventListener("change", () => { c.checked ? selected.add(a.id) : selected.delete(a.id); sync(); }); boxes.push([c, a]); return c; };
    const all = h("input", { type: "checkbox", "aria-label": "Selecionar todas" });
    all.addEventListener("change", () => { boxes.forEach(([c, a]) => { c.checked = all.checked; all.checked ? selected.add(a.id) : selected.delete(a.id); }); sync(); });
    return accountsCard(`Contas (${int(rows.length)})`, h("div", { class: "toolbar" },
      h("button", { type: "button", class: "btn primary sm", onclick: () => open(null) }, "Novo acesso"),
      exportMenu((f) => `/api/v1/access/accounts/export?fmt=${f}`, "Relatório de acessos")), bar,
    table([
      { t: all, cls: "sel", v: box },
      { t: "Pessoa", v: (a) => h("div", { class: "person" }, h("span", { class: `avatar${a.online ? " on" : ""}`, title: a.online ? "Online agora" : null }, initialsOf(a.display_name || a.username)),
        h("div", {}, h("strong", {}, a.display_name || a.username), h("div", { class: "muted small" }, [a.username, a.job_title].filter(Boolean).join(" · ")))) },
      { t: "Perfil", v: (a) => h("div", {}, a.role_label, h("div", { class: "muted small" }, `${int(a.permissions.length)} de ${meta.permissions.length} permissões`)) },
      { t: "Setores", cls: "doc", v: (a) => (a.department_ids.length ? a.department_ids.map((id) => deptName[id] || id).join(", ") : "Todos") },
      { t: "Entrada", v: (a) => h("div", {}, a.auth === "ad" ? "Senha da rede (AD)" : "Senha do painel", h("div", { class: "muted small" }, a.totp_enabled ? "Duas etapas ativas" : "Sem duas etapas")) },
      { t: "Último login", v: (a) => (a.last_login_at ? h("span", { title: fmtDateTime.format(new Date(a.last_login_at)) }, ago(a.last_login_at)) : "Nunca entrou") },
      { t: "Situação", v: (a) => h("div", {}, pill(...ACCESS_STATE[a.state]), a.expires_at && a.state === "ativo" ? h("div", { class: "muted small" }, `Até ${new Date(a.expires_at).toLocaleDateString("pt-BR")}`) : null) },
      { t: "", cls: "actions", v: (a) => h("button", { type: "button", class: "btn sm", onclick: () => open(a) }, "Gerenciar") },
    ], rows, accounts.length ? "Nenhuma conta com esses filtros." : "Nenhuma conta ainda. Clique em Novo acesso para cadastrar a primeira pessoa.", { onRow: open }));
  });

  if (state.extra) {  // aberto por link: "+" cria, um login abre a conta (ou já começa o cadastro dele)
    const login = decodeURIComponent(state.extra);
    const found = accounts.find((a) => a.username === login.toLowerCase());
    queueMicrotask(() => open(found || null, login === "+" ? null : { username: login }));
  }
  return [
    h("section", { class: "metrics", "aria-label": "Resumo dos acessos" },
      metric(int(view.active), "contas ativas", () => show({ state: "ativo" })),
      metric(int(view.online), view.online === 1 ? "pessoa online agora" : "pessoas online agora", () => { location.hash = "#acessos/sessoes"; }),
      metric(int(view.admins), view.admins === 1 ? "administra acessos" : "administram acessos", () => show({ flag: "admins" })),
      metric(`${int(view.with_2fa)} de ${int(view.active)}`, "com duas etapas", () => show({ flag: "no2fa" })),
      metric(int(view.failed_24h), "logins recusados em 24 h", can("ver_auditoria") ? () => { Object.assign(fs("auditoria"), { action: "login_falhou" }); location.hash = "#auditoria"; } : null)),
    notices.length ? h("div", { class: "notices" }, notices.map(([text, flag]) => h("button", { type: "button", onclick: () => show({ flag }) }, text, h("span", {}, "Ver contas")))) : null,
    ...result,
    h("p", { class: "muted small" }, "Quem não tem conta aqui, mas está nos grupos do AD configurados no servidor, entra como Administrador ou Consulta. O administrador do arquivo .env sempre tem acesso total e não usa duas etapas."),
  ].filter(Boolean);
}

/* permissões agrupadas; `locked` mostra o que o perfil dá, sem deixar editar */
function permissionEditor(meta, initial) {
  const label = Object.fromEntries(meta.permissions.map((p) => [p.key, p.label]));
  const chosen = new Set(initial);
  const items = {};
  const heads = [];
  const paint = (locked) => {
    for (const [k, t] of Object.entries(items)) {
      t.input.checked = chosen.has(k);
      t.input.disabled = locked || !can(k);
      t.el.title = !locked && !can(k) ? "Você não tem essa permissão, então não pode concedê-la" : "";
    }
    heads.forEach(([el, keys]) => { el.textContent = `${keys.filter((k) => chosen.has(k)).length} de ${keys.length}`; });
  };
  let locked = false;
  const el = h("div", { class: "perm-groups" }, meta.groups.map((g) => {
    const n = h("span", { class: "muted small num" });
    heads.push([n, g.permissions]);
    return h("fieldset", { class: "fs" }, h("legend", {}, g.label, " ", n), g.permissions.map((k) => {
      items[k] = toggle(label[k], chosen.has(k));
      items[k].input.addEventListener("change", () => { items[k].input.checked ? chosen.add(k) : chosen.delete(k); paint(locked); });
      return items[k].el;
    }));
  }));
  paint(false);
  return { el, chosen, set: (keys) => { chosen.clear(); keys.forEach((k) => chosen.add(k)); paint(locked); }, lock: (on) => { locked = on; paint(on); } };
}

/* painel lateral com abas; avisa antes de descartar o que não foi salvo */
function drawer({ head, tabs, submit, onSubmit, onClose }) {
  const err = h("p", { class: "form-error", role: "alert" });
  const dlg = h("dialog", { class: "modal drawer" });
  let dirty = false;
  const save = submit ? h("button", { class: "btn primary" }, submit) : null;
  const normal = h("div", { class: "drawer-foot" }, err, h("button", { type: "button", class: "btn", onclick: () => tryClose() }, submit ? "Cancelar" : "Fechar"), save);
  const ask = h("div", { class: "drawer-foot", hidden: true }, h("p", {}, "Há alterações não salvas."),
    h("button", { type: "button", class: "btn", onclick: () => { ask.hidden = true; normal.hidden = false; } }, "Continuar editando"),
    h("button", { type: "button", class: "btn danger", onclick: () => dlg.close() }, "Descartar"));
  const tryClose = () => { if (dirty) { normal.hidden = true; ask.hidden = false; $("button", ask).focus(); } else dlg.close(); };
  const btns = tabs.map((t, i) => h("button", { type: "button", role: "tab", id: `tab-${i}`, "aria-controls": `painel-${i}`, onclick: () => pick(i) }, t.label));
  const panels = tabs.map((t, i) => h("div", { role: "tabpanel", id: `painel-${i}`, "aria-labelledby": `tab-${i}`, class: "drawer-panel" }, t.body));
  const pick = (i) => { btns.forEach((b, n) => { b.setAttribute("aria-selected", String(n === i)); b.tabIndex = n === i ? 0 : -1; panels[n].hidden = n !== i; }); tabs[i].onshow?.(panels[i]); };
  const strip = h("div", { class: "drawer-tabs", role: "tablist", onkeydown: (e) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key]; if (!step) return;
    const n = (btns.findIndex((b) => b.tabIndex === 0) + step + btns.length) % btns.length; pick(n); btns[n].focus();
  } }, btns);
  const form = h("form", { class: "drawer-form", novalidate: true, oninput: () => { dirty = true; }, onsubmit: async (e) => {
    e.preventDefault(); if (!save) return;
    save.disabled = true; err.textContent = "";
    try { await onSubmit(pick); dirty = false; dlg.close(); } catch (er) { err.textContent = er.message; save.disabled = false; }
  } }, h("header", { class: "drawer-head" }, head), tabs.length > 1 ? strip : null, h("div", { class: "drawer-body" }, panels), normal, ask);
  dlg.append(form);
  dlg.addEventListener("cancel", (e) => { if (e.target === dlg && dirty) { e.preventDefault(); tryClose(); } });
  dlg.addEventListener("click", (e) => { if (e.target === dlg) tryClose(); });
  dlg.addEventListener("close", () => { dlg.remove(); onClose?.(); });
  pick(0);
  document.body.append(dlg);
  dlg.showModal();
  return { dlg, pick, close: () => { dirty = false; dlg.close(); } };
}

function accountDrawer(a, { meta, depts, pol }, preset, onClose) {
  const src = a || preset || {};
  const roleOf = Object.fromEntries(meta.roles.map((r) => [r.key, r]));
  const put = (attrs) => h("input", { type: "text", autocomplete: "off", ...attrs });
  let d;
  /* dados */
  const hintsId = "logins-conhecidos";
  const username = put({ value: src.username || "", maxlength: 128, disabled: !!a, required: true, placeholder: "nome.sobrenome", list: hintsId, spellcheck: "false" });
  const name = put({ value: src.display_name || "", maxlength: 255 });
  const email = put({ type: "email", value: src.email || "", maxlength: 255 });
  const job = put({ value: src.job_title || "", maxlength: 128, placeholder: "Ex.: Analista de infraestrutura" });
  const notes = h("textarea", { rows: 3, maxlength: 512, placeholder: "Ex.: chamado que aprovou o acesso" }, src.notes || "");
  const known = h("datalist", { id: hintsId });
  if (!a && can("ver_relatorios")) {  // completa com quem já imprime: evita digitar nome e e-mail
    let t, people = [];
    const fill = () => { const u = people.find((x) => x.username === username.value.trim().toLowerCase()); if (!u) return;
      name.value ||= u.display_name || ""; email.value ||= u.email || ""; };
    const look = async () => {
      const q = username.value.trim(); if (q.length < 2) return;
      try { people = (await api(`/api/v1/users?${new URLSearchParams({ q, page_size: 8 })}`)).items; } catch { return; }
      known.replaceChildren(...people.map((u) => h("option", { value: u.username }, u.display_name || ""))); fill();
    };
    username.addEventListener("input", () => { fill(); clearTimeout(t); t = setTimeout(look, 250); });
    if (username.value) look();
  }
  const active = toggle("Acesso ativo", a ? a.active : true, "Desativar encerra as sessões na hora e mantém o histórico");
  const localDay = (iso8601) => (iso8601 ? localIso(new Date(iso8601)) : "");
  const until = h("input", { type: "date", value: localDay(src.expires_at), min: localIso(new Date()) });
  const data = [h("div", { class: "form-grid" }, field("Login", username, a ? null : "O mesmo do Windows quando a entrada for pelo AD"), field("Nome", name), field("E-mail", email), field("Cargo", job)),
    known, h("div", { class: "form-grid" }, field("Válido até", until, "Vazio = sem prazo. Útil para estagiário, terceiro ou férias"), active.el), field("Observações", notes)];

  /* perfil e permissões */
  const perms = permissionEditor(meta, a ? a.permissions : src.permissions || roleOf.consulta.permissions);
  let role = src.role || "consulta";
  const what = h("p", { class: "muted small" });
  const cards = meta.roles.map((r) => {
    const input = h("input", { type: "radio", name: "perfil", value: r.key });
    input.checked = r.key === role;
    input.addEventListener("change", () => { role = r.key; if (r.key !== "personalizado") perms.set(r.permissions); syncRole(); });
    return h("label", { class: "role-card" }, input, h("strong", {}, r.label), h("small", {}, r.key === "personalizado" ? "Marque uma a uma" : `${r.permissions.length} permissões`));
  });
  const syncRole = () => {
    perms.lock(role !== "personalizado");
    what.textContent = role === "personalizado" ? "Marque o que esta pessoa pode fazer." : "As permissões vêm do perfil. Para ajustar só nesta pessoa, escolha Personalizado: ele parte do perfil atual.";
  };
  syncRole();
  const scope = new Set(src.department_ids || []);
  const scopeNote = h("p", { class: "muted small" });
  const syncScope = () => { scopeNote.textContent = scope.size ? `Vê só usuários, impressões e cotas de ${int(scope.size)} setor(es).` : "Nenhum setor marcado: vê todos."; };
  const deptChips = depts.map((x) => h("button", { type: "button", class: `daychip${scope.has(x.id) ? " on" : ""}`, "aria-pressed": String(scope.has(x.id)), onclick: (e) => {
    scope.has(x.id) ? scope.delete(x.id) : scope.add(x.id);
    e.currentTarget.classList.toggle("on", scope.has(x.id)); e.currentTarget.setAttribute("aria-pressed", String(scope.has(x.id)));
    e.currentTarget.dispatchEvent(new Event("input", { bubbles: true })); syncScope(); } }, x.name));
  syncScope();
  const access = [h("div", { class: "role-cards", role: "radiogroup", "aria-label": "Perfil" }, cards), what, perms.el,
    h("fieldset", { class: "fs" }, h("legend", {}, "Setores que pode ver"), scopeNote, h("div", { class: "days" }, deptChips))];

  /* segurança */
  const auth = h("select", {}, [["ad", "Senha da rede (Active Directory)"], ["local", "Senha do painel"]].map(([v, l]) => h("option", { value: v, selected: v === (src.auth || "ad") }, l)));
  const pwd = passwordField(pol, a?.has_password ? "Nova senha (vazio mantém a atual)" : "Senha");
  const must = toggle("Trocar a senha no próximo login", a ? a.must_change_password : true);
  const localBox = h("div", { class: "local-box" }, pwd.el, must.el);
  const syncAuth = () => { localBox.hidden = auth.value !== "local"; };
  auth.addEventListener("change", syncAuth); syncAuth();
  pwd.input.addEventListener("input", () => { if (pwd.input.value) must.input.checked = true; });
  const act = (label, text, path, done, { danger = false, method = "POST" } = {}) => h("button", { type: "button", class: `btn sm${danger ? " danger" : ""}`, onclick: () => confirmBox(label, text, label, async () => {
    await api(`/api/v1/access/accounts/${a.id}${path}`, { method }); toast(done); d.close(); render(); }, danger) }, label);
  const fact = (label, value, button) => h("div", { class: "fact" }, h("div", {}, h("span", { class: "muted small" }, label), h("strong", {}, value)), button || null);
  const security = [field("Como entra", auth), localBox, a ? h("div", { class: "facts" },
    fact("Duas etapas", a.totp_enabled ? "Ativas" : "Não ativou", a.totp_enabled ? act("Redefinir duas etapas", `Use quando ${a.display_name || a.username} perder o celular. A pessoa volta a entrar só com a senha e ativa de novo em Minha conta.`, "/reset-2fa", "Duas etapas redefinidas.") : null),
    fact("Bloqueio por tentativas", a.locked_until && a.state === "bloqueado" ? `Bloqueada até ${fmtDateTime.format(new Date(a.locked_until))}` : "Sem bloqueio", a.state === "bloqueado" ? act("Desbloquear", "A pessoa pode tentar entrar de novo agora.", "/unlock", "Conta desbloqueada.") : null),
    a.auth === "local" ? fact("Última troca de senha", a.password_changed_at ? fmtDateTime.format(new Date(a.password_changed_at)) : "Sem registro") : null,
    fact("Conta criada em", fmtDateTime.format(new Date(a.created_at)))) : null];

  /* atividade: carrega só quando a aba abre */
  const loadActivity = async (panel) => {
    panel.replaceChildren(h("div", { class: "skeleton" }));
    try {
      const r = await api(`/api/v1/access/accounts/${a.id}/activity`);
      panel.replaceChildren(section(`Sessões abertas (${r.sessions.length})`, table(sessionCells(() => loadActivity(panel), (x) => api(`/api/v1/access/sessions/${x.id}`, { method: "DELETE" })), r.sessions, "Nenhuma sessão aberta.")),
        section("Linha do tempo", r.events.length ? h("ol", { class: "timeline" }, r.events.map((ev) => h("li", {}, h("div", { class: "tl-head" }, h("strong", {}, ev.label), h("span", { class: "muted small" }, fmtDateTime.format(new Date(ev.at)))),
          h("p", { class: "small muted" }, [ev.actor !== a.username ? `por ${ev.actor}` : null, ev.detail].filter(Boolean).join(" · "))))) : h("p", { class: "empty" }, "Nenhum registro ainda.")));
    } catch (e) { panel.replaceChildren(h("p", { class: "empty" }, e.message)); }
  };

  const me = a && state.me.username === a.username;
  const duplicate = () => { d.close(); accountDrawer(null, { meta, depts, pol }, { role: a.role, permissions: a.permissions, department_ids: a.department_ids, auth: a.auth, job_title: a.job_title }, onClose); };
  const head = [h("span", { class: `avatar lg${a?.online ? " on" : ""}` }, a ? initialsOf(a.display_name || a.username) : "+"),
    h("div", { class: "grow" }, h("h2", {}, a ? a.display_name || a.username : "Novo acesso ao painel"),
      h("p", { class: "muted small" }, a ? [a.username, a.role_label, a.last_login_at ? `último login ${ago(a.last_login_at)}` : "nunca entrou"].join(" · ") : "Quem é, o que pode fazer e como entra.")),
    a ? h("div", { class: "toolbar" }, pill(...ACCESS_STATE[a.state]), h("button", { type: "button", class: "btn sm", onclick: duplicate, title: "Novo acesso com o mesmo perfil e setores" }, "Duplicar"),
      me ? null : act("Excluir", `Excluir o acesso de ${a.display_name || a.username}? A pessoa sai na hora. Para suspender por um tempo, desative.`, "", "Acesso excluído.", { danger: true, method: "DELETE" })) : null];

  d = drawer({ head, onClose, submit: a ? "Salvar" : "Criar acesso",
    tabs: [{ label: "Dados", body: data }, { label: "Permissões", body: access }, { label: "Segurança", body: security }, ...(a ? [{ label: "Atividade", body: null, onshow: loadActivity }] : [])],
    onSubmit: async (pick) => {
      const login = username.value.trim(), local = auth.value === "local", password = pwd.input.value;
      if (!a && !/^[A-Za-z0-9._@-]{2,128}$/.test(login)) { pick(0); throw new Error("Login: use letras sem acento, números, ponto, hífen, _ ou @, sem espaços."); }
      if (!email.checkValidity()) { pick(0); throw new Error("E-mail em formato inválido."); }
      if (local && !password && !a?.has_password) { pick(2); throw new Error("Defina uma senha ou clique em Gerar senha."); }
      const body = { display_name: name.value.trim() || null, email: email.value.trim() || null, job_title: job.value.trim() || null, notes: notes.value.trim() || null,
        active: active.input.checked, role, permissions: [...perms.chosen], department_ids: [...scope] };
      if (until.value !== localDay(a?.expires_at)) body.expires_at = until.value ? new Date(`${until.value}T23:59:59`).toISOString() : null;
      if (!a) await api("/api/v1/access/accounts", { method: "POST", body: { ...body, username: login, auth: auth.value, password: local ? password : null, must_change_password: local && must.input.checked } });
      else {
        // a senha vai antes: é ela que permite passar a conta do AD para senha do painel
        if (local && password) await api(`/api/v1/access/accounts/${a.id}/password`, { method: "POST", body: { password, must_change_password: must.input.checked } }).catch((e) => { pick(2); throw e; });
        await api(`/api/v1/access/accounts/${a.id}`, { method: "PATCH", body: { ...body, auth: auth.value, ...(local ? { must_change_password: must.input.checked } : {}) } });
      }
      toast(a ? "Acesso salvo." : "Acesso criado."); render();
    } });
}

/* ---------- perfis ---------- */
async function accessRoles() {
  const meta = await api("/api/v1/access/meta");
  const label = Object.fromEntries(meta.permissions.map((p) => [p.key, p.label]));
  const roles = meta.roles.filter((r) => r.key !== "personalizado");
  const edit = (r, base) => {
    const name = h("input", { type: "text", value: r?.label || "", maxlength: 64, required: true, placeholder: "Ex.: Almoxarifado" });
    const about = h("input", { type: "text", value: r?.description || "", maxlength: 255, placeholder: "Para quem é este perfil" });
    const perms = permissionEditor(meta, (r || base)?.permissions || []);
    const drop = r ? h("button", { type: "button", class: "btn danger sm", disabled: r.accounts > 0, title: r.accounts ? "Mude o perfil das contas antes de excluir" : null,
      onclick: () => confirmBox("Excluir perfil", `Excluir o perfil ${r.label}?`, "Excluir perfil", async () => { await api(`/api/v1/access/roles/${r.id}`, { method: "DELETE" }); toast("Perfil excluído."); d.close(); render(); }, true) }, "Excluir") : null;
    const d = drawer({ submit: r ? "Salvar perfil" : "Criar perfil",
      head: [h("div", { class: "grow" }, h("h2", {}, r ? r.label : "Novo perfil"), h("p", { class: "muted small" }, r?.accounts ? `Vale na hora para ${int(r.accounts)} conta(s).` : base ? `Parte das permissões de ${base.label}.` : "Escolha o que esse perfil pode fazer.")), drop],
      tabs: [{ label: "Perfil", body: [h("div", { class: "form-grid" }, field("Nome", name), field("Descrição", about)), perms.el] }],
      onSubmit: async () => {
        if (name.value.trim().length < 2) throw new Error("Dê um nome ao perfil.");
        await api(`/api/v1/access/roles${r ? `/${r.id}` : ""}`, { method: r ? "PUT" : "POST", body: { name: name.value.trim(), description: about.value.trim() || null, permissions: [...perms.chosen] } });
        toast(r ? "Perfil salvo." : "Perfil criado."); render();
      } });
  };
  const mark = (on) => h("span", { class: on ? "yes" : "no" }, on ? "✓" : "–", h("span", { class: "sr" }, on ? "Sim" : "Não"));
  return card("Perfis e o que cada um pode fazer", h("button", { type: "button", class: "btn primary sm", onclick: () => edit(null) }, "Novo perfil"),
    h("p", { class: "muted" }, "Os quatro primeiros são prontos e não mudam. Duplique um deles para criar o seu: ao editar um perfil seu, todas as contas que o usam mudam junto."),
    h("div", { class: "matrix-wrap", tabindex: "0", role: "region", "aria-label": "Comparação dos perfis" }, h("table", { class: "matrix" },
      h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Permissão"), roles.map((r) => h("th", { scope: "col" }, h("strong", {}, r.label), h("small", {}, `${int(r.accounts)} ${r.accounts === 1 ? "conta" : "contas"}`),
        h("button", { type: "button", class: "btn sm", onclick: () => (r.builtin ? edit(null, r) : edit(r)) }, r.builtin ? "Duplicar" : "Editar"))))),
      meta.groups.map((g) => h("tbody", {}, h("tr", { class: "matrix-group" }, h("th", { scope: "rowgroup", colspan: roles.length + 1 }, g.label)),
        g.permissions.map((k) => h("tr", {}, h("th", { scope: "row" }, label[k]), roles.map((r) => h("td", {}, mark(r.permissions.includes(k)))))))))));
}

/* ---------- sessões ---------- */
async function accessSessions() {
  const rows = await api("/api/v1/access/sessions");
  const defs = [
    { key: "q", label: "Buscar", placeholder: "Login, nome ou IP", wide: true },
    { key: "kind", label: "Tipo", type: "select", options: opt("Todos", Object.entries(SESSION_KIND)) },
  ];
  return withFilters(defs, fs("sessoes"), (st) => {
    const list = rows.filter((x) => has(`${x.username} ${x.display_name} ${x.ip}`, st.q) && (!st.kind || x.kind === st.kind));
    return card(`Sessões abertas (${int(list.length)})`, null, table([
      { t: "Pessoa", v: (x) => h("div", { class: "person" }, h("span", { class: `avatar${Date.now() - new Date(x.last_seen_at) < 3e5 ? " on" : ""}` }, initialsOf(x.display_name || x.username)),
        h("div", {}, h("strong", {}, x.display_name || x.username), h("div", { class: "muted small" }, SESSION_KIND[x.kind] || x.kind))) },
      ...sessionCells(render, (x) => api(`/api/v1/access/sessions/${x.id}`, { method: "DELETE" })),
    ], list, "Nenhuma sessão com esses filtros."));
  });
}

/* ---------- política ---------- */
async function accessPolicy() {
  const p = await api("/api/v1/access/policy");
  const inputs = {};
  const num = (key, label, min, max, hint) => { inputs[key] = h("input", { type: "number", value: p[key], min, max, step: 1, required: true, inputmode: "numeric" }); return field(label, inputs[key], hint); };
  const mixed = toggle("Exigir maiúscula, minúscula, número e símbolo", p.password_mixed);
  const two = h("select", {}, REQUIRE_2FA.map(([v, l]) => h("option", { value: v, selected: v === p.require_2fa }, l)));
  const err = h("p", { class: "form-error", role: "alert" });
  const group = (title, text, ...nodes) => h("section", { class: "policy-row" }, h("div", {}, h("h3", {}, title), h("p", { class: "muted small" }, text)), h("div", { class: "policy-fields" }, nodes));
  const form = h("form", { class: "policy", onsubmit: async (e) => {
    e.preventDefault(); err.textContent = "";
    const body = { password_mixed: mixed.input.checked, require_2fa: two.value, ...Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, Number(el.value)])) };
    try { await api("/api/v1/access/policy", { method: "PUT", body }); toast("Política salva."); render(); } catch (er) { err.textContent = er.message; }
  } },
  group("Duas etapas", "Código do celular além da senha. Protege mesmo quando a senha vaza. Quem ainda não ativou é levado a ativar no próximo acesso.", field("Verificação em duas etapas", two)),
  group("Senha do painel", "Vale para contas com senha do painel. As senhas da rede seguem a política do AD.",
    num("password_min_length", "Tamanho mínimo", 8, 64), num("password_max_days", "Vence depois de (dias)", 0, 730, "0 = não vence"), mixed.el),
  group("Bloqueio por tentativas", "Trava a conta depois de senhas ou códigos errados seguidos. Você pode desbloquear antes do prazo.",
    num("lockout_attempts", "Erros até bloquear", 0, 50, "0 = não bloqueia"), num("lockout_minutes", "Tempo bloqueada (minutos)", 1, 1440)),
  group("Sessão", "Vale para os próximos logins, inclusive no portal do colaborador. A inatividade vale na hora.",
    num("session_minutes", "Duração máxima (minutos)", 15, 10080, "480 = 8 horas"), num("idle_minutes", "Encerrar sem uso após (minutos)", 0, 1440, "0 = não encerra. O painel aberto conta como uso")),
  h("div", { class: "toolbar" }, h("button", { class: "btn primary" }, "Salvar política"), err));
  return card("Regras para entrar no painel", null, form);
}

/* ---------- minha conta ---------- */
function recoveryDialog(codes, done) {
  const text = codes.join("\n");
  const dlg = h("dialog", { class: "modal" }, h("div", { class: "modal-body" }, h("h2", {}, "Guarde os códigos de recuperação"),
    h("p", { class: "muted" }, "Cada código entra uma vez no lugar do aplicativo, se você perder o celular. Eles não aparecem de novo."), h("pre", { class: "codes" }, text),
    h("div", { class: "modal-actions" }, h("button", { type: "button", class: "btn", onclick: () => copyText(text, "Códigos copiados.") }, "Copiar"), h("button", { type: "button", class: "btn primary", onclick: () => dlg.close() }, "Já guardei"))));
  dlg.addEventListener("close", () => { dlg.remove(); done(); });
  document.body.append(dlg); dlg.showModal();
}
async function viewAccount() {
  const p = await api("/api/v1/auth/profile"), a = p.account;
  const refresh = async () => { state.me = await api("/api/v1/auth/me"); if (p.pending && !state.me.pending) { history.replaceState(null, "", location.pathname); startApp(); } else render(); };
  const pendingNote = { senha: "Defina uma senha nova para continuar. A atual foi criada por um administrador ou venceu.", "2fa": "A política de segurança pede a verificação em duas etapas para o seu perfil. Ative abaixo para continuar." }[p.pending];

  const secret = (auto) => h("input", { type: "password", autocomplete: auto, maxlength: 128, required: true });
  const cur = secret("current-password"), neu = secret("new-password"), rep = secret("new-password"), err = h("p", { class: "form-error", role: "alert" });
  const pwdForm = a?.auth === "local" ? card("Senha", null, h("form", { class: "stack-form", onsubmit: async (e) => {
    e.preventDefault(); err.textContent = "";
    if (neu.value !== rep.value) { err.textContent = "As duas senhas novas não são iguais."; return; }
    try { await api("/api/v1/auth/password", { method: "POST", body: { current: cur.value, password: neu.value } }); toast("Senha trocada."); await refresh(); }
    catch (er) { err.textContent = er.message; }
  } }, field("Senha atual", cur), field("Nova senha", neu, `Mínimo de ${p.policy.password_min_length} caracteres${p.policy.password_mixed ? ", com maiúscula, minúscula, número e símbolo" : ""}, sem o seu login.`),
  field("Repita a nova senha", rep), err, h("button", { class: "btn primary" }, "Trocar senha"))) : null;

  const box = h("div", { class: "stack-form" });
  const codeInput = () => h("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: 16, required: true, placeholder: "000000", class: "mono" });
  const askCode = (title, submit, path, done) => openModal(title, [{ name: "code", label: "Código do aplicativo", required: true, max: 16, placeholder: "000000", hint: "Ou um código de recuperação" }],
    { submit, onSubmit: async (v) => done(await api(path, { method: "POST", body: v })) });
  const setup = async () => {
    const r = await api("/api/v1/auth/2fa/setup", { method: "POST" });
    const code = codeInput(), bad = h("p", { class: "form-error", role: "alert" });
    box.replaceChildren(h("div", { class: "qr-row" }, h("img", { src: r.qr, alt: "QR Code para o aplicativo autenticador", width: 190, height: 190 }), h("div", {},
      h("ol", { class: "steps" }, h("li", {}, "Abra o Microsoft Authenticator, o Google Authenticator ou outro aplicativo de códigos."), h("li", {}, "Adicione uma conta e leia o QR Code."), h("li", {}, "Digite o código de 6 números que aparecer.")),
      h("details", {}, h("summary", {}, "Não consigo ler o QR Code"), h("p", { class: "small" }, "Digite esta chave no aplicativo:"), h("code", { class: "keybox" }, r.secret.match(/.{4}/g).join(" "))))),
    h("form", { class: "code-row", onsubmit: async (e) => {
      e.preventDefault(); bad.textContent = "";
      try { const x = await api("/api/v1/auth/2fa/enable", { method: "POST", body: { code: code.value } }); toast("Duas etapas ativas."); recoveryDialog(x.recovery_codes, refresh); }
      catch (er) { bad.textContent = er.message; code.select(); }
    } }, field("Código", code), h("button", { class: "btn primary" }, "Ativar")), bad);
    code.focus();
  };
  if (a?.totp_enabled) box.append(h("p", {}, "Ativa. Você entra com a senha e o código do aplicativo."), h("p", { class: "muted small" }, `${a.recovery_left} de 8 códigos de recuperação ainda sem uso.`), h("div", { class: "toolbar" },
    h("button", { type: "button", class: "btn sm", onclick: () => askCode("Gerar novos códigos de recuperação", "Gerar códigos", "/api/v1/auth/2fa/recovery", (r) => recoveryDialog(r.recovery_codes, render)) }, "Gerar novos códigos"),
    a.totp_required ? null : h("button", { type: "button", class: "btn danger sm", onclick: () => askCode("Desativar as duas etapas", "Desativar", "/api/v1/auth/2fa/disable", () => { toast("Duas etapas desativadas."); render(); }) }, "Desativar")));
  else if (a) box.append(h("p", {}, "Com as duas etapas, só a senha não basta para entrar na sua conta: o painel pede também um código do seu celular."),
    h("button", { type: "button", class: "btn primary", onclick: () => setup().catch((e) => toast(e.message, true)) }, "Ativar duas etapas"));

  const others = p.sessions.filter((x) => !x.current).length;
  return [
    pendingNote ? h("div", { class: "banner atencao" }, pendingNote) : null,
    h("section", { class: "card profile" }, h("span", { class: "avatar lg" }, initialsOf(p.display_name)), h("div", { class: "grow" }, h("h2", {}, p.display_name),
      h("p", { class: "muted" }, [p.username, p.role_label, a?.job_title, a?.email].filter(Boolean).join(" · "))), a?.expires_at ? pill("alerta", `Acesso até ${new Date(a.expires_at).toLocaleDateString("pt-BR")}`) : null),
    p.pending === "2fa" ? null : pwdForm && p.pending === "senha" ? h("div", { class: "narrow" }, pwdForm) : null,
    p.pending === "2fa" ? card("Verificação em duas etapas", null, box) : null,
    !p.pending && a ? h("div", { class: "grid halves" }, card("Verificação em duas etapas", null, box), pwdForm || card("Senha", null, h("p", {}, "Você entra com a senha da rede. Para trocar, use Ctrl+Alt+Del no Windows."))) : null,
    !p.pending && !a ? card("Senha e duas etapas", null, h("p", {}, p.kind === "env" ? "Este é o administrador de contingência: a senha fica no arquivo .env do servidor. No dia a dia, use uma conta própria com duas etapas."
      : "Você entra com a senha da rede. Para trocar, use Ctrl+Alt+Del no Windows.")) : null,
    !p.pending ? card(`Onde você está conectado (${p.sessions.length})`, others ? h("button", { type: "button", class: "btn sm", onclick: async () => {
      try { const r = await api("/api/v1/auth/sessions/close-others", { method: "POST" }); toast(`${int(r.closed)} sessão(ões) encerrada(s).`); render(); } catch (e) { toast(e.message, true); } } }, "Encerrar as outras") : null,
    table(sessionCells(render, (x) => api(`/api/v1/auth/sessions/${x.id}`, { method: "DELETE" })), p.sessions)) : null,
  ].filter(Boolean);
}
