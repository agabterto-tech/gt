"""Integração com o portal da Futura: parsers, login, sincronização e pedido de toner (portal simulado)."""
from urllib.parse import parse_qs

import httpx
import pytest

from app.models import PortalAccount
from app.services import futura, vendor_portal
from tests.test_tickets import _setup

# Mesma estrutura da página real (usuario/senha para /handlers/processoLogin.php)
LOGIN_PAGE = """<html><body><form action="/handlers/processoLogin.php" method="POST">
<div class="form-floating"><input type="text" class="form-control" id="usuario" name="usuario" required></div>
<div class="form-floating"><input type="password" class="form-control" id="senha" name="senha" required>
<button type="button" id="togglePassword"></button></div><button type="submit">Entrar</button></form></body></html>"""

NEW_ORDER_PAGE = """<form id="formNovaOS"><select class="form-select" id="mult_id" name="mult_id" required>
<option value="">Selecione uma multifuncional...</option>
<option value="2121"  data-colorida="0">
    Ricoh IM 430  (TI - Sistemas)  (S/N: abc-123 &ndash; Pat: 1711)  </option>
<option value="2571"  data-colorida="1">Ricoh P 311 (Marketing) (S/N: ZZZ999 – Pat: 2141)</option>
</select><textarea name="os_defeito"></textarea></form>"""

NEW_ORDER_JS = """document.getElementById('formNovaOS').addEventListener('submit', function(){
  const fd = new FormData(this);
  fetch('/handlers/salvar_ordem.php', { method: 'POST', body: fd }).then(r => r.json());
});"""

EQUIP_PAGE = """<html><body><table class="table" id="tableEquipamentos"><thead><tr><th>N/S</th><th>Marca</th><th>Modelo</th>
<th>Localização</th><th>Ações</th></tr></thead><tbody>
<tr><td><strong>abc-123</strong></td><td>Ricoh</td><td>IM 430</td><td>TI - Sistemas</td><td class="text-end">
<div class="btn-group"><a href="/cliente/multifuncionais_toners.php?id=2121" title="Solicitar Toners"><i class="fa-solid fa-fill-drip"></i></a>
<a href="/cliente/multifuncionais_leitura.php?id=2121"><i class="fa-solid fa-gauge"></i></a></div></td></tr>
<tr><td><strong>ZZZ999</strong></td><td>Ricoh</td><td>P 311</td><td>Marketing</td><td>
<a href="/cliente/multifuncionais_toners.php?id=2571">t</a></td></tr>
</tbody></table></body></html>"""

ORDERS_PAGE = """<html><body><table id="tableOrdens"><thead><tr><th>Status</th><th>O.S.</th><th>Data</th><th>Mult</th><th></th></tr></thead>
<tbody><tr><td><span class="badge bg-warning"><i class="fa-solid fa-spinner me-1"></i>Em Andamento</span></td>
<td><strong>#18643</strong></td><td>03/12/2026 às 18:10h</td><td>IM 430 <small class="text-muted d-block">(TI - Sistemas)</small></td>
<td><a href="/cliente/ordem.php?id=18643&amp;mult=2121">Visualizar</a></td></tr>
<tr><td><span class="badge bg-success"><i class="fa-solid fa-check"></i>Finalizada</span></td><td><strong>#18557</strong></td>
<td>06/11/2026 às 13:36h</td><td>P 311<small>(Marketing)</small></td><td><a href="/cliente/ordem.php?id=18557&amp;mult=2571">V</a></td></tr>
</tbody></table></body></html>"""


