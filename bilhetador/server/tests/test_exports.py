import io

import pytest
from openpyxl import load_workbook

from tests.test_api import job, send

PDF, XLSX = "application/pdf", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.mark.parametrize("by", ["user", "department", "printer", "server", "client", "day", "month"])
def test_reports_export_all_formats(admin, by):
    send(admin, [job(1), job(2, user="maria", color=True, client="WS0002")])
    assert admin.get(f"/api/v1/reports/{by}").json()["rows"]
    pdf = admin.get(f"/api/v1/reports/{by}", params={"fmt": "pdf"})
    assert pdf.headers["content-type"] == PDF and pdf.content.startswith(b"%PDF")
    xlsx = admin.get(f"/api/v1/reports/{by}", params={"fmt": "xlsx"})
    assert xlsx.headers["content-type"] == XLSX
    ws = load_workbook(io.BytesIO(xlsx.content)).active
    assert ws["A1"].value == "Unimed São Carlos" and "Consumo por" in ws["A3"].value


def test_audit_report_pdf_and_excel_with_filters(admin):
    admin.post("/api/v1/departments", json={"name": "Financeiro"})
    r = admin.get("/api/v1/audit/export", params={"fmt": "pdf", "action": "setor_criado"})
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    x = admin.get("/api/v1/audit/export", params={"fmt": "xlsx", "q": "financeiro"})
    ws = load_workbook(io.BytesIO(x.content)).active
    values = [c for row in ws.iter_rows(values_only=True) for c in row if c]
    assert "Relatório de auditoria" in values and "Setor criado" in values and "Financeiro" in values
    # a própria exportação fica registrada
    acts = [e["action"] for e in admin.get("/api/v1/audit").json()]
    assert "relatorio_exportado" in acts
    labels = {a["key"]: a["label"] for a in admin.get("/api/v1/audit/actions").json()}
    assert labels["login_falhou"] == "Login recusado"


def test_other_exports(admin):
    send(admin, [job(1, document="=HYPERLINK(1)")])
    for url in ["/api/v1/jobs/export", "/api/v1/users/export", "/api/v1/quotas/export", "/api/v1/printers/export",
                "/api/v1/departments/export", "/api/v1/servers/export", "/api/v1/supplies/export",
                "/api/v1/access/accounts/export"]:
        for fmt in ("csv", "xlsx", "pdf"):
            r = admin.get(url, params={"fmt": fmt})
            assert r.status_code == 200, (url, fmt, r.text[:200])
    xlsx = admin.get("/api/v1/jobs/export", params={"fmt": "xlsx"})
    cells = [c for row in load_workbook(io.BytesIO(xlsx.content)).active.iter_rows(values_only=True) for c in row]
    assert "'=HYPERLINK(1)" in cells  # neutraliza fórmula no Excel
    assert admin.get("/api/v1/jobs/export", params={"fmt": "doc"}).status_code == 422
