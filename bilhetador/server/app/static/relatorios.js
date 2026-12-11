/* Bilhetador · gráficos comparativos dos relatórios.
   Sem bibliotecas: SVG e HTML montados com h()/s() de app.js (textContent, nunca innerHTML).
   Referência de tipos de gráfico: PaperCut (comparação de períodos, grupos, impacto ambiental, painel de
   volume ao longo do tempo), uniFLOW (top 10 e proporção de cor), Universal Print (cor x PB, frente e verso)
   e PrinterLogic (auditoria por usuário, impressora e horário).
   Cores dos dados fixas na identidade Unimed; o tema de destaque muda só a moldura da tela. */
"use strict";

const VIZ = {
  dow: ["Domingo", "Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado"],
  dowShort: ["Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb"],
  order: [1, 2, 3, 4, 5, 6, 0], // semana começa na segunda
  mes: new Intl.DateTimeFormat("pt-BR", { month: "short" }),
};
const vizColor = (name) => cssVar(`--viz-${name}`);
const shortDate = (iso) => `${iso.slice(8, 10)}/${iso.slice(5, 7)}`;
const longDate = (iso) => iso.split("-").reverse().join("/");
const monthShort = (ym) => {
  const d = new Date(`${ym}-15T12:00:00`);
  return `${VIZ.mes.format(d).replace(".", "")}/${String(d.getFullYear()).slice(2)}`;
};
const pctOf = (part, whole) => (whole ? (100 * part) / whole : 0);

/* ---------- dica flutuante (uma só para a página) ---------- */
function vizTip() {
  let tip = document.getElementById("viz-tip");
  if (!tip) { tip = h("div", { id: "viz-tip", class: "viz-tip", role: "tooltip", hidden: true }); document.body.append(tip); }
  return tip;
}
/* lines: [{ value, label, color? }] — valor em destaque, rótulo secundário */
function showTip(x, y, title, lines) {
  const tip = vizTip();
  tip.replaceChildren(h("div", { class: "viz-tip-title" }, title), ...lines.map((l) => h("div", { class: "viz-tip-row" },
    l.color ? h("i", { style: `background:${l.color}` }) : null, h("strong", {}, l.value), h("span", {}, l.label))));
  tip.hidden = false;
  const r = tip.getBoundingClientRect();
  const left = Math.min(window.innerWidth - r.width - 8, Math.max(8, x + 14));
  const top = y - r.height - 12 < 8 ? y + 16 : y - r.height - 12;
  tip.style.left = `${left}px`; tip.style.top = `${top}px`;
}
const hideTip = () => { const t = document.getElementById("viz-tip"); if (t) t.hidden = true; };
/* liga dica ao passar o mouse e ao focar pelo teclado */
function tipOn(el, title, lines) {
  el.setAttribute("tabindex", "0");
  el.addEventListener("pointermove", (e) => showTip(e.clientX, e.clientY, title, lines()));
  el.addEventListener("pointerleave", hideTip);
  el.addEventListener("focus", () => { const r = el.getBoundingClientRect(); showTip(r.left + r.width / 2, r.top, title, lines()); });
  el.addEventListener("blur", hideTip);
  return el;
}

/* ---------- moldura comum ---------- */
const legend = (items) => h("div", { class: "legend viz-legend" }, items.map(([label, cls, line]) =>
  h("span", {}, h("i", { class: `${line ? "key-line" : "key-box"} ${cls}` }), label)));

/* cartão de gráfico com "Ver dados" (tabela acessível, sem depender de cor ou de mouse) */
function vizCard(title, sub, chart, { legendItems = null, data = null, cls = "" } = {}) {
  const tableBox = data ? h("details", { class: "viz-data" }, h("summary", {}, "Ver dados em tabela"), table(data.cols, data.rows)) : null;
  return h("section", { class: `card viz-card ${cls}` },
    h("div", { class: "card-head" }, h("div", {}, h("h2", {}, title), sub ? h("p", { class: "viz-sub" }, sub) : null), legendItems ? legend(legendItems) : null),
    chart, tableBox);
}

