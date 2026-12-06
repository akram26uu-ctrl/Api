from email.message import EmailMessage
import smtplib

from app.core.config import settings
from app.services.email_logo import LOGO_PNG
from app.services.email_templates import LOGO_CID, google_linked_email_html, password_changed_email_html, password_reset_email_html, team_invitation_email_html, verification_email_html
from app.services.password_reset import RESET_TOKEN_MINUTES

class EmailDeliveryError(RuntimeError):
    pass


def _attach_html(message: EmailMessage, html: str) -> None:
    """Add the branded HTML version (plain text stays as the fallback) with the logo inline."""
    message.add_alternative(html, subtype="html")
    html_part = message.get_payload()[-1]
    html_part.add_related(LOGO_PNG, maintype="image", subtype="png", cid=f"<{LOGO_CID}>", filename="ordium.png")

def send_verification_email(*, recipient: str, first_name: str, token: str) -> None:
    if not all((settings.smtp_host, settings.smtp_username, settings.smtp_password, settings.email_from)):
        if settings.environment != "production":
            return
        raise EmailDeliveryError("Email delivery is not configured")
    link = f"{settings.public_base_url.rstrip('/')}/verify-email?token={token}"
    message = EmailMessage()
    # Arabic first (the product's default language), then French and English.
    message["Subject"] = "فعّل حسابك في ORDIUM / Activez votre compte ORDIUM / Verify your ORDIUM account"
    message["From"] = settings.email_from
    message["To"] = recipient
    message.set_content(
        f"مرحبًا {first_name}،\n\n"
        f"شكرًا لتسجيلك في ORDIUM. فعّل حسابك من هذا الرابط:\n{link}\n\n"
        f"الرابط صالح 30 دقيقة. إذا انتهت صلاحيته فاطلب رابطًا جديدًا من صفحة تسجيل الدخول.\n"
        f"إذا لم تنشئ هذا الحساب فتجاهل هذه الرسالة.\n\n"
        f"---\n\n"
        f"Bonjour {first_name},\n\n"
        f"Merci de votre inscription à ORDIUM. Activez votre compte avec ce lien :\n{link}\n\n"
        f"Le lien est valable 30 minutes. S'il a expiré, demandez-en un nouveau depuis la page de connexion.\n"
        f"Si vous n'avez pas créé ce compte, ignorez ce message.\n\n"
        f"---\n\n"
        f"Hello {first_name},\n\n"
        f"Thanks for signing up to ORDIUM. Verify your account with this link:\n{link}\n\n"
        f"The link is valid for 30 minutes. If it has expired, request a new one from the sign-in page.\n"
        f"If you did not create this account, ignore this email.\n"
    )
    _attach_html(message, verification_email_html(first_name=first_name, link=link))
    _deliver_verification(message)


def _deliver_verification(message: EmailMessage) -> None:
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
            smtp.starttls()
            smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailDeliveryError("Unable to deliver verification email") from exc


def _deliver(message: EmailMessage) -> None:
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
            smtp.starttls()
            smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailDeliveryError("Unable to deliver email") from exc


def send_team_invitation_email(*, recipient: str, organization_name: str, inviter_name: str, link: str, expires_days: int) -> bool:
    """Returns False when email is not configured outside production (the inviter can copy the link)."""
    if not all((settings.smtp_host, settings.smtp_username, settings.smtp_password, settings.email_from)):
        if settings.environment != "production":
            return False
        raise EmailDeliveryError("Email delivery is not configured")
    message = EmailMessage()
    message["Subject"] = f"دعوة للانضمام إلى فريق {organization_name} على ORDIUM / Join {organization_name} on ORDIUM"
    message["From"] = settings.email_from
    message["To"] = recipient
    message.set_content(
        f"مرحبًا،\n\n"
        f"دعاك {inviter_name} للانضمام إلى فريق {organization_name} على ORDIUM لمتابعة الطلبات وتأكيدها.\n"
        f"أنشئ حسابك من هذا الرابط:\n{link}\n\n"
        f"الرابط صالح {expires_days} أيام. إذا لم تكن تتوقع هذه الدعوة فتجاهل هذه الرسالة.\n\n"
        f"---\n\n"
        f"Hello,\n\n"
        f"{inviter_name} invited you to join the {organization_name} team on ORDIUM.\n"
        f"Create your account here:\n{link}\n\n"
        f"This link is valid for {expires_days} days. If you were not expecting this invitation, ignore this email.\n"
    )
    _attach_html(message, team_invitation_email_html(
        organization_name=organization_name, inviter_name=inviter_name, link=link, expires_days=expires_days,
    ))
    _deliver(message)
    return True


