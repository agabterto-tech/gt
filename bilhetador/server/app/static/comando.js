/* Bilhetador — busca rápida (Ctrl+K): telas, ações, usuários e impressoras num campo só. */
"use strict";

function commandActions() {
  const go = (hash) => () => { location.hash = hash; };
  const theme = (pref) => () => { window.bilhetadorTema.set(pref); setupTheme.sync(); rerender(); };
  const dark = document.documentElement.dataset.tema === "escuro";
  return [
    can("gerir_acessos") && { group: "Ações", label: "Novo acesso ao painel", hint: "Administrar usuários", run: go("#acessos/contas/+") },
    can("gerir_acessos") && { group: "Ações", label: "Ver sessões abertas", hint: "Administrar usuários", run: go("#acessos/sessoes") },
    can("gerir_acessos") && { group: "Ações", label: "Política de senha e bloqueio", hint: "Administrar usuários", run: go("#acessos/politica") },
    { group: "Ações", label: "Minha conta", hint: "Senha, duas etapas e sessões", run: go("#conta") },
    { group: "Ações", label: dark ? "Mudar para o modo claro" : "Mudar para o modo escuro", hint: "Aparência", run: theme({ modo: dark ? "claro" : "escuro" }) },
    { group: "Ações", label: "Sair", hint: "Encerrar esta sessão", run: () => $("#logout").click() },
  ].filter(Boolean);
}
const commandScreens = () => [...document.querySelectorAll("#nav a")].filter((a) => !a.hidden).map((a) => ({
  group: "Telas", label: $(".nav-text", a).textContent, hint: VIEWS[a.dataset.view].eyebrow, run: () => { location.hash = a.hash; } }));

/* usuários e impressoras vêm da API; sem permissão ou sem rede a busca segue só com telas e ações */
async function commandRemote(q) {
  if (isPortal() || q.length < 2) return [];
  const [users, lk] = await Promise.all([
    can("ver_relatorios") ? api(`/api/v1/users?${new URLSearchParams({ q, page_size: 6 })}`).catch(() => null) : null,
    lookups().catch(() => null)]);
  return [
    ...(users?.items || []).map((u) => ({ group: "Usuários", label: u.display_name || u.username, hint: [u.username, u.department].filter(Boolean).join(" · "),
      run: () => { location.hash = `#usuario/${u.id}`; } })),
    ...(lk?.printers || []).filter((p) => has(`${p.name} ${p.location}`, q)).slice(0, 6).map((p) => ({ group: "Impressoras", label: p.name, hint: p.location || "",
      run: () => printerHealth(p.id).catch((e) => toast(e.message, true)) })),
  ];
}

const plain = (v) => String(v).normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();

function openCommand() {
  if (!state.me || state.me.pending || $("dialog[open]")) return;
  const local = [...commandScreens(), ...commandActions()];
  const input = h("input", { type: "text", role: "combobox", "aria-expanded": "true", "aria-controls": "cmdk-list", "aria-autocomplete": "list",
    "aria-label": "Buscar tela, ação, usuário ou impressora", placeholder: "Buscar tela, ação, usuário ou impressora", autocomplete: "off", spellcheck: "false" });
  const list = h("div", { id: "cmdk-list", class: "cmdk-list", role: "listbox", "aria-label": "Resultados" });
  const dlg = h("dialog", { class: "cmdk", "aria-label": "Busca rápida" }, h("div", { class: "cmdk-head" }, input, h("kbd", {}, "Esc")), list);
  let items = [], at = 0, seq = 0, timer;

  const choose = (it) => { dlg.close(); it.run(); };
  const mark = (i) => {
    if (!items.length) return;
    at = (i + items.length) % items.length;
    list.querySelectorAll("[role=option]").forEach((el, n) => {
      el.setAttribute("aria-selected", String(n === at));
      if (n === at) { el.scrollIntoView({ block: "nearest" }); input.setAttribute("aria-activedescendant", el.id); }
    });
  };
  const paint = (found) => {
    items = found;
    let group = null;
    list.replaceChildren(...(found.length ? found.flatMap((it, n) => {
      const row = h("div", { id: `cmdk-${n}`, class: "cmdk-item", role: "option", onclick: () => choose(it), onmousemove: () => { if (at !== n) mark(n); } },
        h("strong", {}, it.label), h("span", {}, it.hint));
      const title = it.group !== group ? h("p", { class: "cmdk-group", role: "presentation" }, it.group) : null;
      group = it.group;
      return title ? [title, row] : [row];
    }) : [h("p", { class: "empty" }, "Nada encontrado. Tente o nome da tela, da pessoa ou da impressora.")]));
    mark(0);
  };
  const search = () => {
    const q = input.value.trim(), mine = ++seq;
    const hits = local.filter((it) => plain(`${it.label} ${it.hint}`).includes(plain(q)));
    paint(hits);
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const remote = await commandRemote(q);
      if (mine === seq && dlg.open && remote.length) { const keep = at; paint([...hits, ...remote]); mark(keep); }
    }, 180);
  };
  input.addEventListener("input", search);
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); mark(at + 1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); mark(at - 1); }
    else if (e.key === "Enter" && items[at]) { e.preventDefault(); choose(items[at]); }
  });
  dlg.addEventListener("close", () => { clearTimeout(timer); dlg.remove(); });
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  document.body.append(dlg);
  dlg.showModal();
  search();
  input.focus();
}
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "k") {
    e.preventDefault();
    const open = $("dialog.cmdk");
    if (open) open.close(); else openCommand();
  }
});
document.addEventListener("click", (e) => { if (e.target.closest("#cmdk-open")) openCommand(); });