/* desenha um SVG na largura real do cartão e redesenha ao redimensionar */
function responsive(draw, height) {
  const box = h("div", { class: "viz-box", style: `height:${height}px` });
  let lastW = 0;
  const ro = new ResizeObserver(() => {
    const w = Math.round(box.clientWidth);
    if (!w || w === lastW) return;
    lastW = w;
    box.replaceChildren(draw(w, height));
  });
  ro.observe(box);
  return box;
}
function niceMax(v) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v)), n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * p;
}
const compact = (v) => (v >= 10000 ? `${fmtInt.format(Math.round(v / 1000))} mil` : int(v));
function yGrid(svg, { W, P, y, max }) {
  for (let i = 0; i <= 4; i++) {
    const v = (max / 4) * i, yy = y(v);
    svg.append(s("line", { x1: P.l, x2: W - P.r, y1: yy, y2: yy, class: i ? "viz-grid" : "viz-axis" }),
      s("text", { x: P.l - 8, y: yy + 4, "text-anchor": "end" }, compact(v)));
  }
}

/* ---------- indicadores com comparação de período ---------- */
function deltaPill(cur, prev, { invert = false, points = false } = {}) {
  if (!prev && !points) return h("span", { class: "delta flat" }, "sem base anterior");
  const diff = points ? cur - prev : ((cur - prev) / prev) * 100;
  const flat = Math.abs(diff) < (points ? 0.1 : 1);
  const good = invert ? diff < 0 : diff > 0;
  const cls = flat ? "flat" : diff > 0 ? "up" : "down";
  const txt = `${diff > 0 ? "▲" : diff < 0 ? "▼" : "•"} ${fmtPct.format(Math.abs(diff))}${points ? " p.p." : "%"}`;
  return h("span", { class: `delta ${cls}`, title: flat ? "estável" : good ? "subiu" : "caiu" }, txt);
}
function compareKpis(a) {
  const k = a.kpis, p = a.previous, d = a.duplex;
  const known = d.duplex_pages + d.simplex_pages;
  const dupPct = pctOf(d.duplex_pages, known);
  const perJob = k.jobs ? k.pages / k.jobs : 0, prevPerJob = p.jobs ? p.pages / p.jobs : 0;
  const tile = (label, value, prevText, dl) => h("div", { class: "card kpi viz-kpi" },
    h("div", { class: "kpi-top" }, h("div", { class: "label" }, label), kpiIcon(label)),
    h("div", { class: "value num" }, value),
    h("div", { class: "viz-kpi-foot" }, dl, h("span", { class: "muted small" }, prevText)));
  return h("div", { class: "grid viz-kpis" },
    tile("Páginas impressas", int(k.pages), `anterior ${int(p.pages)}`, deltaPill(k.pages, p.pages)),
    tile("Custo estimado", money(k.cost), `anterior ${money(p.cost)}`, deltaPill(Number(k.cost), Number(p.cost))),
    tile("Trabalhos", int(k.jobs), `anterior ${int(p.jobs)}`, deltaPill(k.jobs, p.jobs)),
    tile("Páginas coloridas", `${fmtPct.format(k.color_pct)}%`, `anterior ${fmtPct.format(p.color_pct)}%`, deltaPill(k.color_pct, p.color_pct, { points: true })),
    tile("Frente e verso", known ? `${fmtPct.format(dupPct)}%` : "—", known ? `${int(d.duplex_pages)} de ${int(known)} pág.` : "driver não informa", h("span", {})),
    tile("Páginas por trabalho", fmtPct.format(perJob), `anterior ${fmtPct.format(prevPerJob)}`, deltaPill(perJob, prevPerJob)));
}