class FakePortal:
    def __init__(self, password="certa"):
        self.password = password
        self.toner: list[dict] = []
        self.readings: list[dict] = []
        self.logins = 0
        self.new_orders: list[dict] = []
        self.orders_html = ORDERS_PAGE

    def __call__(self, req: httpx.Request) -> httpx.Response:
        logged = "sess=ok" in req.headers.get("cookie", "")
        path = req.url.path
        if path == "/login.php":
            return httpx.Response(200, html=LOGIN_PAGE)
        if path == "/handlers/processoLogin.php":
            form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            self.logins += 1
            if path != "/handlers/processoLogin.php":
                return httpx.Response(404)
            if form.get("senha") == self.password and form.get("usuario") == "ti@sede":
                return httpx.Response(302, headers={"location": "/cliente/index.php", "set-cookie": "sess=ok; Path=/"})
            return httpx.Response(302, headers={"location": "/login.php?erro=1"})
        if not logged:
            return httpx.Response(302, headers={"location": "/login.php"})
        if path == "/cliente/index.php":
            return httpx.Response(200, html="<h2>Painel</h2>")
        if path == "/cliente/multifuncionais.php":
            return httpx.Response(200, html=EQUIP_PAGE)
        if path == "/cliente/ordens.php":
            return httpx.Response(200, html=self.orders_html)
        if path == "/cliente/ordem_add.php":
            return httpx.Response(200, html=NEW_ORDER_PAGE)
        if path == "/cliente/js/ordem_add.js":
            return httpx.Response(200, text=NEW_ORDER_JS, headers={"content-type": "application/javascript"})
        form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        if path == "/handlers/solicitar_toner.php":
            self.toner.append(form)
            return httpx.Response(200, json={"success": True})
        if path == "/handlers/salvar_ordem.php":
            self.new_orders.append(form)
            row = ('<tr><td><span class="badge"><i class="fa-solid fa-circle-plus"></i>Aberta</span></td><td><strong>#18700</strong></td>'
                   '<td>07/12/2026 às 09:00h</td><td>IM 430<small>(TI - Sistemas)</small></td>'
                   '<td><a href="/cliente/ordem.php?id=18700&amp;mult=2121">V</a></td></tr>')
            self.orders_html = ORDERS_PAGE.replace("<tbody>", "<tbody>" + row)
            return httpx.Response(200, json={"success": True, "message": "Ordem registrada"})
        if path == "/handlers/adicionar_leitura.php":
            self.readings.append(form)
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404)


@pytest.fixture()
def portal(monkeypatch):
    fake = FakePortal()
    monkeypatch.setattr(vendor_portal, "transport", httpx.MockTransport(fake))
    return fake


def test_parsers_and_login_plan():
    eq = futura.parse_equipments(EQUIP_PAGE)
    assert [(e.remote_id, e.serial, e.location) for e in eq] == [(2121, "abc-123", "TI - Sistemas"), (2571, "ZZZ999", "Marketing")]
    orders = futura.parse_orders(ORDERS_PAGE)
    assert orders[0].number == 18643 and orders[0].status == "andamento" and orders[0].equipment_id == 2121
    assert orders[0].location == "TI - Sistemas" and orders[0].created_at.hour == 18
    assert orders[1].status == "finalizada" and orders[1].location == "Marketing"
    assert futura.login_plan(LOGIN_PAGE) == ("/handlers/processoLogin.php", {}, "usuario", "senha")
    info = futura.parse_order_form(NEW_ORDER_PAGE)
    assert info[2121] == futura.EquipmentInfo(2121, "abc-123", "1711", False) and info[2571].color and info[2571].asset_tag == "2141"
    assert futura.order_handler(NEW_ORDER_JS) == "/handlers/salvar_ordem.php"
    with pytest.raises(futura.PortalError):
        futura.order_handler("console.log('nada')")
    js_login = """<input id="u" type="text"><input id="p" type="password"><script>
    const fd = new FormData(); fd.append('usuario', u.value); fd.append('senha', p.value);
    fetch('/handlers/login.php', {method:'POST', body: fd})</script>"""
    assert futura.login_plan(js_login) == ("/handlers/login.php", {}, "usuario", "senha")
    with pytest.raises(futura.PortalError):
        futura.parse_equipments("<html>login</html>")
    with pytest.raises(futura.PortalError):
        futura.FuturaClient("a", "b", "http://inseguro.example")


def _account(admin, vendor_id, password="certa"):
    r = admin.post("/api/v1/vendor-portal/accounts", json={"label": "Matriz", "vendor_id": vendor_id, "username": "ti@sede",
                                                          "password": password, "base_url": "https://portal.test"})
    assert r.status_code == 201, r.text
    return r.json()


def test_account_password_is_encrypted_and_hidden(admin, db, portal):
    _, vendor = _setup(admin, db)
    acc = _account(admin, vendor["id"])
    assert "password" not in acc and acc["has_password"]
    row = db.get(PortalAccount, acc["id"])
    assert "certa" not in row.password_enc and vendor_portal.decrypt(vendor_portal.get_settings(), row.password_enc) == "certa"
    # edição sem senha mantém a atual
    r = admin.put(f"/api/v1/vendor-portal/accounts/{acc['id']}", json={"label": "Matriz", "username": "ti@sede", "base_url": "https://portal.test"})
    assert r.status_code == 200
    db.expire_all()
    assert vendor_portal.decrypt(vendor_portal.get_settings(), db.get(PortalAccount, acc["id"]).password_enc) == "certa"
    assert admin.post("/api/v1/vendor-portal/accounts", json={"label": "Outra", "username": "x"}).status_code == 422
    assert admin.post("/api/v1/vendor-portal/accounts", json={"label": "Outra", "username": "x", "password": "y",
                                                             "base_url": "http://sem-tls.test"}).status_code == 422


