"""Cópias das impressões: gravação pelo agente, rodízio de 30 dias, espaço usado e download auditado."""
import shutil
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
    assert archive.detect_format(b"\r\n^XA^FO10,10^A0N,30,30^FDteste^FS^XZ") == "zpl"
    assert archive.detect_format(b"~SD15^XA^PW400^XZ") == "zpl"
    assert archive.detect_format(EPL) == "epl"
    assert archive.detect_format(b"N\nnada de etiqueta aqui\n") == "outro"


# ---------- PDF para visualizar no navegador ----------
PS = b"%!PS\n/Helvetica findfont 24 scalefont setfont 72 700 moveto (Teste Bilhetador) show showpage\n"


@pytest.fixture()
def fake_gs(tmp_path):
    """Conversor de mentira (o real, Ghostscript, vem na imagem Docker): grava um PDF mínimo."""
    tool = tmp_path / "fake-gs"
    tool.write_text("#!/bin/sh\nfor a in \"$@\"; do case \"$a\" in -sOutputFile=*) out=\"${a#-sOutputFile=}\";; esac; done\n"
                    "printf '%%PDF-1.7\\n%%fake\\n' > \"$out\"\n")
    tool.chmod(0o755)
    s = get_settings()
    old = s.pdf_gs_bin, s.pdf_gpcl6_bin
    s.pdf_gs_bin = s.pdf_gpcl6_bin = str(tool)
    yield tool
    s.pdf_gs_bin, s.pdf_gpcl6_bin = old


def test_copies_are_converted_to_pdf_and_viewable_with_audit(admin, db, archive_dir, fake_gs):
    enable(admin)
    send(admin, [job(1), job(2), job(3)])
    upload(admin, 1, data=PS)
    upload(admin, 2, data=b"\x00\x00\x01\x00" + b"\x00" * 64)  # EMF: sem conversor
    upload(admin, 3, data=b"%PDF-1.4\n%original\n")
    assert admin.get("/api/v1/archive").json()["items"][0]["pdf_status"] == "fila"

    result = archive.convert_pending(db, get_settings())
    assert result == {"ok": 2, "indisponivel": 1}
    assert archive.convert_pending(db, get_settings()) == {}  # nada convertido duas vezes

    copies = {c.file_format: c for c in db.query(ArchivedCopy).all()}
    ps = copies["postscript"]
    assert ps.pdf_status == "ok" and b"%PDF" not in (archive_dir / ps.pdf_rel_path).read_bytes()  # criptografado
    v = admin.get(f"/api/v1/archive/{ps.id}/view")
    assert v.status_code == 200 and v.content.startswith(b"%PDF")
    assert v.headers["content-type"] == "application/pdf" and v.headers["content-disposition"].startswith("inline")
    assert v.headers["x-frame-options"] == "SAMEORIGIN" and v.headers["content-security-policy"] == "frame-ancestors 'self'"
    assert db.query(AuditLog).filter(AuditLog.action == "copia_visualizada").count() == 1
    d = admin.get(f"/api/v1/archive/{ps.id}/download?formato=pdf")
    assert d.status_code == 200 and d.headers["content-disposition"].endswith('.pdf"')
    assert admin.get(f"/api/v1/archive/{ps.id}/download").content == PS  # o original continua disponível

    emf = copies["emf"]
    assert emf.pdf_status == "indisponivel" and admin.get(f"/api/v1/archive/{emf.id}/view").status_code == 404
    assert copies["pdf"].pdf_status == "ok"
    u = admin.get("/api/v1/archive/settings").json()["usage"]["pdf"]
    assert u["ok"] == 2 and u["unavailable"] == 1 and u["tools"]["postscript"] is True

    # o rodízio apaga também o PDF
    pdf_path = archive_dir / ps.pdf_rel_path
    for c in db.query(ArchivedCopy).all():
        c.stored_at = datetime.now(UTC) - timedelta(days=31)
    db.commit()
    archive.purge(db, get_settings())
    assert not pdf_path.exists() and db.query(ArchivedCopy).count() == 0


