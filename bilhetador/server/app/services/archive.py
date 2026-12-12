"""Cópias das impressões com rodízio por prazo (padrão: 30 dias).

O agente do servidor de impressão envia o arquivo de spool de cada trabalho já registrado. A cópia é
comprimida (gzip) e criptografada (Fernet, chave derivada da BILHETADOR_SECRET_KEY) antes de ir para
o disco, com nome aleatório e sem dados pessoais no caminho. Uma rotina diária apaga as cópias mais
antigas que o prazo, abrindo espaço para as novas.

O rodízio vale só para as cópias. O registro de cada impressão (extrato, relatórios, cotas e custos)
continua guardado sem prazo, porque os relatórios comparam até 12 meses de histórico.
"""
import base64
import gzip
import hashlib
import logging
import os
import secrets
import shutil
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import ArchivedCopy, ArchiveSettings, PrintJob, PrintServer

log = logging.getLogger(__name__)

GB = 1024**3
MB = 1024**2
PURGE_BATCH = 500
PURGE_HOUR = 2  # a rotina diária roda a partir das 02:00 (horário local)
EXTENSIONS = {"pdf": "pdf", "postscript": "ps", "pcl": "pcl", "xps": "xps", "emf": "spl", "zpl": "zpl", "epl": "epl",
              "outro": "prn"}
FORMAT_LABEL = {"pdf": "PDF", "postscript": "PostScript", "pcl": "PCL", "xps": "XPS", "emf": "EMF (spool do Windows)",
                "zpl": "Etiqueta ZPL", "epl": "Etiqueta EPL", "outro": "Outro (RAW)"}
LABEL_FORMATS = ("zpl", "epl")  # desenhadas pelo próprio app (services/labels.py), sem programa externo
# Motivo mostrado na tela quando o formato não tem visualização
NO_PREVIEW = {
    "emf": "O driver envia o trabalho em EMF, formato interno do Windows que não tem conversor para PDF.",
    "outro": "A impressora recebeu comandos numa linguagem que o Bilhetador não reconhece "
             "(não é PDF, PostScript, PCL, XPS, ZPL nem EPL).",
}


