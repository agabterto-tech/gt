"""Utilitários de linha de comando.

    python -m app.cli hash-password            # gera hash para BILHETADOR_ADMIN_PASSWORD_HASH
    python -m app.cli pfx-to-pem cert.pfx DIR  # converte certificado .pfx em PEM (senha em BILHETADOR_PFX_PASSWORD)
    python -m app.cli new-secret               # gera BILHETADOR_SECRET_KEY
    python -m app.cli create-server PRINTSRV01 # cadastra servidor e mostra a chave do agente
    python -m app.cli ad-sync                  # sincroniza usuários/setores do AD (agendar diariamente)
    python -m app.cli seed-demo                # dados fictícios para homologação
"""
import argparse
import getpass
import os
import random
import secrets
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.config import get_settings
from app.db import get_sessionmaker, init_db
from app.models import Department, Printer, PrintServer, User
from app.schemas import AgentJob
from app.security import audit, hash_api_key, hash_password, new_api_key
from app.services import ad
from app.services.ingest import ingest_jobs
from app.services.periods import tz


def cmd_hash_password(args: argparse.Namespace) -> None:
    if args.stdin:  # usado pelo instalador Windows (senha não aparece na linha de comando)
        pwd = sys.stdin.readline().rstrip("\r\n")
    else:
        pwd = getpass.getpass("Nova senha: ")
        if pwd != getpass.getpass("Confirme: "):
            sys.exit("As senhas não conferem.")
    if len(pwd) < 12:
        sys.exit("Use ao menos 12 caracteres.")
    print(hash_password(pwd))


def cmd_pfx_to_pem(args: argparse.Namespace) -> None:
    """Converte o certificado .pfx da CA interna em cert/key PEM para o uvicorn."""
    from pathlib import Path

    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, pkcs12

    password = os.environ.get("BILHETADOR_PFX_PASSWORD", "").encode() or None
    key, cert, chain = pkcs12.load_key_and_certificates(Path(args.pfx).read_bytes(), password)
    if key is None or cert is None:
        sys.exit("O .pfx precisa conter o certificado e a chave privada.")
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    pem = cert.public_bytes(Encoding.PEM) + b"".join(c.public_bytes(Encoding.PEM) for c in chain or [])
    (out / "bilhetador.crt").write_bytes(pem)
    (out / "bilhetador.key").write_bytes(
        key.private_bytes(Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption()))
    print(f"Certificado: {cert.subject.rfc4514_string()} (válido até {cert.not_valid_after_utc:%d/%m/%Y})")


def cmd_new_secret(_: argparse.Namespace) -> None:
    print(secrets.token_hex(32))


def cmd_create_server(args: argparse.Namespace) -> None:
    init_db()
    key = new_api_key()
    with get_sessionmaker()() as db:
        db.add(PrintServer(name=args.name.upper(), description=args.description, api_key_hash=hash_api_key(key)))
        audit(db, "cli", "servidor_criado", args.name.upper())
        db.commit()
    print(f"Servidor {args.name.upper()} cadastrado.\nChave do agente (guarde agora, não será exibida novamente):\n{key}")


def cmd_ad_sync(_: argparse.Namespace) -> None:
    init_db()
    with get_sessionmaker()() as db:
        result = ad.sync_users(db, get_settings())
        audit(db, "cli", "ad_sync", str(result))
        db.commit()
    print(result)


_HOUR_WEIGHTS = [0, 0, 0, 0, 0, 0, 1, 4, 10, 16, 14, 12, 7, 9, 15, 13, 11, 8, 4, 2, 1, 1, 0, 0]


