"""Email értesítések (SMTP) — beosztás-közlés, módosítás, távollét-döntés.

A beállítások a DB-ben élnek (email_settings, jelszó Fernet-titkosítva).
A küldés best-effort: hiba esetén logolunk, a fő művelet (pl. közzététel)
sosem bukik el az email miatt. A blokkoló smtplib hívás külön szálon fut.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_pii
from app.models import EmailSettings

logger = logging.getLogger(__name__)


@dataclass
class SmtpConfig:
    host: str
    port: int
    username: str | None
    password: str | None
    from_address: str
    use_tls: bool


async def load_smtp_config(db: AsyncSession) -> SmtpConfig | None:
    """None, ha nincs bekapcsolva vagy hiányos a konfiguráció."""
    row = (
        await db.execute(select(EmailSettings).where(EmailSettings.id == 1))
    ).scalar_one_or_none()
    if row is None or not row.enabled or not row.host or not row.from_address:
        return platform_smtp_config()
    return SmtpConfig(
        host=row.host,
        port=row.port,
        username=row.username,
        password=decrypt_pii(row.password_encrypted),
        from_address=row.from_address,
        use_tls=row.use_tls,
    )


def platform_smtp_config() -> SmtpConfig | None:
    """A WFM_SMTP_* env-ből származó tartalék (a Flotta állítja be az új
    példányokra) — None, ha nincs host vagy feladó."""
    from app.core.config import get_settings

    s = get_settings()
    if not s.smtp_host or not s.smtp_from:
        return None
    return SmtpConfig(
        host=s.smtp_host, port=int(s.smtp_port or 587),
        username=s.smtp_user or None, password=s.smtp_password or None,
        from_address=s.smtp_from, use_tls=bool(s.smtp_tls),
    )


Attachment = tuple[str, bytes, str, str]  # (filename, data, maintype, subtype)


class EmailRecipientsRefused(Exception):
    """208. kör (a53cc3dd): a levelezőszerver a címzettet visszautasította
    (550 — nem létező cím, elgépelt domain). A hívó ezt a felületen ki tudja
    írni, hogy ne az SMTP-beállításokat gyanúsítsa a felhasználó."""

    def __init__(self, addresses: list[str]):
        super().__init__(", ".join(addresses))
        self.addresses = addresses


def split_addresses(value: str | None) -> list[str]:
    """Több e-mail cím vesszővel/pontosvesszővel elválasztva → tiszta lista.
    A partnerhez több cím rögzíthető; minden számla/értesítés mindre megy."""
    if not value:
        return []
    return [p.strip() for p in str(value).replace(";", ",").split(",") if p.strip()]


def _send_sync(
    config: SmtpConfig,
    to: str,
    subject: str,
    body: str,
    attachments: list[Attachment] | None = None,
    html: str | None = None,
) -> None:
    msg = EmailMessage()
    msg["From"] = config.from_address
    # Többcímes küldés: a "to" lehet vesszős/pontosvesszős lista is.
    msg["To"] = ", ".join(split_addresses(to)) or to
    msg["Subject"] = subject
    msg.set_content(body)
    if html:  # 159. kör: formázott levél — a sima szöveg a tartalék (text/plain + text/html)
        msg.add_alternative(html, subtype="html")
    for filename, data, maintype, subtype in attachments or []:
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)

    if config.port == 465:
        with smtplib.SMTP_SSL(config.host, config.port, timeout=15) as server:
            if config.username:
                server.login(config.username, config.password or "")
            server.send_message(msg)
    else:
        with smtplib.SMTP(config.host, config.port, timeout=15) as server:
            if config.use_tls:
                server.starttls()
            if config.username:
                server.login(config.username, config.password or "")
            server.send_message(msg)


async def send_email(
    config: SmtpConfig,
    to: str,
    subject: str,
    body: str,
    attachments: list[Attachment] | None = None,
    html: str | None = None,
    raise_refused: bool = False,
) -> bool:
    """Egy email elküldése (opcionális csatolmányokkal, HTML-változattal). False hibánál (logolva).
    ``raise_refused=True``: ha a szerver a címzettet utasítja vissza, EmailRecipientsRefused."""
    try:
        await asyncio.to_thread(_send_sync, config, to, subject, body, attachments, html)
        return True
    except smtplib.SMTPRecipientsRefused as exc:
        domain = to.rsplit("@", 1)[-1] if "@" in (to or "") else "?"
        logger.warning("Email küldés sikertelen (címzett visszautasítva): %s → *@%s", subject, domain, exc_info=True)
        if raise_refused:
            raise EmailRecipientsRefused(list(exc.recipients)) from exc
        return False
    except Exception:
        # A címzett e-mail címe személyes adat: a naplóba csak a domain kerül.
        domain = to.rsplit("@", 1)[-1] if "@" in (to or "") else "?"
        logger.warning("Email küldés sikertelen: %s → *@%s", subject, domain, exc_info=True)
        return False


async def send_many(config: SmtpConfig, messages: list[tuple[str, str, str]]) -> None:
    """Háttérfeladatként futtatott tömeges küldés: (to, subject, body) lista."""
    for to, subject, body in messages:
        await send_email(config, to, subject, body)