class ArchiveError(Exception):
    """Recusa com código HTTP para o agente (413 grande demais, 507 sem espaço, 409 desligado)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


# ---------- configuração ----------
def get_config(db: Session) -> ArchiveSettings:
    cfg = db.get(ArchiveSettings, 1)
    if cfg is None:
        cfg = ArchiveSettings(id=1, enabled=False, retention_days=30, max_file_mb=50, min_free_gb=5)
        db.add(cfg)
        db.flush()
    return cfg


def base_dir(settings: Settings) -> Path:
    return Path(settings.archive_dir)


def _safe_path(base: Path, rel: str) -> Path | None:
    """Caminho dentro da pasta do arquivo; recusa '..', caminho absoluto e links simbólicos."""
    root = base.resolve()
    target = (root / rel).resolve()
    if not target.is_relative_to(root) or target == root:
        return None
    return target


def _fernet(settings: Settings) -> Fernet:
    # Rótulo próprio: a chave das cópias é diferente da usada para senhas (SMTP, portal do fornecedor)
    digest = hashlib.sha256(b"bilhetador-archive:" + settings.secret_key.get_secret_value().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def detect_format(head: bytes) -> str:
    """Identifica o formato do spool pelos primeiros bytes."""
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"%!PS"):
        return "postscript"
    if head.startswith(b"PK\x03\x04"):
        return "xps"
    if head.startswith(b"\x1b%-12345X"):  # PJL: a linguagem vem no ENTER LANGUAGE
        upper = head[:4096].upper()
        if b"LANGUAGE=POSTSCRIPT" in upper or b"LANGUAGE = POSTSCRIPT" in upper:
            return "postscript"
        if b"LANGUAGE=PDF" in upper:
            return "pdf"
        return "pcl"
    if head.startswith(b"\x1bE") or head.startswith(b") HP-PCL XL"):
        return "pcl"
    if head[:4] == b"\x00\x00\x01\x00":
        return "emf"  # cabeçalho do spool EMF do Windows (versão 0x00010000)
    from app.services import labels

    if labels.is_zpl(head):
        return "zpl"  # impressora de etiqueta Zebra (e compatíveis): ^XA ... ^XZ
    if labels.is_epl(head):
        return "epl"
    return "outro"


def free_bytes(settings: Settings) -> tuple[int | None, int | None]:
    """(livre, total) do disco da pasta do arquivo; (None, None) se a pasta ainda não existe."""
    path = base_dir(settings)
    probe = path if path.exists() else path.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return None, None
    return usage.free, usage.total


def accepting(cfg: ArchiveSettings, settings: Settings) -> tuple[bool, str | None]:
    if not cfg.enabled:
        return False, "Cópias desligadas no painel"
    free, _ = free_bytes(settings)
    if free is not None and free < cfg.min_free_gb * GB:
        return False, f"Menos de {cfg.min_free_gb} GB livres no disco das cópias"
    return True, None


# ---------- gravação ----------
@dataclass
class StoreResult:
    copy: ArchivedCopy
    created: bool


def store(db: Session, settings: Settings, server: PrintServer, record_id: int, data: bytes) -> StoreResult:
    """Grava a cópia do trabalho (servidor, RecordId do evento 307). Idempotente por trabalho."""
    cfg = get_config(db)
    ok, reason = accepting(cfg, settings)
    if not ok:
        raise ArchiveError(409 if not cfg.enabled else 507, reason or "Recusado")
    if len(data) > cfg.max_file_mb * MB:
        raise ArchiveError(413, f"Arquivo acima de {cfg.max_file_mb} MB")
    if not data:
        raise ArchiveError(422, "Arquivo vazio")
    job = db.scalar(select(PrintJob).where(PrintJob.server_id == server.id, PrintJob.event_record_id == record_id))
    if job is None:
        raise ArchiveError(404, "Trabalho ainda não registrado; envie a cópia depois do lote de trabalhos")
    existing = db.scalar(select(ArchivedCopy).where(ArchivedCopy.job_id == job.id))
    if existing is not None:
        return StoreResult(existing, False)

    now = datetime.now(UTC)
    rel = f"{now:%Y/%m/%d}/{secrets.token_hex(16)}.bin"
    target = _safe_path(base_dir(settings), rel)
    if target is None:  # pragma: no cover - rel é gerado aqui
        raise ArchiveError(500, "Caminho inválido")
    blob = _fernet(settings).encrypt(gzip.compress(data, compresslevel=6))
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    with open(tmp, "wb") as fh:
        fh.write(blob)
    os.replace(tmp, target)  # nunca deixa arquivo pela metade com o nome final

    copy = ArchivedCopy(job_id=job.id, server_id=server.id, rel_path=rel, file_format=detect_format(data[:4096]),
                        size_bytes=len(data), stored_bytes=len(blob), sha256=hashlib.sha256(data).hexdigest(),
                        stored_at=now)
    db.add(copy)
    try:
        db.commit()
    except Exception:
        db.rollback()
        target.unlink(missing_ok=True)
        raise
    return StoreResult(copy, True)


def read(settings: Settings, copy: ArchivedCopy) -> bytes:
    path = _safe_path(base_dir(settings), copy.rel_path)
    if path is None or not path.is_file():
        raise FileNotFoundError(copy.rel_path)
    try:
        data = gzip.decompress(_fernet(settings).decrypt(path.read_bytes()))
    except InvalidToken:
        raise PermissionError("Cópia ilegível: a BILHETADOR_SECRET_KEY mudou depois da gravação") from None
    if hashlib.sha256(data).hexdigest() != copy.sha256:
        raise PermissionError("Cópia corrompida: o conteúdo não confere com o original")
    return data


def expires_at(copy: ArchivedCopy, cfg: ArchiveSettings) -> datetime:
    stored = copy.stored_at if copy.stored_at.tzinfo else copy.stored_at.replace(tzinfo=UTC)
    return stored + timedelta(days=cfg.retention_days)


# ---------- rodízio ----------
PURGE_LOCK = 7262031


def _is_pg(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def _lock(db: Session) -> bool:
    """Evita duas limpezas simultâneas (o app roda com mais de um worker). Trava de sessão: dura os vários commits."""
    if not _is_pg(db):
        return True
    return bool(db.execute(select(func.pg_try_advisory_lock(PURGE_LOCK))).scalar())


def _unlock(db: Session) -> None:
    if _is_pg(db):
        db.execute(select(func.pg_advisory_unlock(PURGE_LOCK)))
        db.commit()


def _sweep_orphans(base: Path, cutoff_day: date) -> tuple[int, int]:
    """Apaga arquivos sem registro em pastas de dias anteriores ao prazo (ex.: queda no meio da gravação)."""
    files = size = 0
    root = base.resolve()
    if not root.is_dir():
        return 0, 0
    for year in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and p.name.isdigit()):
        for month in sorted(p for p in year.iterdir() if p.is_dir() and not p.is_symlink() and p.name.isdigit()):
            for day in sorted(p for p in month.iterdir() if p.is_dir() and not p.is_symlink() and p.name.isdigit()):
                try:
                    folder_day = date(int(year.name), int(month.name), int(day.name))
                except ValueError:
                    continue
                if folder_day >= cutoff_day:
                    continue
                for f in day.iterdir():
                    if f.is_file() and not f.is_symlink() and f.suffix in (".bin", ".tmp"):
                        size += f.stat().st_size
                        f.unlink(missing_ok=True)
                        files += 1
                for folder in (day, month, year):
                    try:
                        folder.rmdir()  # só remove se vazia
                    except OSError:
                        break
    return files, size


def purge(db: Session, settings: Settings, now: datetime | None = None) -> dict:
    """Apaga as cópias guardadas há mais que o prazo. Nunca toca no registro das impressões."""
    now = now or datetime.now(UTC)
    if not _lock(db):
        return {"skipped": True}
    try:
        return _purge(db, settings, now)
    finally:
        _unlock(db)


def _purge(db: Session, settings: Settings, now: datetime) -> dict:
    cfg = get_config(db)
    days = max(int(cfg.retention_days or 30), 1)
    cutoff = now - timedelta(days=days)
    base = base_dir(settings)
    files = freed = 0
    while True:
        batch = db.scalars(select(ArchivedCopy).where(ArchivedCopy.stored_at < cutoff)
                           .order_by(ArchivedCopy.stored_at).limit(PURGE_BATCH)).all()
        if not batch:
            break
        for copy in batch:
            path = _safe_path(base, copy.rel_path)
            if path is not None and not path.is_symlink():
                path.unlink(missing_ok=True)
            if copy.pdf_rel_path:
                pdf = _safe_path(base, copy.pdf_rel_path)
                if pdf is not None and not pdf.is_symlink():
                    pdf.unlink(missing_ok=True)
            freed += copy.stored_bytes + (copy.pdf_bytes or 0)
            files += 1
            db.delete(copy)
        db.commit()
    orphan_files, orphan_bytes = _sweep_orphans(base, (cutoff - timedelta(days=1)).date())
    cfg = get_config(db)
    cfg.last_purge_at = now
    cfg.last_purge_files = files + orphan_files
    cfg.last_purge_bytes = freed + orphan_bytes
    db.commit()
    result = {"deleted": files, "orphans": orphan_files, "freed_bytes": freed + orphan_bytes,
              "cutoff": cutoff.isoformat(), "retention_days": days}
    log.info("Rodízio das cópias: %s", result)
    return result


def purge_due(db: Session, settings: Settings, now: datetime | None = None) -> bool:
    """Uma vez por dia, a partir das 02:00 locais (ou logo na primeira vez)."""
    now = now or datetime.now(UTC)
    cfg = get_config(db)
    if cfg.last_purge_at is None:
        return True
    tz = ZoneInfo(settings.timezone)
    local_now = now.astimezone(tz)
    last = cfg.last_purge_at if cfg.last_purge_at.tzinfo else cfg.last_purge_at.replace(tzinfo=UTC)
    return last.astimezone(tz).date() < local_now.date() and local_now.hour >= PURGE_HOUR


# ---------- indicador de espaço ----------
def usage(db: Session, settings: Settings, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    cfg = get_config(db)
    count, stored, original, oldest, newest = db.execute(
        select(func.count(ArchivedCopy.id),
               func.coalesce(func.sum(ArchivedCopy.stored_bytes + func.coalesce(ArchivedCopy.pdf_bytes, 0)), 0),
               func.coalesce(func.sum(ArchivedCopy.size_bytes), 0), func.min(ArchivedCopy.stored_at),
               func.max(ArchivedCopy.stored_at))).one()
    week = db.scalar(select(func.coalesce(func.sum(ArchivedCopy.stored_bytes + func.coalesce(ArchivedCopy.pdf_bytes, 0)), 0))
                     .where(ArchivedCopy.stored_at >= now - timedelta(days=7))) or 0
    formats = [{"format": f, "label": FORMAT_LABEL.get(f, f), "count": n, "bytes": int(b or 0)}
               for f, n, b in db.execute(select(ArchivedCopy.file_format, func.count(ArchivedCopy.id),
                                                func.sum(ArchivedCopy.stored_bytes))
                                         .group_by(ArchivedCopy.file_format)
                                         .order_by(func.sum(ArchivedCopy.stored_bytes).desc()))]
    pdf_counts = {k or "fila": n for k, n in db.execute(select(ArchivedCopy.pdf_status, func.count(ArchivedCopy.id))
                                                         .group_by(ArchivedCopy.pdf_status))}
    tools = {fmt: pdf_tool(settings, fmt) is not None for fmt in PDF_TOOL_SETTING}
    free, total = free_bytes(settings)
    per_day = int(week / 7)
    ok, reason = accepting(cfg, settings)
    return {
        "enabled": cfg.enabled, "retention_days": cfg.retention_days, "accepting": ok, "reason": reason,
        "count": int(count), "stored_bytes": int(stored), "original_bytes": int(original),
        "oldest_at": oldest, "newest_at": newest, "per_day_bytes": per_day,
        "projected_bytes": per_day * cfg.retention_days,
        "disk_free_bytes": free, "disk_total_bytes": total, "min_free_bytes": cfg.min_free_gb * GB,
        "formats": formats, "last_purge_at": cfg.last_purge_at, "last_purge_files": cfg.last_purge_files,
        "last_purge_bytes": cfg.last_purge_bytes,
        "pdf": {"enabled": settings.pdf_convert_enabled, "tools": tools, "ok": pdf_counts.get("ok", 0),
                "queued": pdf_counts.get("fila", 0) + pdf_counts.get("convertendo", 0),
                "failed": pdf_counts.get("falhou", 0), "unavailable": pdf_counts.get("indisponivel", 0)},
    }


# ---------- conversão para PDF (visualizar no navegador) ----------
PDF_TOOL_SETTING = {"postscript": "pdf_gs_bin", "pcl": "pdf_gpcl6_bin", "xps": "pdf_gxps_bin"}
PDF_BATCH = 20
PDF_STALE = timedelta(minutes=15)


def pdf_tool(settings: Settings, fmt: str) -> str | None:
    """Executável que converte o formato para PDF, se estiver instalado."""
    name = PDF_TOOL_SETTING.get(fmt)
    return shutil.which(getattr(settings, name)) if name else None


def _limits(settings: Settings):  # pragma: no cover - roda no processo filho
    def apply() -> None:
        import resource

        cpu = max(settings.pdf_timeout_seconds, 10)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_AS, (2 * GB, 2 * GB))
        out = settings.pdf_max_mb * MB
        resource.setrlimit(resource.RLIMIT_FSIZE, (out, out))
    return apply if os.name == "posix" else None


def to_pdf(settings: Settings, fmt: str, data: bytes) -> bytes:
    """Converte o spool para PDF. Levanta ValueError com o motivo quando não é possível."""
    if fmt == "pdf":
        if not data.startswith(b"%PDF"):
            raise ValueError("PDF inválido")
        return data
    if fmt in LABEL_FORMATS:
        from app.services import labels

        return labels.to_pdf(fmt, data)
    tool = pdf_tool(settings, fmt)
    if tool is None:
        raise LookupError(NO_PREVIEW.get(fmt) or f"Sem conversor para {FORMAT_LABEL.get(fmt, fmt)} neste servidor.")
    import subprocess
    import tempfile

    work = Path(tempfile.mkdtemp(prefix="blt-pdf-"))  # 0700: só o usuário do app lê o conteúdo aberto
    try:
        src, out = work / "entrada.prn", work / "saida.pdf"
        src.write_bytes(data)
        cmd = [tool, "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite", f"-sOutputFile={out}", str(src)]
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(work), "TMPDIR": str(work)}
        proc = subprocess.run(cmd, cwd=work, env=env, capture_output=True, timeout=settings.pdf_timeout_seconds,
                              preexec_fn=_limits(settings), check=False)
        pdf = out.read_bytes() if out.is_file() else b""
        if proc.returncode != 0 or not pdf.startswith(b"%PDF"):
            detail = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace").strip().splitlines()
            raise ValueError(f"Conversor terminou com código {proc.returncode}: {detail[-1] if detail else 'sem saída'}")
        return pdf
    except subprocess.TimeoutExpired:
        raise ValueError(f"Conversão passou de {settings.pdf_timeout_seconds} s") from None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _claim(db: Session, copy_id: int, now: datetime) -> bool:
    """Marca a cópia como 'convertendo' só se ninguém pegou antes (o app roda com 2 workers)."""
    from sqlalchemy import update

    res = db.execute(update(ArchivedCopy).where(ArchivedCopy.id == copy_id, ArchivedCopy.pdf_status.is_(None))
                     .values(pdf_status="convertendo", pdf_at=now))
    db.commit()
    return res.rowcount == 1


def convert_one(db: Session, settings: Settings, copy: ArchivedCopy) -> str:
    now = datetime.now(UTC)
    try:
        data = read(settings, copy)
        if copy.file_format == "outro":  # cópia gravada antes de o formato ser reconhecido (ex.: etiquetas)
            copy.file_format = detect_format(data[:4096])
        pdf = to_pdf(settings, copy.file_format, data)
        if len(pdf) > settings.pdf_max_mb * MB:
            raise ValueError(f"PDF acima de {settings.pdf_max_mb} MB")
        rel = copy.rel_path[:-4] + ".pdf.bin" if copy.rel_path.endswith(".bin") else copy.rel_path + ".pdf"
        target = _safe_path(base_dir(settings), rel)
        if target is None:  # pragma: no cover
            raise ValueError("Caminho inválido")
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(_fernet(settings).encrypt(pdf))
        os.replace(tmp, target)
        copy.pdf_rel_path, copy.pdf_bytes, copy.pdf_status, copy.pdf_error = rel, target.stat().st_size, "ok", None
    except LookupError as exc:
        copy.pdf_status, copy.pdf_error = "indisponivel", str(exc)[:255]
    except (ValueError, OSError, PermissionError) as exc:
        copy.pdf_status, copy.pdf_error = "falhou", str(exc)[:255]
        log.warning("Cópia %s não convertida para PDF: %s", copy.id, exc)
    copy.pdf_at = now
    db.commit()
    return copy.pdf_status


def convert_pending(db: Session, settings: Settings, limit: int = PDF_BATCH) -> dict:
    """Converte as cópias que ainda não têm PDF. Formatos sem conversor ficam como 'indisponível'."""
    from sqlalchemy import update

    now = datetime.now(UTC)
    # conversão interrompida (queda do app no meio): volta para a fila
    db.execute(update(ArchivedCopy).where(ArchivedCopy.pdf_status == "convertendo", ArchivedCopy.pdf_at < now - PDF_STALE)
               .values(pdf_status=None))
    # cópias marcadas sem visualização por uma versão anterior (mensagem antiga): tenta de novo uma vez.
    # Etiquetas ZPL/EPL gravadas como "Outro (RAW)" ganham a visualização sem precisar imprimir de novo.
    db.execute(update(ArchivedCopy).where(ArchivedCopy.pdf_status == "indisponivel",
                                          ArchivedCopy.pdf_error.like("Sem conversor para %"),
                                          ArchivedCopy.file_format.in_(("outro", "emf")))
               .values(pdf_status=None, pdf_error=None))
    db.commit()
    ids = db.scalars(select(ArchivedCopy.id).where(ArchivedCopy.pdf_status.is_(None))
                     .order_by(ArchivedCopy.id).limit(limit)).all()
    result: dict[str, int] = {}
    for cid in ids:
        if not _claim(db, cid, now):
            continue
        copy = db.get(ArchivedCopy, cid)
        if copy is None:
            continue
        status = convert_one(db, settings, copy)
        result[status] = result.get(status, 0) + 1
    return result


def read_pdf(settings: Settings, copy: ArchivedCopy) -> bytes:
    if copy.pdf_status != "ok" or not copy.pdf_rel_path:
        raise FileNotFoundError("sem PDF")
    path = _safe_path(base_dir(settings), copy.pdf_rel_path)
    if path is None or not path.is_file():
        raise FileNotFoundError(copy.pdf_rel_path)
    try:
        return _fernet(settings).decrypt(path.read_bytes())
    except InvalidToken:
        raise PermissionError("PDF ilegível: a BILHETADOR_SECRET_KEY mudou depois da gravação") from None
