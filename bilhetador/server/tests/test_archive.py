"""Cópias das impressões: gravação pelo agente, rodízio de 30 dias, espaço usado e download auditado."""
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.config import get_settings
from app.models import ArchivedCopy, AuditLog, PrintJob
from app.services import archive
from tests.conftest import AGENT_KEY
from tests.test_access import PWD, login
from tests.test_api import job, send

PCL = b"\x1b%-12345X@PJL ENTER LANGUAGE=PCL\r\n\x1bE" + b"conteudo da pagina " * 200
AGENT = {"X-Agent-Key": AGENT_KEY}


@pytest.fixture(autouse=True)
def archive_dir(tmp_path):
    settings = get_settings()
    old = settings.archive_dir
    settings.archive_dir = str(tmp_path / "archive")
    yield Path(settings.archive_dir)
    settings.archive_dir = old


def enable(admin, **kw):
    body = {"enabled": True, "retention_days": 30, "max_file_mb": 50, "min_free_gb": 0, "lgpd_ack": True} | kw
    r = admin.put("/api/v1/archive/settings", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def upload(client, record_id, data=PCL, key=AGENT_KEY):
    return client.post(f"/api/v1/agent/archive?record_id={record_id}", content=data,
                       headers={"X-Agent-Key": key, "Content-Type": "application/octet-stream"})


def test_archive_is_off_by_default_and_requires_lgpd_ack(admin):
    s = admin.get("/api/v1/archive/settings").json()
    assert s["enabled"] is False and s["retention_days"] == 30
    assert admin.get("/api/v1/agent/archive", headers=AGENT).json()["enabled"] is False
    send(admin, [job(1)])
    assert upload(admin, 1).status_code == 409  # desligado: o agente não deve guardar nada
    r = admin.put("/api/v1/archive/settings", json={"enabled": True, "retention_days": 30, "max_file_mb": 50, "min_free_gb": 0})
    assert r.status_code == 422 and "LGPD" in r.json()["detail"]
    enable(admin)
    assert admin.get("/api/v1/agent/archive", headers=AGENT).json() == {
        "enabled": True, "accepting": True, "reason": None, "max_file_mb": 50}


def test_upload_is_encrypted_idempotent_and_downloadable(admin, db, archive_dir):
    enable(admin)
    send(admin, [job(1)])
    assert upload(admin, 1, key="errada").status_code == 401
    assert upload(admin, 999).status_code == 404  # trabalho ainda não chegou: o agente tenta de novo depois
    r = upload(admin, 1)
    assert r.status_code == 201, r.text
    assert upload(admin, 1).status_code == 200  # reenvio não duplica

    copy = db.query(ArchivedCopy).one()
    assert copy.file_format == "pcl" and copy.size_bytes == len(PCL)
    on_disk = archive_dir / copy.rel_path
    assert on_disk.is_file() and PCL[:40] not in on_disk.read_bytes()  # criptografado em disco
    assert "joao" not in copy.rel_path and "laudo" not in copy.rel_path  # sem dado pessoal no caminho

    lst = admin.get("/api/v1/archive").json()
    assert lst["total"] == 1 and lst["items"][0]["document"] == "laudo.pdf"
    d = admin.get(f"/api/v1/archive/{copy.id}/download")
    assert d.status_code == 200 and d.content == PCL
    assert d.headers["content-disposition"].endswith('.pcl"')
    assert db.query(AuditLog).filter(AuditLog.action == "copia_baixada").count() == 1

    detail = admin.get(f"/api/v1/jobs/{copy.job_id}").json()
    assert detail["archive"]["id"] == copy.id


def test_size_limit_and_disk_guard(admin):
    enable(admin, max_file_mb=1)
    send(admin, [job(1), job(2)])
    assert upload(admin, 1, data=b"x" * (1024 * 1024 + 1)).status_code == 413
    enable(admin, min_free_gb=10**5)  # exige mais espaço livre do que o disco tem
    assert upload(admin, 2).status_code == 507
    assert admin.get("/api/v1/agent/archive", headers=AGENT).json()["accepting"] is False


def test_rotation_deletes_only_copies_older_than_retention(admin, db, archive_dir):
    enable(admin)
    send(admin, [job(1), job(2), job(3)])
    for rid in (1, 2, 3):
        assert upload(admin, rid).status_code == 201
    now = datetime.now(UTC)
    copies = db.query(ArchivedCopy).order_by(ArchivedCopy.id).all()
    copies[0].stored_at = now - timedelta(days=31)   # vence
    copies[1].stored_at = now - timedelta(days=29)   # ainda dentro dos 30 dias
    db.commit()
    old_path = archive_dir / copies[0].rel_path
    # arquivo órfão numa pasta antiga (ex.: queda no meio da gravação) também é limpo
    orphan = archive_dir / "2020" / "01" / "01" / "abc.tmp"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"lixo")
    outside = archive_dir.parent / "nao-apagar.bin"
    outside.write_bytes(b"fora da pasta")

    result = archive.purge(db, get_settings(), now)
    assert result["deleted"] == 1 and result["orphans"] == 1
    assert not old_path.exists() and not orphan.exists() and outside.exists()
    assert db.query(ArchivedCopy).count() == 2
    assert db.query(PrintJob).count() == 3  # o extrato e os relatórios continuam intactos

    db.expire_all()
    enable(admin, retention_days=7)  # prazo menor: o rodízio acompanha
    assert archive.purge(db, get_settings(), now)["deleted"] == 1
    assert db.query(ArchivedCopy).count() == 1


