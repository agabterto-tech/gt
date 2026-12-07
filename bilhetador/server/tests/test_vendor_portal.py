"""Integração com o portal da Futura: parsers, login, sincronização e pedido de toner (portal simulado)."""
from urllib.parse import parse_qs

import httpx
import pytest

from app.models import PortalAccount
from app.services import futura, vendor_portal
from tests.test_tickets import _setup

LOGIN_PAGE = """<html><body><form method="post" action="/handlers/login.php">
<input type="hidden" name="csrf" value="tok123"><input type="email" name="email"><input type="password" name="senha">
<button>Entrar</button></form></body></html>"""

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

    def __call__(self, req: httpx.Request) -> httpx.Response:
        logged = "sess=ok" in req.headers.get("cookie", "")
        path = req.url.path
        if path == "/login.php":
            return httpx.Response(200, html=LOGIN_PAGE)
        if path == "/handlers/login.php":
            form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            self.logins += 1
            if form.get("senha") == self.password and form.get("csrf") == "tok123" and form.get("email") == "ti@sede":
                return httpx.Response(302, headers={"location": "/cliente/index.php", "set-cookie": "sess=ok; Path=/"})
            return httpx.Response(302, headers={"location": "/login.php?erro=1"})
        if not logged:
            return httpx.Response(302, headers={"location": "/login.php"})
        if path == "/cliente/index.php":
            return httpx.Response(200, html="<h2>Painel</h2>")
        if path == "/cliente/multifuncionais.php":
            return httpx.Response(200, html=EQUIP_PAGE)
        if path == "/cliente/ordens.php":
            return httpx.Response(200, html=ORDERS_PAGE)
        form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        if path == "/handlers/solicitar_toner.php":
            self.toner.append(form)
            return httpx.Response(200, json={"success": True})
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
    assert futura.login_plan(LOGIN_PAGE) == ("/handlers/login.php", {"csrf": "tok123"}, "email", "senha")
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
    assert linked["printer_id"] == pid and not linked["link_manual"]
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