def test_wrong_password_reports_failure(admin, db, portal):
    _, vendor = _setup(admin, db)
    acc = _account(admin, vendor["id"], password="errada")
    r = admin.post(f"/api/v1/vendor-portal/accounts/{acc['id']}/sync").json()
    assert r["last_status"].startswith("Falha") and "recusad" in r["last_status"] and r["last_ok_at"] is None


def test_sync_links_by_serial_and_updates_ticket(admin, db, portal):
    pid, vendor = _setup(admin, db)  # impressora com série "ABC123"
    acc = _account(admin, vendor["id"])
    t = admin.post("/api/v1/tickets", json={"kind": "manutencao", "printer_id": pid, "title": "Mancha na impressão",
                                            "send_email": False}).json()
    admin.patch(f"/api/v1/tickets/{t['id']}", json={"vendor_ref": "18643"})
    r = admin.post(f"/api/v1/vendor-portal/accounts/{acc['id']}/sync").json()
    assert r["last_status"].startswith("OK") and r["equipment"] == 2 and r["linked"] == 1 and r["orders_running"] == 1
    eq = admin.get("/api/v1/vendor-portal/equipment").json()
    linked = next(e for e in eq if e["serial"] == "abc-123")
    assert linked["printer_id"] == pid and not linked["link_manual"] and linked["asset_tag"] == "1711"
    # patrimônio já cadastrado na impressora não é sobrescrito
    assert admin.get("/api/v1/printers").json()[0]["asset_tag"] == "PAT-77"
    t2 = admin.get(f"/api/v1/tickets/{t['id']}").json()
    assert t2["status"] == "em_atendimento" and any("OS 18643" in (e["note"] or "") for e in t2["events"])
    assert t2["portal"]["serial"] == "abc-123"
    orders = admin.get("/api/v1/vendor-portal/orders?days=0").json()
    assert {o["number"] for o in orders} == {18643, 18557}
    assert next(o for o in orders if o["number"] == 18643)["ticket"] == t2["protocol"]
    # vínculo manual: a outra máquina para a mesma impressora, e volta ao automático
    other = next(e for e in eq if e["serial"] == "ZZZ999")
    assert admin.patch(f"/api/v1/vendor-portal/equipment/{other['id']}", json={"printer_id": pid}).json()["link_manual"]
    back = admin.patch(f"/api/v1/vendor-portal/equipment/{other['id']}", json={"automatic": True}).json()
    assert back["printer_id"] is None and not back["link_manual"]


def test_toner_goes_through_portal_instead_of_email(admin, db, portal, monkeypatch):
    pid, vendor = _setup(admin, db)
    acc = _account(admin, vendor["id"])
    admin.post(f"/api/v1/vendor-portal/accounts/{acc['id']}/sync")
    sent = []
    monkeypatch.setattr("app.services.mailer.smtp_configured", lambda s: True)
    monkeypatch.setattr("app.services.mailer.send_mail", lambda *a, **k: sent.append(a))
    # sem contador: não vai ao portal, segue por e-mail
    t = admin.post("/api/v1/tickets", json={"kind": "insumo", "printer_id": pid, "title": "Toner", "supply_name": "Toner Preto"}).json()
    assert "falta o contador" in t["portal_status"] and len(sent) == 1 and not portal.toner
    # com contador: pedido no portal, sem e-mail
    t = admin.post("/api/v1/tickets", json={"kind": "insumo", "printer_id": pid, "title": "Toner ciano",
                                            "supply_name": "Toner Ciano", "meter": 45210}).json()
    assert t["status"] == "enviado" and "registrado no portal" in t["portal_status"] and len(sent) == 1
    assert portal.toner == [{"mult_id": "2121", "contador_pb": "0", "contador_cyan": "45210", "contador_magenta": "0", "contador_yellow": "0"}]
    # reenviar pelo portal o primeiro, agora com contador
    first = admin.get("/api/v1/tickets?state=abertos").json()["tickets"][-1]
    r = admin.post(f"/api/v1/tickets/{first['id']}/portal", json={"meter": 1200})
    assert r.status_code == 200 and portal.toner[-1]["contador_pb"] == "1200"
    # leitura mensal
    eid = next(e["id"] for e in admin.get("/api/v1/vendor-portal/equipment").json() if e["printer_id"] == pid)
    assert admin.post(f"/api/v1/vendor-portal/equipment/{eid}/reading", json={"pb": 50000}).status_code == 200
    assert portal.readings[0]["pb"] == "50000" and "/" in portal.readings[0]["referencia"]