def test_conversion_failure_keeps_original(admin, db, tmp_path):
    bad = tmp_path / "bad-gs"
    bad.write_text("#!/bin/sh\necho 'Error: /syntaxerror' >&2\nexit 1\n")
    bad.chmod(0o755)
    s = get_settings()
    old = s.pdf_gs_bin
    s.pdf_gs_bin = str(bad)
    try:
        enable(admin)
        send(admin, [job(1)])
        upload(admin, 1, data=PS)
        assert archive.convert_pending(db, s) == {"falhou": 1}
        c = db.query(ArchivedCopy).one()
        assert "syntaxerror" in c.pdf_error
        assert admin.get(f"/api/v1/archive/{c.id}/download").content == PS
    finally:
        s.pdf_gs_bin = old


def test_viewer_needs_permission(admin, db, fake_gs):
    enable(admin)
    send(admin, [job(1)])
    upload(admin, 1, data=PS)
    archive.convert_pending(db, get_settings())
    admin.post("/api/v1/access/accounts", json={"username": "gestor", "auth": "local", "password": PWD, "role": "gestor"})
    g, _ = login("gestor")
    assert g.get("/api/v1/archive/1/view").status_code == 403


@pytest.mark.skipif(shutil.which("gs") is None, reason="Ghostscript não instalado (vem na imagem Docker)")
def test_real_ghostscript_converts_postscript():
    pdf = archive.to_pdf(get_settings(), "postscript", PS)
    assert pdf.startswith(b"%PDF") and len(pdf) > 500


# ---------- etiquetas (ZPL / EPL) desenhadas no próprio servidor ----------
ZPL = ("^XA^CI28^PW400^LL240^FO10,10^GB380,220,3^FS^FO20,20^A0N,30,30^FDFARMÁCIA CENTRAL^FS"
       "^FO20,60^BY2^BCN,60,Y,N,N^FD>:123456^FS^FO300,60^BQN,2,3^FDMA,teste^FS"
       "^FO20,170^GFA,16,16,2,FF00FF00FF00FF00FF00FF00FF00FF00^FS^XZ"
       "^XA^FO20,20^A0N,40,40^FDSEGUNDA^FS^XZ").encode()
EPL = (b'\r\nN\r\nq400\r\nQ200,24\r\nA10,10,0,4,1,1,N,"ETIQUETA \\"EPL\\""\r\n'
       b'B10,50,0,1,2,6,60,B,"ABC-123"\r\nLO5,5,390,2\r\nX2,2,2,398,198\r\nGW300,10,2,2,\x00\xff\x0f\xf0\r\nP1\r\n')


def test_label_renders_text_graphics_and_codes():
    from app.services import labels

    pages = labels.render_zpl(ZPL)
    assert len(pages) == 2 and pages[0].size == (400, 240)
    first = pages[0]
    assert first.getpixel((10, 100)) == 0 and first.getpixel((200, 235)) == 255  # borda do ^GB e área vazia
    assert first.crop((20, 20, 380, 55)).getextrema()[0] == 0  # o texto foi desenhado
    assert first.crop((20, 170, 36, 178)).getextrema() == (0, 255)  # gráfico ^GF decodificado
    assert first.crop((300, 60, 380, 140)).getextrema()[0] == 0  # QR Code
    epl = labels.render_epl(EPL)
    assert len(epl) == 1 and epl[0].size == (400, 200)
    assert epl[0].crop((10, 50, 200, 110)).getextrema()[0] == 0  # código de barras

    pdf = labels.to_pdf("zpl", ZPL)
    assert pdf.startswith(b"%PDF") and pdf.count(b"/Type /Page\n") + pdf.count(b"/Type /Page ") >= 1


