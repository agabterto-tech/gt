"""Cliente do portal do cliente da Futura Digital (futuradigitalsc.com.br).

Faz no servidor o mesmo que o usuário faz no navegador, com o login de cada sede:
lista os equipamentos, pede toner, envia leitura e lê as ordens de serviço.
Só usa as páginas e os handlers que o próprio portal chama; nada além disso.

Se o portal mudar o HTML, os parsers abaixo param de encontrar as linhas e a
sincronização reporta o erro no painel (nada é apagado do lado do Bilhetador).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

DEFAULT_BASE = "https://www.futuradigitalsc.com.br"
USER_AGENT = "Bilhetador/1.0 (integracao do cliente)"
TIMEOUT = 25.0

EQUIPMENTS = "/cliente/multifuncionais.php"
ORDERS = "/cliente/ordens.php"
LOGIN = "/login.php"
TONER_HANDLER = "/handlers/solicitar_toner.php"
READING_HANDLER = "/handlers/adicionar_leitura.php"
NEW_ORDER = "/cliente/ordem_add.php"
NEW_ORDER_JS = "/cliente/js/ordem_add.js"

MONTHS = ("Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto",
          "Setembro", "Outubro", "Novembro", "Dezembro")


class PortalError(Exception):
    """Falha ao falar com o portal (rede, HTML inesperado ou recusa)."""


class PortalAuthError(PortalError):
    """Usuário ou senha recusados, ou sessão que não abriu."""


# ---------------------------------------------------------------- HTML
@dataclass
class Cell:
    text: str = ""
    links: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)


class _TableParser(HTMLParser):
    """Extrai as linhas do <tbody> da tabela com o id pedido (texto e links de cada célula)."""

    def __init__(self, table_id: str):
        super().__init__(convert_charrefs=True)
        self.table_id = table_id
        self.depth = 0          # profundidade de <table> dentro da tabela alvo (0 = fora)
        self.in_body = False
        self.rows: list[list[Cell]] = []
        self.row: list[Cell] | None = None
        self.cell: Cell | None = None
        self.found = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            if self.depth:
                self.depth += 1
            elif a.get("id") == self.table_id:
                self.depth, self.found = 1, True
            return
        if self.depth != 1:
            return
        if tag == "tbody":
            self.in_body = True
        elif tag == "tr" and self.in_body:
            self.row = []
        elif tag == "td" and self.row is not None:
            self.cell = Cell()
        elif self.cell is not None:
            if tag == "a" and a.get("href"):
                self.cell.links.append(a["href"])
            if a.get("class"):
                self.cell.classes += a["class"].split()
            if tag in ("small", "br", "div"):
                self.cell.text += "\n"

    def handle_endtag(self, tag):
        if tag == "table" and self.depth:
            self.depth -= 1
            return
        if self.depth != 1:
            return
        if tag == "tbody":
            self.in_body = False
        elif tag == "td" and self.cell is not None and self.row is not None:
            self.cell.text = "\n".join(" ".join(p.split()) for p in self.cell.text.split("\n") if p.strip())
            self.row.append(self.cell)
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.rows.append(self.row)
            self.row = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.text += data


def table_rows(html: str, table_id: str) -> list[list[Cell]]:
    p = _TableParser(table_id)
    p.feed(html)
    if not p.found:
        raise PortalError(f"Tabela '{table_id}' não encontrada: o portal pode ter mudado ou a sessão caiu")
    return p.rows


def _query_int(href: str, key: str) -> int | None:
    vals = parse_qs(urlparse(href).query).get(key)
    try:
        return int(vals[0]) if vals else None
    except ValueError:
        return None


@dataclass(frozen=True)
class Equipment:
    remote_id: int
    serial: str
    brand: str
    model: str
    location: str


@dataclass(frozen=True)
class Order:
    number: int
    status: str          # andamento | finalizada | aberta | outro
    status_text: str
    created_at: datetime | None
    model: str
    location: str
    equipment_id: int | None


def parse_equipments(html: str) -> list[Equipment]:
    out = []
    for row in table_rows(html, "tableEquipamentos"):
        if len(row) < 5:
            continue  # linha "Nenhum registro"
        rid = next((i for i in (_query_int(h, "id") for h in row[4].links) if i), None)
        if rid is None:
            continue
        out.append(Equipment(rid, row[0].text.strip(), row[1].text.strip(), row[2].text.strip(), row[3].text.strip()))
    return out


_DATE = re.compile(r"(\d{2})/(\d{2})/(\d{4})(?:\D+(\d{1,2}):(\d{2}))?")


def _status(text: str, classes: list[str]) -> str:
    t = text.lower()
    if "finaliz" in t or "conclu" in t:
        return "finalizada"
    if "andamento" in t or "fa-spinner" in classes:
        return "andamento"
    if "abert" in t or "nova" in t or "aguard" in t:
        return "aberta"
    return "outro"


@dataclass(frozen=True)
class EquipmentInfo:
    remote_id: int
    serial: str | None
    asset_tag: str | None
    color: bool


_OPTION = re.compile(r"<option\s+value=\"(\d+)\"([^>]*)>(.*?)</option>", re.S | re.I)


def parse_order_form(html: str) -> dict[int, EquipmentInfo]:
    """Do <select id="mult_id"> da Nova OS: nº de série, patrimônio e se é colorida, por equipamento."""
    out = {}
    for rid, attrs, text in _OPTION.findall(html):
        text = " ".join(unescape(re.sub(r"<[^>]+>", " ", text)).split())
        sn = re.search(r"S/N:\s*([^\s–—]+)", text)
        pat = re.search(r"Pat:\s*([^\s)]+)", text)
        color = re.search(r'data-colorida="(\d)"', attrs)
        out[int(rid)] = EquipmentInfo(int(rid), sn.group(1) if sn else None, pat.group(1) if pat else None,
                                      bool(color and color.group(1) == "1"))
    return out


def order_handler(js: str) -> str:
    """URL para onde o script da Nova OS envia o formulário (fetch ou $.ajax)."""
    urls = re.findall(r"fetch\(\s*['\"`]([^'\"`]+)['\"`]", js) + re.findall(r"url\s*:\s*['\"`]([^'\"`]+)['\"`]", js)
    urls = [u for u in urls if u.endswith(".php") or ".php?" in u]
    best = next((u for u in urls if re.search(r"ordem|os_|_os|servico", u, re.I)), urls[0] if urls else None)
    if not best:
        raise PortalError("Não encontrei para onde o portal envia a Nova OS")
    return best


def parse_orders(html: str) -> list[Order]:
    out = []
    for row in table_rows(html, "tableOrdens"):
        if len(row) < 5:
            continue
        m = re.search(r"\d+", row[1].text)
        if not m:
            continue
        d = _DATE.search(row[2].text)
        created = None
        if d:
            day, mon, yr, hh, mm = d.groups()
            created = datetime(int(yr), int(mon), int(day), int(hh or 0), int(mm or 0))
        lines = row[3].text.split("\n")
        loc = lines[1].strip("() ") if len(lines) > 1 else ""
        mult = next((i for i in (_query_int(h, "mult") for h in row[4].links) if i), None)
        out.append(Order(int(m.group()), _status(row[0].text, row[0].classes), row[0].text.strip(), created,
                         lines[0].strip(), loc, mult))
    return out


class _FormParser(HTMLParser):
    """Formulários da página: ação, método e campos (para o login)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms: list[dict] = []
        self.cur: dict | None = None

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "form":
            self.cur = {"action": a.get("action", ""), "method": (a.get("method") or "get").lower(), "fields": []}
            self.forms.append(self.cur)
        elif tag in ("input", "select", "textarea") and self.cur is not None and a.get("name"):
            self.cur["fields"].append({"name": a["name"], "type": (a.get("type") or "text").lower(), "value": a.get("value", ""),
                                       "id": a.get("id", "")})

    def handle_endtag(self, tag):
        if tag == "form":
            self.cur = None


