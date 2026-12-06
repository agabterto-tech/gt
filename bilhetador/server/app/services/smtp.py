"""Configuração efetiva do SMTP: a do painel (banco) tem prioridade; senão, a do .env.

A senha salva pelo painel fica criptografada (Fernet) com chave derivada da BILHETADOR_SECRET_KEY.
Trocar a SECRET_KEY invalida a senha salva, que precisa ser informada de novo.
"""
import base64
import hashlib
import smtplib
import socket
import ssl
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken

from app.config import Settings

SECURITY = ("starttls", "ssl", "none")


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    security: str
    username: str | None
    password: str | None
    from_addr: str
    source: str  # painel | env


def _fernet(settings: Settings) -> Fernet:
    digest = hashlib.sha256(b"bilhetador-smtp:" + settings.secret_key.get_secret_value().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(settings: Settings, password: str) -> str:
    return _fernet(settings).encrypt(password.encode()).decode()


def decrypt(settings: Settings, token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet(settings).decrypt(token.encode()).decode()
    except InvalidToken:
        return None


def from_row(settings: Settings, row) -> SmtpConfig:
    return SmtpConfig(row.host, row.port, row.security, row.username or None,
                      decrypt(settings, row.password_enc), row.from_addr, "painel")


def effective(settings: Settings) -> SmtpConfig | None:
    from app.db import get_sessionmaker
    from app.models import SmtpSettings

    try:
        with get_sessionmaker()() as db:
            row = db.get(SmtpSettings, 1)
            if row is not None and row.host:
                return from_row(settings, row)
    except Exception:  # noqa: BLE001  (tabela ainda inexistente: cai no .env)
        pass
    if settings.smtp_host:
        pwd = settings.smtp_password.get_secret_value() if settings.smtp_password else None
        return SmtpConfig(settings.smtp_host, settings.smtp_port, settings.smtp_security, settings.smtp_user or None,
                          pwd, settings.smtp_from, "env")
    return None


def explain(exc: Exception) -> str:
    """Mensagem em português e acionável para falhas de SMTP (sem expor a senha)."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ("Usuário ou senha recusados pelo servidor. No Gmail use uma senha de app; "
                "no Microsoft 365 ative o SMTP autenticado na caixa.")
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return "Remetente recusado: use o mesmo endereço da conta que faz login."
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "Destinatário recusado pelo servidor."
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return "O servidor não aceita essa segurança. Teste STARTTLS na porta 587 ou SSL na 465."
    if isinstance(exc, ssl.SSLError):
        return "Falha de TLS/SSL. Confira a combinação: STARTTLS com porta 587, SSL com porta 465."
    if isinstance(exc, socket.gaierror):
        return "Servidor não encontrado (DNS). Confira o endereço do SMTP."
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "Tempo esgotado. A porta pode estar bloqueada pelo firewall ou pelo provedor da nuvem."
    if isinstance(exc, ConnectionRefusedError):
        return "Conexão recusada: porta errada ou serviço fechado."
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return "O servidor encerrou a conexão. Confira porta e segurança."
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"O servidor respondeu {exc.smtp_code}: {exc.smtp_error.decode(errors='replace')[:200]}"
    return f"{type(exc).__name__}: {str(exc)[:200]}"