/* ---------- tendência: período atual x anterior (linha com mira) ---------- */
function trendChart(cur, prev) {
  return responsive((W, H) => {
    const P = { l: 52, r: 16, t: 14, b: 28 };
    const n = cur.length;
    const max = niceMax(Math.max(1, ...cur.map((d) => d.pages), ...prev.map((d) => d.pages)));
    const x = (i) => P.l + (n === 1 ? (W - P.l - P.r) / 2 : (i * (W - P.l - P.r)) / (n - 1));
    const y = (v) => H - P.b - (v / max) * (H - P.t - P.b);
    const svg = s("svg", { class: "viz", width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": "Páginas por dia, período atual comparado ao anterior" });
    yGrid(svg, { W, P, y, max });
    const pts = (rows) => rows.map((d, i) => `${x(i)},${y(d.pages)}`).join(" ");
    svg.append(
      s("polygon", { points: `${x(0)},${y(0)} ${pts(cur)} ${x(n - 1)},${y(0)}`, class: "viz-area" }),
      s("polyline", { points: pts(prev.slice(0, n)), class: "viz-line prev" }),
      s("polyline", { points: pts(cur), class: "viz-line cur" }));
    const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((W - P.l) / 64))));
    cur.forEach((d, i) => { if (i % every === 0 || i === n - 1) svg.append(s("text", { x: x(i), y: H - 8, "text-anchor": "middle" }, shortDate(d.day))); });
    const last = cur[n - 1];
    svg.append(s("circle", { cx: x(n - 1), cy: y(last.pages), r: 4.5, class: "viz-dot cur" }));
    // mira: linha vertical que encaixa no dia mais próximo
    const cross = s("line", { y1: P.t, y2: H - P.b, class: "viz-cross", visibility: "hidden" });
    const dotA = s("circle", { r: 4.5, class: "viz-dot cur", visibility: "hidden" });
    const dotB = s("circle", { r: 4.5, class: "viz-dot prev", visibility: "hidden" });
    const hit = s("rect", { x: P.l, y: P.t, width: W - P.l - P.r, height: H - P.t - P.b, fill: "transparent", tabindex: "0",
      "aria-label": "Passe o mouse ou use as setas para ver os valores de cada dia" });
    svg.append(cross, dotB, dotA, hit);
    let idx = n - 1;
    const show = (i, cx, cy) => {
      idx = Math.max(0, Math.min(n - 1, i));
      const c = cur[idx], p = prev[idx];
      cross.setAttribute("x1", x(idx)); cross.setAttribute("x2", x(idx)); cross.setAttribute("visibility", "visible");
      dotA.setAttribute("cx", x(idx)); dotA.setAttribute("cy", y(c.pages)); dotA.setAttribute("visibility", "visible");
      if (p) { dotB.setAttribute("cx", x(idx)); dotB.setAttribute("cy", y(p.pages)); dotB.setAttribute("visibility", "visible"); }
      const r = svg.getBoundingClientRect();
      showTip(cx ?? r.left + x(idx), cy ?? r.top + y(c.pages), `Dia ${idx + 1} do período`, [
        { value: int(c.pages), label: `páginas em ${longDate(c.day)} · ${money(c.cost)}`, color: vizColor("atual") },
        ...(p ? [{ value: int(p.pages), label: `páginas em ${longDate(p.day)} · ${money(p.cost)}`, color: vizColor("anterior") }] : [])]);
    };
    const hide = () => { [cross, dotA, dotB].forEach((e) => e.setAttribute("visibility", "hidden")); hideTip(); };
    hit.addEventListener("pointermove", (e) => {
      const r = svg.getBoundingClientRect();
      show(Math.round(((e.clientX - r.left - P.l) / (W - P.l - P.r)) * (n - 1)), e.clientX, e.clientY);
    });
    hit.addEventListener("pointerleave", hide);
    hit.addEventListener("focus", () => show(idx));
    hit.addEventListener("blur", hide);
    hit.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") { e.preventDefault(); show(idx + (e.key === "ArrowRight" ? 1 : -1)); }
    });
    return svg;
  }, 280);
}