def login_plan(html: str) -> tuple[str, dict[str, str], str, str]:
    """Descobre como o portal faz login: (url relativa, campos fixos, campo do usuário, campo da senha).

    Aceita formulário HTML clássico ou o padrão do portal de postar via fetch() num /handlers/*.php.
    """
    p = _FormParser()
    p.feed(html)
    for f in p.forms:
        pw = next((x for x in f["fields"] if x["type"] == "password"), None)
        if not pw:
            continue
        user = next((x for x in f["fields"] if x["type"] in ("text", "email") and x is not pw), None)
        if not user:
            continue
        fixed = {x["name"]: x["value"] for x in f["fields"] if x["type"] == "hidden"}
        action = f["action"] or LOGIN
        if not f["action"]:
            m = re.search(r"fetch\(\s*['\"]([^'\"]*login[^'\"]*)['\"]", html, re.I)
            if m:
                action = m.group(1)
        return action, fixed, user["name"], pw["name"]
    # Sem <form>: inputs soltos + fetch para um handler de login
    m = re.search(r"fetch\(\s*['\"]([^'\"]*login[^'\"]*)['\"]", html, re.I)
    names = re.findall(r"\.append\(\s*['\"]([\w-]+)['\"]", html)
    if m and len(names) >= 2:
        pw = next((n for n in names if re.search(r"senha|pass|pwd", n, re.I)), names[-1])
        user = next((n for n in names if n != pw), names[0])
        return m.group(1), {}, user, pw
    raise PortalError("Não encontrei o formulário de login do portal")


