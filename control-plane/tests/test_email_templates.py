from email.message import EmailMessage

from app.core.config import settings
from app.services import email as email_service
from app.services.email_templates import team_invitation_email_html, verification_email_html


def _configure(monkeypatch, sent):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_username", "u")
    monkeypatch.setattr(settings, "smtp_password", "p")
    monkeypatch.setattr(settings, "email_from", "ORDIUM <no-reply@example.com>")
    monkeypatch.setattr(settings, "public_base_url", "https://www.ordium.dev/")
    monkeypatch.setattr(email_service, "_deliver", sent.append)
    monkeypatch.setattr(email_service, "_deliver_verification", sent.append)


def _parts(message: EmailMessage):
    plain = message.get_body(preferencelist=("plain",)).get_content()
    html = message.get_body(preferencelist=("html",)).get_content()
    images = [p for p in message.walk() if p.get_content_type() == "image/png"]
    return plain, html, images


def test_verification_email_has_text_html_and_inline_logo(monkeypatch):
    sent = []
    _configure(monkeypatch, sent)
    email_service.send_verification_email(recipient="a@example.com", first_name="Youcef", token="tok123")
    plain, html, images = _parts(sent[0])
    link = "https://www.ordium.dev/verify-email?token=tok123"
    assert link in plain and link in html
    assert 'dir="rtl"' in html and "مرحبًا Youcef" in html
    assert "cid:ordium-logo" in html
    assert len(images) == 1 and images[0]["Content-ID"] == "<ordium-logo>"


def test_invitation_email_html(monkeypatch):
    sent = []
    _configure(monkeypatch, sent)
    assert email_service.send_team_invitation_email(
        recipient="b@example.com", organization_name="Shop", inviter_name="Amina",
        link="https://www.ordium.dev/invite?token=x&y=1", expires_days=7,
    ) is True
    plain, html, images = _parts(sent[0])
    assert "https://www.ordium.dev/invite?token=x&amp;y=1" in html
    assert "7 أيام" in html and "Amina" in html and len(images) == 1


def test_user_values_are_escaped():
    html = team_invitation_email_html(
        organization_name='<script>alert(1)</script>', inviter_name='"><img src=x>',
        link='https://x.test/?a="b"', expires_days=7,
    )
    assert "<script>" not in html and "<img src=x>" not in html
    assert "&lt;script&gt;" in html and 'href="https://x.test/?a=&quot;b&quot;"' in html
    assert "<b>" not in verification_email_html(first_name="<b>", link="https://x.test")


def test_password_reset_email(monkeypatch):
    sent = []
    _configure(monkeypatch, sent)
    email_service.send_password_reset_email(recipient="c@example.com", first_name="Rania", token="rst")
    plain, html, images = _parts(sent[0])
    link = "https://www.ordium.dev/reset-password?token=rst"
    assert link in plain and link in html and "60 دقيقة" in html and len(images) == 1


def test_password_changed_email(monkeypatch):
    sent = []
    _configure(monkeypatch, sent)
    email_service.send_password_changed_email(recipient="d@example.com", first_name="<x>")
    plain, html, images = _parts(sent[0])
    assert "https://www.ordium.dev/forgot-password" in html and "<x>" not in html and len(images) == 1


def test_google_linked_email(monkeypatch):
    sent = []
    _configure(monkeypatch, sent)
    email_service.send_google_linked_email(recipient="e@example.com", first_name="<y>")
    plain, html, images = _parts(sent[0])
    assert "https://www.ordium.dev/forgot-password" in html and "<y>" not in html and len(images) == 1