def cmd_seed_demo(args: argparse.Namespace) -> None:
    """Gera dados fictícios: 3 servidores, impressoras, setores, ~1100 usuários."""
    init_db()
    rnd = random.Random(42)
    settings = get_settings()
    depts = ["Atendimento", "Faturamento", "Auditoria Médica", "Financeiro", "Recursos Humanos",
             "Tecnologia da Informação", "Comercial", "Regulação", "Jurídico", "Diretoria", "Hospital Dia",
             "Laboratório"]
    with get_sessionmaker()() as db:
        if db.scalar(select(PrintServer).limit(1)):
            sys.exit("Banco já possui dados; seed-demo só roda em base vazia.")
        dept_objs = [Department(name=n, cost_center=f"CC{100 + i}", monthly_page_quota=rnd.choice([None, 4000, 8000]))
                     for i, n in enumerate(depts)]
        db.add_all(dept_objs)
        db.flush()
        users = []
        for i in range(1100):
            d = rnd.choice(dept_objs)
            users.append(User(username=f"usuario{i:04d}", display_name=f"Colaborador {i:04d}", source="ad",
                              department_id=d.id, cost_center=d.cost_center,
                              monthly_page_quota=rnd.choice([None, None, 300, 500])))
        db.add_all(users)
        servers = []
        for i in range(1, 4):
            s = PrintServer(name=f"PRINTSRV0{i}", description=f"Servidor de impressão {i}",
                            api_key_hash=hash_api_key(new_api_key()), agent_version="1.0.0",
                            last_seen_at=datetime.now(UTC) - timedelta(minutes=rnd.choice([1, 2, 45])))
            db.add(s)
            servers.append(s)
        db.flush()
        for s in servers:
            for j in range(1, 9):
                color = j <= 2
                db.add(Printer(server_id=s.id, name=f"{s.name[-2:]}-{'COLOR' if color else 'MONO'}-{j:02d}",
                               location=rnd.choice(depts), is_color=color))
        db.commit()
        now = datetime.now(UTC)
        record = 1
        for s in servers:
            printers = db.scalars(select(Printer).where(Printer.server_id == s.id)).all()
            jobs = []
            for _ in range(args.jobs // 3):
                p = rnd.choice(printers)
                u = rnd.choice(users)
                # horário comercial com picos às 9h e às 14h, como num dia real de atendimento
                day = now.astimezone(tz()) - timedelta(days=int(rnd.random() * args.days))
                hour = rnd.choices(range(24), weights=_HOUR_WEIGHTS)[0]
                when = day.replace(hour=hour, minute=rnd.randint(0, 59), second=rnd.randint(0, 59))
                if when > now:
                    continue
                if when.astimezone().weekday() >= 5 and rnd.random() < 0.8:
                    continue
                jobs.append(AgentJob(record_id=record, job_id=record % 9999, document=f"documento_{record}.pdf",
                                     user=f"UNIMED\\{u.username}", client=f"WS{rnd.randint(1, 900):04d}",
                                     printer=p.name, port="IP_10.0.0.1", size_bytes=rnd.randint(10_000, 5_000_000),
                                     pages=rnd.choice([1, 1, 1, 2, 2, 3, 5, 10, 20]),
                                     copies=rnd.choice([1, 1, 1, 1, 2]),
                                     color=p.is_color and rnd.random() < 0.6, printed_at=when))
                record += 1
            for i in range(0, len(jobs), 500):
                ingest_jobs(db, s, jobs[i:i + 500], settings)
    print("Dados de demonstração criados.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="bilhetador")
    sub = parser.add_subparsers(required=True)
    p = sub.add_parser("hash-password")
    p.add_argument("--stdin", action="store_true")
    p.set_defaults(fn=cmd_hash_password)
    p = sub.add_parser("pfx-to-pem")
    p.add_argument("pfx")
    p.add_argument("outdir")
    p.set_defaults(fn=cmd_pfx_to_pem)
    sub.add_parser("new-secret").set_defaults(fn=cmd_new_secret)
    p = sub.add_parser("create-server")
    p.add_argument("name")
    p.add_argument("--description")
    p.set_defaults(fn=cmd_create_server)
    sub.add_parser("ad-sync").set_defaults(fn=cmd_ad_sync)
    p = sub.add_parser("seed-demo")
    p.add_argument("--jobs", type=int, default=30000)
    p.add_argument("--days", type=int, default=60)
    p.set_defaults(fn=cmd_seed_demo)
    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