def _looks_logged_out(resp: httpx.Response) -> bool:
    path = resp.url.path.lower()
    return "login" in path or 'type="password"' in resp.text.lower()


# ---------------------------------------------------------------- cliente
class FuturaClient:
    """Sessão no portal com o login de uma sede. Use como context manager."""

    def __init__(self, username: str, password: str, base_url: str = DEFAULT_BASE,
                 transport: httpx.BaseTransport | None = None):
        if not base_url.startswith("https://") and transport is None:
            raise PortalError("O endereço do portal precisa ser https://")
        self.base = base_url.rstrip("/")
        self.username, self._password = username, password
        self.http = httpx.Client(base_url=self.base, timeout=TIMEOUT, follow_redirects=True, transport=transport,
                                 headers={"User-Agent": USER_AGENT, "Accept-Language": "pt-BR,pt;q=0.9"})
        self.logged = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        self.http.close()

    def _get(self, path: str) -> httpx.Response:
        try:
            r = self.http.get(path)
        except httpx.HTTPError as exc:
            raise PortalError(f"Portal inacessível: {exc.__class__.__name__}") from exc
        if r.status_code >= 400:
            raise PortalError(f"Portal respondeu HTTP {r.status_code} em {path}")
        return r

    def login(self) -> None:
        page = self._get(LOGIN)
        action, fields, user_field, pw_field = login_plan(page.text)
        data = {**fields, user_field: self.username, pw_field: self._password}
        url = urljoin(str(page.url), action)
        if urlparse(url).netloc != urlparse(self.base).netloc:
            raise PortalError("Formulário de login aponta para outro site; abortado")
        try:
            r = self.http.post(url, data=data, headers={"Referer": str(page.url)})
        except httpx.HTTPError as exc:
            raise PortalError(f"Portal inacessível: {exc.__class__.__name__}") from exc
        if r.headers.get("content-type", "").startswith("application/json"):
            j = r.json()
            if not j.get("success", j.get("ok", False)):
                raise PortalAuthError(unescape(str(j.get("message") or "Usuário ou senha recusados pelo portal")))
        check = self._get(EQUIPMENTS)
        if _looks_logged_out(check) or "tableEquipamentos" not in check.text:
            raise PortalAuthError("Usuário ou senha recusados pelo portal")
        self.logged = True

    def _page(self, path: str) -> str:
        if not self.logged:
            self.login()
        r = self._get(path)
        if _looks_logged_out(r):  # sessão expirou: entra de novo uma vez
            self.login()
            r = self._get(path)
        return r.text

    def equipments(self) -> list[Equipment]:
        return parse_equipments(self._page(EQUIPMENTS))

    def orders(self) -> list[Order]:
        return parse_orders(self._page(ORDERS))

    def _post_handler(self, path: str, data: dict, referer: str) -> dict:
        if not self.logged:
            self.login()
        for attempt in (1, 2):
            try:
                r = self.http.post(path, data={k: str(v) for k, v in data.items()}, headers={"Referer": self.base + referer})
            except httpx.HTTPError as exc:
                raise PortalError(f"Portal inacessível: {exc.__class__.__name__}") from exc
            if r.status_code >= 400:
                raise PortalError(f"Portal respondeu HTTP {r.status_code}")
            try:
                return r.json()
            except ValueError:
                if attempt == 1 and _looks_logged_out(r):
                    self.login()
                    continue
                raise PortalError("Resposta inesperada do portal (não é JSON)") from None
        raise PortalError("Sessão no portal não abriu")

    def request_toner(self, remote_id: int, *, pb: int = 0, cyan: int = 0, magenta: int = 0, yellow: int = 0) -> str:
        """Pede toner. O portal exige o contador atual da cor pedida (1 a 999999)."""
        counters = {"contador_pb": pb, "contador_cyan": cyan, "contador_magenta": magenta, "contador_yellow": yellow}
        if not any(0 < v <= 999_999 for v in counters.values()):
            raise PortalError("Informe o contador atual do equipamento (1 a 999999)")
        j = self._post_handler(TONER_HANDLER, {"mult_id": remote_id, **counters},
                               f"/cliente/multifuncionais_toners.php?id={remote_id}")
        if not j.get("success"):
            raise PortalError(unescape(str(j.get("message") or "O portal não registrou a solicitação")))
        return unescape(str(j.get("message") or "Solicitação de toner registrada no portal"))

    def equipment_info(self) -> dict[int, EquipmentInfo]:
        return parse_order_form(self._page(NEW_ORDER))

    def open_order(self, remote_id: int, *, requester: str, email: str, defect: str, code: str = "",
                   pb: int = 0, mono: int = 0, cor: int = 0) -> dict:
        """Abre uma OS como o formulário "Nova Ordem de Serviço" do portal. Retorna a resposta JSON."""
        if not defect.strip() or not requester.strip() or not email.strip():
            raise PortalError("Solicitante, e-mail e defeito são obrigatórios no portal")
        form = self._page(f"{NEW_ORDER}?mult={remote_id}")
        if remote_id not in parse_order_form(form):
            raise PortalError(f"Equipamento {remote_id} não aparece no formulário de OS desta sede")
        handler = order_handler(self._get(NEW_ORDER_JS).text)
        url = urljoin(self.base + NEW_ORDER, handler)
        if urlparse(url).netloc != urlparse(self.base).netloc:
            raise PortalError("Envio da OS aponta para outro site; abortado")
        data = {"mult_id": remote_id, "os_solicitante": requester.strip()[:120], "os_solicitante_email": email.strip(),
                "os_codigo": code.strip()[:40], "os_numeradorPb": max(pb, 0), "os_numeradorMono": max(mono, 0),
                "os_numeradorCor": max(cor, 0), "os_defeito": defect.strip()}
        j = self._post_handler(urlparse(url).path, data, f"{NEW_ORDER}?mult={remote_id}")
        if not j.get("success", j.get("ok")):
            raise PortalError(unescape(str(j.get("message") or j.get("erro") or "O portal não registrou a OS")))
        return j

    def add_reading(self, remote_id: int, *, pb: int = 0, mono: int = 0, cor: int = 0, scanpb: int = 0, scancor: int = 0,
                    when: datetime | None = None) -> str:
        """Envia a leitura mensal dos contadores (referência = mês corrente, como o portal faz)."""
        when = when or datetime.now()
        vals = {"pb": pb, "mono": mono, "cor": cor, "scanpb": scanpb, "scancor": scancor}
        if any(v < 0 for v in vals.values()) or not any(vals.values()):
            raise PortalError("Informe ao menos um contador válido")
        j = self._post_handler(READING_HANDLER, {"mult_id": remote_id, "referencia": f"{MONTHS[when.month - 1]}/{when.year}", **vals},
                               f"/cliente/multifuncionais_leitura.php?id={remote_id}")
        if not j.get("success"):
            raise PortalError(unescape(str(j.get("message") or "O portal não registrou a leitura")))
        return unescape(str(j.get("message") or "Leitura registrada no portal"))