def test_scheduler_sync_due(admin, db, portal):
    _, vendor = _setup(admin, db)
    _account(admin, vendor["id"])
    first = vendor_portal.sync_due(db)
    assert len(first) == 1 and "OK" in first[0]
    assert vendor_portal.sync_due(db) == []  # dentro do intervalo


def test_maintenance_opens_order_in_portal(admin, db, portal, monkeypatch):
    pid, vendor = _setup(admin, db)
    acc = _account(admin, vendor["id"])
    admin.post(f"/api/v1/vendor-portal/accounts/{acc['id']}/sync")
    sent = []
    monkeypatch.setattr("app.services.mailer.smtp_configured", lambda s: True)
    monkeypatch.setattr("app.services.mailer.send_mail", lambda *a, **k: sent.append(a))
    body = {"kind": "manutencao", "printer_id": pid, "title": "Papel atolando", "description": "Bandeja 2",
            "error_code": "J-0711", "meter": 50300, "contact_name": "Maria", "priority": "urgente"}
    # sem e-mail do solicitante no login: segue por e-mail
    t = admin.post("/api/v1/tickets", json=body).json()
    assert "e-mail do solicitante" in t["portal_status"] and len(sent) == 1 and not portal.new_orders
    admin.put(f"/api/v1/vendor-portal/accounts/{acc['id']}", json={"label": "Matriz", "username": "ti@sede", "base_url": "https://portal.test",
                                                                 "requester_email": "Suporte@Unimed.test"})
    t = admin.post("/api/v1/tickets", json=body).json()
    assert len(sent) == 1, "não deve mandar e-mail quando a OS abriu no portal"
    assert t["status"] == "enviado" and t["vendor_ref"] == "18700" and "OS 18700 aberta no portal" in t["portal_status"]
    f = portal.new_orders[0]
    assert f["mult_id"] == "2121" and f["os_solicitante"] == "Maria" and f["os_solicitante_email"] == "suporte@unimed.test"
    assert f["os_codigo"] == "J-0711" and f["os_numeradorPb"] == "50300"
    assert f["os_defeito"].startswith("URGENTE. Papel atolando") and t["protocol"] in f["os_defeito"]
    # repetir não abre outra OS
    assert admin.post(f"/api/v1/tickets/{t['id']}/portal", json={}).status_code == 200 and len(portal.new_orders) == 1


BULK = "Localização\tUsuário\tSenha\n" \
       "Sede Norte\t11.222.333/0001-81\tsegredo1\n" \
       "Sede Sul\t1122233300018\tsegredo2\n" \
       "Matriz\tti@sede\tcerta\n" \
       "\n" \
       "Linha quebrada\tsó dois\n"


def test_bulk_import_validates_and_upserts(admin, db, portal):
    _, vendor = _setup(admin, db)
    first = _account(admin, vendor["id"])  # "Matriz" já existe
    r = admin.post("/api/v1/vendor-portal/accounts/bulk", json={"text": BULK, "vendor_id": vendor["id"], "dry_run": True}).json()
    assert r["saved"] == 0 and r["errors"] == 2
    st = {x["label"]: (x["status"], x["message"]) for x in r["rows"]}
    assert st["Sede Norte"][0] == "novo" and st["Matriz"][0] == "atualizado"
    assert st["Sede Sul"] == ("erro", "CNPJ inválido (13 dígitos)") and st["Linha quebrada"][0] == "erro"
    assert admin.get("/api/v1/vendor-portal/accounts").json().__len__() == 1  # simulação não grava
    r = admin.post("/api/v1/vendor-portal/accounts/bulk", json={"text": BULK, "vendor_id": vendor["id"],
                                                               "requester_email": "suporte@unimed.test"}).json()
    assert r["saved"] == 2 and "segredo1" not in str(r)
    accs = {a["label"]: a for a in admin.get("/api/v1/vendor-portal/accounts").json()}
    assert set(accs) == {"Matriz", "Sede Norte"} and accs["Sede Norte"]["username"] == "11222333000181"
    assert accs["Matriz"]["id"] == first["id"] and accs["Matriz"]["requester_email"] == "suporte@unimed.test"
    row = db.get(PortalAccount, accs["Sede Norte"]["id"])
    assert "segredo1" not in row.password_enc and vendor_portal.decrypt(vendor_portal.get_settings(), row.password_enc) == "segredo1"
    dup = admin.post("/api/v1/vendor-portal/accounts/bulk", json={"text": "Sede A\t11222333000181\tx\nSede B\t11222333000181\ty"}).json()
    assert dup["rows"][1]["message"] == "repetido na lista"