def send_password_reset_email(*, recipient: str, first_name: str, token: str) -> None:
    if not all((settings.smtp_host, settings.smtp_username, settings.smtp_password, settings.email_from)):
        if settings.environment != "production":
            return
        raise EmailDeliveryError("Email delivery is not configured")
    link = f"{settings.public_base_url.rstrip('/')}/reset-password?token={token}"
    minutes = RESET_TOKEN_MINUTES
    message = EmailMessage()
    message["Subject"] = "إعادة تعيين كلمة المرور في ORDIUM / Réinitialiser votre mot de passe / Reset your ORDIUM password"
    message["From"] = settings.email_from
    message["To"] = recipient
    message.set_content(
        f"مرحبًا {first_name}،\n\n"
        f"وصلنا طلب لإعادة تعيين كلمة مرور حسابك في ORDIUM. اختر كلمة مرور جديدة من هذا الرابط:\n{link}\n\n"
        f"الرابط صالح {minutes} دقيقة ويعمل مرة واحدة. إذا لم تطلب ذلك فتجاهل هذه الرسالة.\n\n"
        f"---\n\n"
        f"Bonjour {first_name},\n\nChoisissez un nouveau mot de passe ORDIUM avec ce lien (valable {minutes} minutes) :\n{link}\n"
        f"Si vous n'avez rien demandé, ignorez ce message.\n\n"
        f"---\n\n"
        f"Hello {first_name},\n\nChoose a new ORDIUM password with this link (valid for {minutes} minutes):\n{link}\n"
        f"If you did not ask for this, ignore this email.\n"
    )
    _attach_html(message, password_reset_email_html(first_name=first_name, link=link, minutes=minutes))
    _deliver(message)


def send_password_changed_email(*, recipient: str, first_name: str) -> None:
    """Security notice after a password change or reset. Raises EmailDeliveryError on SMTP failure."""
    if not all((settings.smtp_host, settings.smtp_username, settings.smtp_password, settings.email_from)):
        if settings.environment != "production":
            return
        raise EmailDeliveryError("Email delivery is not configured")
    from datetime import datetime
    from zoneinfo import ZoneInfo
    when = datetime.now(ZoneInfo("Africa/Algiers")).strftime("%Y-%m-%d %H:%M")
    link = f"{settings.public_base_url.rstrip('/')}/forgot-password"
    message = EmailMessage()
    message["Subject"] = "تغيّرت كلمة مرور حسابك في ORDIUM / Votre mot de passe a été modifié / Your ORDIUM password was changed"
    message["From"] = settings.email_from
    message["To"] = recipient
    message.set_content(
        f"مرحبًا {first_name}،\n\n"
        f"تغيّرت كلمة مرور حسابك في ORDIUM يوم {when} (بتوقيت الجزائر). إذا كنت أنت فلا تحتاج إلى أي شيء.\n"
        f"إذا لم تكن أنت فاختر كلمة مرور جديدة فورًا من هنا:\n{link}\n\n"
        f"---\n\n"
        f"Your ORDIUM password was changed on {when} (Algiers time). If this wasn't you, reset it now: {link}\n"
    )
    _attach_html(message, password_changed_email_html(first_name=first_name, link=link, when=when))
    _deliver(message)


def send_google_linked_email(*, recipient: str, first_name: str) -> None:
    """Security notice when Google is linked to an existing account. Raises EmailDeliveryError."""
    if not all((settings.smtp_host, settings.smtp_username, settings.smtp_password, settings.email_from)):
        if settings.environment != "production":
            return
        raise EmailDeliveryError("Email delivery is not configured")
    link = f"{settings.public_base_url.rstrip('/')}/forgot-password"
    message = EmailMessage()
    message["Subject"] = "رُبط حساب Google بحسابك في ORDIUM / Compte Google lié / Google account linked"
    message["From"] = settings.email_from
    message["To"] = recipient
    message.set_content(
        f"مرحبًا {first_name}،\n\n"
        f"رُبط حساب Google يحمل بريدك بحسابك في ORDIUM، ويمكن الدخول به من الآن. إذا كنت أنت فلا تحتاج إلى أي شيء.\n"
        f"إذا لم تكن أنت فغيّر كلمة المرور فورًا من هنا:\n{link}\n\n"
        f"---\n\n"
        f"A Google account with your email was linked to your ORDIUM account. If this wasn't you, reset your password now: {link}\n"
    )
    _attach_html(message, google_linked_email_html(first_name=first_name, link=link))
    _deliver(message)
