/* Bilhetador · aplica o tema salvo antes da primeira pintura (evita piscar claro no modo escuro).
   Arquivo próprio porque a CSP não permite script embutido. */
(function () {
  "use strict";
  var CHAVE = "bilhetador.tema";
  var MODOS = ["claro", "escuro", "sistema"];
  var CORES = ["verde", "azul", "roxo", "grafite"];
  var MENUS = ["claro", "verde"];
  var ESTILOS = ["futurista", "classico"];
  var PADRAO = { estilo: "futurista", modo: "escuro", cor: "verde", menu: "claro" };
  var escuroSO = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function ler() {
    try {
      var v = JSON.parse(localStorage.getItem(CHAVE) || "{}");
      return { estilo: ESTILOS.indexOf(v.estilo) >= 0 ? v.estilo : PADRAO.estilo, modo: MODOS.indexOf(v.modo) >= 0 ? v.modo : PADRAO.modo, cor: CORES.indexOf(v.cor) >= 0 ? v.cor : PADRAO.cor,
        menu: MENUS.indexOf(v.menu) >= 0 ? v.menu : PADRAO.menu };
    } catch (e) { return { estilo: PADRAO.estilo, modo: PADRAO.modo, cor: PADRAO.cor, menu: PADRAO.menu }; }
  }
  function aplicar(pref) {
    var escuro = pref.modo === "escuro" || (pref.modo === "sistema" && !!escuroSO && escuroSO.matches);
    var raiz = document.documentElement;
    raiz.setAttribute("data-estilo", pref.estilo);
    raiz.setAttribute("data-tema", escuro ? "escuro" : "claro");
    raiz.setAttribute("data-cor", pref.cor);
    raiz.setAttribute("data-menu", pref.menu);
  }
  window.bilhetadorTema = {
    get: ler,
    set: function (parcial) {
      var pref = ler();
      if (parcial.estilo && ESTILOS.indexOf(parcial.estilo) >= 0) pref.estilo = parcial.estilo;
      if (parcial.modo && MODOS.indexOf(parcial.modo) >= 0) pref.modo = parcial.modo;
      if (parcial.cor && CORES.indexOf(parcial.cor) >= 0) pref.cor = parcial.cor;
      if (parcial.menu && MENUS.indexOf(parcial.menu) >= 0) pref.menu = parcial.menu;
      try { localStorage.setItem(CHAVE, JSON.stringify(pref)); } catch (e) { /* armazenamento indisponível */ }
      aplicar(pref);
      return pref;
    }
  };
  aplicar(ler());
  if (escuroSO && escuroSO.addEventListener) {
    escuroSO.addEventListener("change", function () {
      if (ler().modo !== "sistema") return;
      aplicar(ler());
      window.dispatchEvent(new Event("bilhetador:tema"));
    });
  }
})();