def test_purge_runs_once_a_day_after_2am(db):
    s = get_settings()
    cfg = archive.get_config(db)
    assert archive.purge_due(db, s)  # nunca rodou
    cfg.last_purge_at = datetime(2026, 12, 10, 5, 0, tzinfo=UTC)   # 02:00 em Brasília
    assert not archive.purge_due(db, s, datetime(2026, 12, 10, 20, 0, tzinfo=UTC))
    assert not archive.purge_due(db, s, datetime(2026, 12, 11, 4, 0, tzinfo=UTC))  # 01:00 local
    assert archive.purge_due(db, s, datetime(2026, 12, 11, 5, 30, tzinfo=UTC))


def test_usage_indicator(admin):
    enable(admin)
    send(admin, [job(1), job(2, document="foto.ps")])
    upload(admin, 1)
    upload(admin, 2, data=b"%!PS-Adobe-3.0\n" + b"showpage\n" * 100)
    u = admin.get("/api/v1/archive/settings").json()["usage"]
    assert u["count"] == 2 and u["stored_bytes"] > 0 and u["per_day_bytes"] > 0
    assert u["projected_bytes"] == u["per_day_bytes"] * 30
    assert {f["format"] for f in u["formats"]} == {"pcl", "postscript"}
    assert u["disk_total_bytes"] and u["disk_free_bytes"] is not None


def test_access_is_restricted(admin):
    enable(admin)
    send(admin, [job(1)])
    upload(admin, 1)
    r = admin.post("/api/v1/access/accounts", json={"username": "gestor", "auth": "local", "password": PWD, "role": "gestor"})
    assert r.status_code == 201
    g, _ = login("gestor")
    assert g.get("/api/v1/archive").status_code == 403
    assert g.get("/api/v1/archive/1/download").status_code == 403
    assert g.put("/api/v1/archive/settings", json={"enabled": False, "retention_days": 30, "max_file_mb": 50,
                                                   "min_free_gb": 5}).status_code == 403
    assert "archive" in g.get(f"/api/v1/jobs/{admin.get('/api/v1/archive').json()['items'][0]['job_id']}").json()
    assert g.get(f"/api/v1/jobs/{admin.get('/api/v1/archive').json()['items'][0]['job_id']}").json()["archive"] is None


def test_detect_format():
    assert archive.detect_format(b"%PDF-1.7") == "pdf"
    assert archive.detect_format(b"\x1b%-12345X@PJL ENTER LANGUAGE=POSTSCRIPT\r\n%!PS") == "postscript"
    assert archive.detect_format(b"PK\x03\x04") == "xps"
    assert archive.detect_format(b"\x00\x00\x01\x00" + b"\x00" * 8) == "emf"
    assert archive.detect_format(b"qualquer") == "outro"