/* ---------- colunas empilhadas (PB + cor) ou simples ---------- */
function columnChart(rows, { label, stack = null, value = (r) => r.pages, height = 260, tipTitle, tipLines, aria }) {
  return responsive((W, H) => {
    const P = { l: 52, r: 8, t: 18, b: 28 };
    const max = niceMax(Math.max(1, ...rows.map(value)));
    const step = (W - P.l - P.r) / rows.length;
    const bw = Math.max(4, Math.min(28, step * 0.62));
    const y = (v) => H - P.b - (v / max) * (H - P.t - P.b);
    const svg = s("svg", { class: "viz", width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": aria });
    yGrid(svg, { W, P, y, max });
    const every = Math.max(1, Math.ceil(rows.length / Math.max(2, Math.floor((W - P.l) / 46))));
    rows.forEach((r, i) => {
      const x = P.l + i * step + (step - bw) / 2;
      const g = s("g", { class: "viz-col" });
      // segmentos de baixo para cima, 2px de respiro entre eles, só o topo arredondado
      let base = 0;
      const parts = stack ? stack.map(([fn, cls]) => [fn(r), cls]) : [[value(r), "atual"]];
      const top = parts.filter(([v]) => v > 0).length - 1;
      parts.filter(([v]) => v > 0).forEach(([v, cls], j) => {
        const y0 = y(base), y1 = y(base + v);
        const hgt = Math.max(1, y0 - y1 - (j > 0 ? 2 : 0));
        g.append(j === top ? s("path", { d: roundTop(x, y1, bw, hgt), class: `viz-fill ${cls}` })
          : s("rect", { x, y: y1, width: bw, height: hgt, class: `viz-fill ${cls}` }));
        base += v;
      });
      g.append(s("rect", { x: P.l + i * step, y: P.t, width: step, height: H - P.t - P.b, fill: "transparent" }));
      tipOn(g, tipTitle(r), () => tipLines(r));
      g.setAttribute("aria-label", `${label(r)}: ${int(value(r))}`);
      svg.append(g);
      if (i % every === 0) svg.append(s("text", { x: x + bw / 2, y: H - 8, "text-anchor": "middle" }, label(r)));
    });
    return svg;
  }, height);
}
function roundTop(x, y, w, hgt) {
  const r = Math.min(4, w / 2, hgt);
  return `M${x},${y + hgt}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + hgt}Z`;
}

/* ---------- mapa de calor: dia da semana x hora ---------- */
function heatmap(cells) {
  const grid = {};
  let max = 0;
  for (const c of cells) { grid[`${c.dow}-${c.hour}`] = c; max = Math.max(max, c.pages); }
  const hours = [...Array(24).keys()];
  const wrap = h("div", { class: "heat", role: "group", "aria-label": "Páginas por dia da semana e hora" },
    h("span", { class: "heat-corner" }),
    hours.map((hr) => h("span", { class: "heat-h" }, hr % 3 === 0 ? `${hr}h` : "")),
    VIZ.order.flatMap((d) => [h("span", { class: "heat-d" }, VIZ.dowShort[d]), ...hours.map((hr) => {
      const c = grid[`${d}-${hr}`] || { pages: 0, jobs: 0 };
      const t = max ? c.pages / max : 0;
      const cell = h("span", { class: "heat-c" + (c.pages ? "" : " zero"),
        "aria-label": `${VIZ.dow[d]}, ${hr}h: ${int(c.pages)} páginas`, style: c.pages ? `--t:${Math.round(8 + t * 92)}%` : "" });
      return tipOn(cell, `${VIZ.dow[d]}, das ${hr}h às ${hr + 1}h`, () => [
        { value: int(c.pages), label: "páginas" }, { value: int(c.jobs), label: "trabalhos" }]);
    })]));
  const scale = h("div", { class: "heat-scale" }, h("span", {}, "Menos"), h("i"), h("span", {}, "Mais"),
    h("span", { class: "muted" }, `máximo ${int(max)} páginas em uma hora`));
  return h("div", {}, wrap, scale);
}
function peakText(cells) {
  if (!cells.length) return "Sem impressões no período.";
  const top = cells.reduce((a, b) => (b.pages > a.pages ? b : a));
  const byHour = Array(24).fill(0), byDow = Array(7).fill(0);
  for (const c of cells) { byHour[c.hour] += c.pages; byDow[c.dow] += c.pages; }
  const hr = byHour.indexOf(Math.max(...byHour)), d = byDow.indexOf(Math.max(...byDow));
  return `Pico: ${VIZ.dow[top.dow].toLowerCase()} às ${top.hour}h. Hora mais movimentada no geral: ${hr}h. Dia mais movimentado: ${VIZ.dow[d].toLowerCase()}.`;
}

/* ---------- barras horizontais: atual x anterior, com variação ---------- */
function compareBars(rows, { name = (r) => r.name, sub = null, onRow = null, empty = "Sem impressões no período." } = {}) {
  if (!rows.length) return h("p", { class: "empty" }, empty);
  const max = Math.max(1, ...rows.flatMap((r) => [r.pages, r.prev_pages]));
  return h("ol", { class: "cmp" }, rows.map((r) => {
    const li = h("li", { class: onRow ? "clickable" : "" },
      h("div", { class: "cmp-name" }, h("strong", { title: name(r) }, name(r)), sub && sub(r) ? h("span", {}, sub(r)) : null),
      h("div", { class: "cmp-bars" },
        h("span", { class: "cmp-bar cur", style: `width:${pctOf(r.pages, max)}%` }),
        h("span", { class: "cmp-bar prev", style: `width:${pctOf(r.prev_pages, max)}%` })),
      h("div", { class: "cmp-val num" }, int(r.pages)),
      h("div", { class: "cmp-delta" }, r.prev_pages ? deltaPill(r.pages, r.prev_pages) : h("span", { class: "delta flat" }, "novo")));
    tipOn(li, name(r), () => [
      { value: int(r.pages), label: `páginas no período · ${money(r.cost)}`, color: vizColor("atual") },
      { value: int(r.prev_pages), label: `páginas no anterior · ${money(r.prev_cost)}`, color: vizColor("anterior") }]);
    if (onRow) { li.addEventListener("click", () => onRow(r)); li.addEventListener("keydown", (e) => { if (e.key === "Enter") onRow(r); }); }
    return li;
  }));
}

/* ---------- barras horizontais simples com participação ---------- */
function shareBars(rows, { value, fmt, name = (r) => r.name }) {
  if (!rows.length) return h("p", { class: "empty" }, "Sem impressões no período.");
  const total = rows.reduce((a, r) => a + value(r), 0) || 1, max = Math.max(...rows.map(value), 1);
  return h("ol", { class: "cmp share" }, rows.map((r) => tipOn(h("li", {},
    h("div", { class: "cmp-name" }, h("strong", { title: name(r) }, name(r))),
    h("div", { class: "cmp-bars" }, h("span", { class: "cmp-bar cur", style: `width:${pctOf(value(r), max)}%` })),
    h("div", { class: "cmp-val num" }, fmt(r)),
    h("div", { class: "cmp-delta muted small num" }, `${fmtPct.format(pctOf(value(r), total))}%`)),
  name(r), () => [{ value: fmt(r), label: `${fmtPct.format(pctOf(value(r), total))}% do total` }])));
}

/* ---------- barra 100% (composição) ---------- */
function hundredBar(title, parts) {
  const total = parts.reduce((a, p) => a + p.value, 0);
  return h("div", { class: "hbar" },
    h("div", { class: "hbar-head" }, h("strong", {}, title), h("span", { class: "muted small" }, `${int(total)} páginas`)),
    h("div", { class: "hbar-track" }, total ? parts.filter((p) => p.value).map((p) => {
      const pc = pctOf(p.value, total);
      return tipOn(h("span", { class: `hbar-seg ${p.cls}`, style: `width:${pc}%` }, pc >= 12 ? `${fmtPct.format(pc)}%` : ""),
        p.label, () => [{ value: int(p.value), label: `páginas · ${fmtPct.format(pc)}%` }]);
    }) : h("span", { class: "hbar-empty" }, "sem dados")),
    h("div", { class: "legend viz-legend" }, parts.map((p) => h("span", {}, h("i", { class: `key-box ${p.cls}` }), `${p.label} ${fmtPct.format(pctOf(p.value, total))}%`))));
}

/* ---------- montagem da aba de gráficos ---------- */
async function analyticsBody(st) {
  const a = await api(`/api/v1/analytics?${qs(jobParams(st))}`);
  const per = `${longDate(a.period.start)} a ${longDate(a.period.end)}`;
  const prevPer = `${longDate(a.previous_period.start)} a ${longDate(a.previous_period.end)}`;
  const byHour = Array.from({ length: 24 }, (_, hr) => ({ hour: hr, pages: 0, jobs: 0 }));
  const byDow = VIZ.order.map((d) => ({ dow: d, pages: 0, jobs: 0 }));
  for (const c of a.heatmap) {
    byHour[c.hour].pages += c.pages; byHour[c.hour].jobs += c.jobs;
    const w = byDow.find((x) => x.dow === c.dow); w.pages += c.pages; w.jobs += c.jobs;
  }
  const k = a.kpis, d = a.duplex;
  const cmpCols = (first) => [
    { t: first, v: (r) => h("strong", {}, r.name) },
    { t: "Páginas", r: true, v: (r) => int(r.pages) },
    { t: "Período anterior", r: true, v: (r) => int(r.prev_pages) },
    { t: "Variação", r: true, v: (r) => (r.prev_pages ? `${fmtPct.format(((r.pages - r.prev_pages) / r.prev_pages) * 100)}%` : "novo") },
    { t: "Custo", r: true, v: (r) => money(r.cost) }];
  const cmpLegend = [["Período atual", "atual"], ["Período anterior", "anterior"]];
  const drill = reportDrill;

  return h("div", { class: "viz-page" },
    compareKpis(a),
    h("p", { class: "viz-note muted small" }, `Comparando ${per} com o período anterior de mesmo tamanho (${prevPer}).`),
    h("div", { class: "viz-grid" },
      vizCard("Tendência diária", "Páginas por dia, período atual sobre o anterior", trendChart(a.daily, a.previous_daily), {
        cls: "span-2", legendItems: [[`Atual (${per})`, "atual", true], [`Anterior (${prevPer})`, "anterior", true]],
        data: { cols: [{ t: "Dia", v: (r) => longDate(r.day) }, { t: "Páginas", r: true, v: (r) => int(r.pages) },
          { t: "Dia anterior equivalente", v: (r) => (r.p ? longDate(r.p.day) : "—") }, { t: "Páginas", r: true, v: (r) => (r.p ? int(r.p.pages) : "—") }],
        rows: a.daily.map((r, i) => ({ ...r, p: a.previous_daily[i] })) } }),
      vizCard("Composição", "Como as páginas foram impressas", h("div", { class: "hbars" },
        hundredBar("Cor", [{ label: "Preto e branco", value: k.mono_pages, cls: "pb" }, { label: "Colorido", value: k.color_pages, cls: "cor" }]),
        hundredBar("Frente e verso", [{ label: "Frente e verso", value: d.duplex_pages, cls: "atual" },
          { label: "Um lado", value: d.simplex_pages, cls: "anterior" }, { label: "Não informado", value: d.unknown_pages, cls: "vazio" }]),
        hundredBar("Servidores", a.servers.map((sv, i) => ({ label: sv.name, value: sv.pages, cls: `s${i % 3}` })))), {}),
      vizCard("Tendência de 12 meses", "Páginas por mês até o fim do período, preto e branco e colorido", columnChart(a.monthly, {
        label: (r) => monthShort(r.month), aria: "Páginas por mês nos últimos 12 meses",
        stack: [[(r) => r.pages - r.color_pages, "pb"], [(r) => r.color_pages, "cor"]],
        tipTitle: (r) => monthLabel(r.month),
        tipLines: (r) => [{ value: int(r.pages - r.color_pages), label: "páginas PB", color: vizColor("pb") },
          { value: int(r.color_pages), label: "páginas coloridas", color: vizColor("cor") }, { value: money(r.cost), label: "custo" }] }), {
        cls: "span-2", legendItems: [["Preto e branco", "pb"], ["Colorido", "cor"]],
        data: { cols: [{ t: "Mês", v: (r) => monthLabel(r.month) }, { t: "Páginas", r: true, v: (r) => int(r.pages) },
          { t: "Coloridas", r: true, v: (r) => int(r.color_pages) }, { t: "Custo", r: true, v: (r) => money(r.cost) }], rows: a.monthly } }),
      vizCard("Tamanho dos trabalhos", "Quantos trabalhos por faixa de páginas", columnChart(a.sizes, {
        label: (r) => r.bucket, value: (r) => r.jobs, aria: "Trabalhos por faixa de páginas",
        tipTitle: (r) => `${r.bucket} página(s)`, tipLines: (r) => [{ value: int(r.jobs), label: "trabalhos" }, { value: int(r.pages), label: "páginas" }] }), {
        data: { cols: [{ t: "Faixa", v: (r) => r.bucket }, { t: "Trabalhos", r: true, v: (r) => int(r.jobs) }, { t: "Páginas", r: true, v: (r) => int(r.pages) }], rows: a.sizes } }),
      vizCard("Mapa de calor de uso", peakText(a.heatmap), heatmap(a.heatmap), { cls: "span-2",
        data: { cols: [{ t: "Dia", v: (r) => VIZ.dow[r.dow] }, { t: "Hora", v: (r) => `${r.hour}h` }, { t: "Páginas", r: true, v: (r) => int(r.pages) },
          { t: "Trabalhos", r: true, v: (r) => int(r.jobs) }], rows: [...a.heatmap].sort((x, y) => y.pages - x.pages) } }),
      h("div", { class: "viz-stack" },
        vizCard("Por hora do dia", null, columnChart(byHour, { label: (r) => `${r.hour}h`, height: 150, aria: "Páginas por hora do dia",
          tipTitle: (r) => `Das ${r.hour}h às ${r.hour + 1}h`, tipLines: (r) => [{ value: int(r.pages), label: "páginas" }, { value: int(r.jobs), label: "trabalhos" }] })),
        vizCard("Por dia da semana", null, columnChart(byDow, { label: (r) => VIZ.dowShort[r.dow], height: 150, aria: "Páginas por dia da semana",
          tipTitle: (r) => VIZ.dow[r.dow], tipLines: (r) => [{ value: int(r.pages), label: "páginas" }, { value: int(r.jobs), label: "trabalhos" }] })))),
    h("div", { class: "viz-grid two" },
      vizCard("Setores: atual x anterior", "Os 10 setores que mais imprimiram. Clique para ver o extrato.",
        compareBars(a.departments, { sub: (r) => r.detail && `CC ${r.detail}`, onRow: drill("department") }),
        { legendItems: cmpLegend, data: { cols: cmpCols("Setor"), rows: a.departments } }),
      vizCard("Impressoras: atual x anterior", "As 10 impressoras mais usadas. Clique para ver o extrato.",
        compareBars(a.printers, { sub: (r) => r.detail, onRow: drill("printer") }),
        { legendItems: cmpLegend, data: { cols: cmpCols("Impressora"), rows: a.printers } }),
      vizCard("Ranking de usuários", "Os 10 que mais imprimiram, com o período anterior. Clique para abrir o usuário.",
        compareBars(a.users, { name: (r) => r.detail || r.name, sub: (r) => r.name, onRow: drill("user") }),
        { legendItems: cmpLegend, data: { cols: cmpCols("Usuário"), rows: a.users } }),
      vizCard("Custo por centro de custo", "Participação no custo do período",
        shareBars(a.cost_centers, { value: (r) => Number(r.cost), fmt: (r) => money(r.cost) }),
        { data: { cols: [{ t: "Centro de custo", v: (r) => r.name }, { t: "Páginas", r: true, v: (r) => int(r.pages) }, { t: "Custo", r: true, v: (r) => money(r.cost) }], rows: a.cost_centers } })));
}
