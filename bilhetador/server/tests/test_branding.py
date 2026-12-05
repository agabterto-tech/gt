"""Identidade institucional nos relatórios."""
import io

from openpyxl import load_workbook
from PIL import Image

from tests.test_api import job, send


def png(w=300, h=100):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (0, 153, 93)).save(buf, format="PNG")
    return buf.getvalue()


def test_defaults_and_update(admin):
    b = admin.get("/api/v1/branding").json()
    assert b["org_name"] == "Unimed São Carlos" and "Infraestrutura, Redes e Operações" in b["unit_name"]
    r = admin.put("/api/v1/branding", json={"org_name": "Unimed São Carlos", "unit_name": "TI - Infraestrutura, Redes e Operações",
                                            "footer_text": "Confidencial"})
    assert r.status_code == 200 and r.json()["footer_text"] == "Confidencial"


def test_logo_upload_validation_and_reports(admin):
    assert admin.post("/api/v1/branding/logo", content=b"<svg>nao</svg>", headers={"Content-Type": "image/png"}).status_code == 422
    assert admin.post("/api/v1/branding/logo", content=b"x" * 1_000_001, headers={"Content-Type": "image/png"}).status_code == 413
    r = admin.post("/api/v1/branding/logo", content=png(1200, 400), headers={"Content-Type": "image/png"})
    assert r.status_code == 200, r.text
    logo = admin.get("/api/v1/branding/logo")
    assert logo.status_code == 200 and Image.open(io.BytesIO(logo.content)).width == 600
    send(admin, [job(1)])
    pdf = admin.get("/api/v1/reports/user?fmt=pdf")
    assert pdf.status_code == 200 and b"Image" in pdf.content
    wb = load_workbook(io.BytesIO(admin.get("/api/v1/reports/user?fmt=xlsx").content))
    assert wb.active["A1"].value == "Unimed São Carlos" and len(wb.active._images) == 1
    assert admin.delete("/api/v1/branding/logo").status_code == 204
    assert admin.get("/api/v1/branding/logo").status_code == 404