def test_label_decoders_handle_zebra_compression():
    import base64
    import zlib

    from app.services import labels

    # compressão da Zebra: G = repete 1x, "," completa a linha com 0, ":" repete a linha anterior
    assert labels.decode_zpl_graphic("JFF0,:", 6, 2) == bytes.fromhex("FFFF F000 F000")
    assert labels.decode_zpl_graphic("!,", 4, 2) == bytes.fromhex("FFFF 0000")
    raw = bytes(range(16))
    z64 = ":Z64:" + base64.b64encode(zlib.compress(raw)).decode() + ":1A2B"
    assert labels.decode_zpl_graphic(z64, 16, 2) == raw
    assert labels.decode_zpl_graphic("FF00,", 4, 2) == bytes.fromhex("FF000000")


def test_broken_label_fails_cleanly():
    from app.services import labels

    with pytest.raises(ValueError):
        labels.to_pdf("zpl", b"^XA^XZ")  # nenhuma etiqueta com conteúdo
    # lixo no meio não derruba: desenha o que entende
    pages = labels.render_zpl(b"^XA^FO-5,abc^A0N,99999,0^FDok^FS^GFA,zz,zz,zz,zz^FS^GB99999999,1,1^FS^XZ")
    assert len(pages) == 1


def test_label_copies_get_viewer_and_old_raw_copies_are_reprocessed(admin, db):
    enable(admin)
    send(admin, [job(1), job(2), job(3)])
    upload(admin, 1, data=ZPL)
    upload(admin, 2, data=EPL)
    upload(admin, 3, data=b"\x02L\r\nD11\r\nlinguagem desconhecida\r\nE\r\n")
    # simula cópias gravadas pela versão anterior: tudo como "Outro (RAW)" e sem visualização
    for c in db.query(ArchivedCopy).all():
        c.file_format, c.pdf_status, c.pdf_error = "outro", "indisponivel", "Sem conversor para Outro (RAW)"
    db.commit()

    assert archive.convert_pending(db, get_settings()) == {"ok": 2, "indisponivel": 1}
    assert archive.convert_pending(db, get_settings()) == {}  # a desconhecida não volta para a fila
    by_job = {c.job_id: c for c in db.query(ArchivedCopy).all()}
    zpl_job = db.query(PrintJob).filter(PrintJob.event_record_id == 1).one()
    zpl = by_job[zpl_job.id]
    assert zpl.file_format == "zpl" and zpl.pdf_status == "ok"
    items = {i["id"]: i for i in admin.get("/api/v1/archive").json()["items"]}
    assert items[zpl.id]["format_label"] == "Etiqueta ZPL" and items[zpl.id]["pdf"] is True
    v = admin.get(f"/api/v1/archive/{zpl.id}/view")
    assert v.status_code == 200 and v.content.startswith(b"%PDF")
    other = next(c for c in by_job.values() if c.file_format == "outro")
    assert "não reconhece" in other.pdf_error and "EMF" not in other.pdf_error
    assert admin.get(f"/api/v1/archive/{zpl.id}/download").content == ZPL  # original intacto


@pytest.mark.skipif(shutil.which("gs") is None, reason="Ghostscript não instalado (vem na imagem Docker)")
def test_label_pdf_shows_the_same_image(tmp_path):
    """O PDF tem de mostrar a etiqueta como foi desenhada (um PNG mal embutido sai em listras)."""
    import subprocess

    from PIL import Image, ImageChops

    from app.services import labels

    (tmp_path / "e.pdf").write_bytes(labels.to_pdf("zpl", ZPL))
    subprocess.run(["gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pnggray", "-r203", "-dFirstPage=1",
                    "-dLastPage=1", f"-sOutputFile={tmp_path / 'p.png'}", str(tmp_path / "e.pdf")], check=True)
    page = Image.open(tmp_path / "p.png").convert("L").point(lambda v: 0 if v < 128 else 255)
    drawn = labels.render_zpl(ZPL)[0].point(lambda v: 0 if v < 128 else 255)
    page = page.resize(drawn.size)
    diff = ImageChops.difference(page, drawn)
    assert sum(1 for v in diff.getdata() if v) / (drawn.width * drawn.height) < 0.03
