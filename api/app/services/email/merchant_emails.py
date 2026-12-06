"""Emails for billing and quota events.

The notification service already decides *when* a merchant must be told (with de-duplication);
the worker (scripts/send_merchant_emails.py) emails each notification of these kinds once.
"""
from __future__ import annotations

import smtplib
from dataclasses import dataclass
from email.message import EmailMessage

from app.core import billing_plans
from app.core.config import settings
from app.services.email.layout import LOGO_CID, render_email, strong
from app.services.email.logo import LOGO_PNG

FOOTER_AR = "تصلك هذه الرسالة لأنك صاحب حساب ORDIUM. تفاصيل الفوترة كلها في لوحة التحكم."
FOOTER_INTL = "Billing notice for your ORDIUM account. · Avis de facturation de votre compte ORDIUM."

INTERVAL_AR = {"month": "شهري", "year": "سنوي"}
METHOD_AR = {"edahabia": "الذهبية (Edahabia)", "cib": "CIB"}


class EmailDeliveryError(RuntimeError):
    pass


@dataclass
class RenderedEmail:
    subject: str
    text: str
    html: str


def email_configured() -> bool:
    return all((settings.smtp_host, settings.smtp_username, settings.smtp_password, settings.email_from))


def billing_link() -> str:
    base = (settings.public_web_base_url or "https://www.ordium.dev").rstrip("/")
    return f"{base}/dashboard#/settings/usage"


def _dzd(amount: int | None) -> str:
    return f"{amount or 0:,} دج".replace(",", " ")


def _num(value) -> str:
    try:
        return f"{int(value):,}".replace(",", " ")
    except (TypeError, ValueError):
        return str(value or "")


def _email(subject_ar: str, subject_intl: str, *, heading: str, paragraphs: list[str], button: str, note: str,
           text_lines: list[str], details: list[tuple[str, str]] | None = None) -> RenderedEmail:
    link = billing_link()
    html = render_email(title=subject_ar, preheader=text_lines[0], heading=heading, paragraphs=paragraphs,
                        button_label=button, link=link, note=note, footer_ar=FOOTER_AR, footer_intl=FOOTER_INTL,
                        details=details)
    detail_text = "".join(f"{label}: {value}\n" for label, value in (details or []))
    text = "\n".join(text_lines) + "\n\n" + detail_text + f"\n{link}\n\n---\n{FOOTER_INTL}\n"
    return RenderedEmail(subject=f"{subject_ar} / {subject_intl}", text=text, html=html)


def render(kind: str, meta: dict, *, payment=None) -> RenderedEmail | None:
    """Email for one notification kind, or None when that kind is not emailed."""
    meta = meta or {}
    if kind == "billing.plan_activated":
        plan = meta.get("plan") or (billing_plans.plan_name(payment.product_code) if payment else "")
        details = [("الخطة", plan)]
        if payment is not None:
            details += [("الدورة", INTERVAL_AR.get(payment.interval or "month", payment.interval or "")),
                        ("المبلغ المدفوع", _dzd(payment.amount_dzd)),
                        ("طريقة الدفع", METHOD_AR.get(payment.payment_method, payment.payment_method)),
                        ("رقم العملية", str(payment.id)[:8].upper())]
        details.append(("صالحة حتى", meta.get("date", "")))
        return _email("تم الدفع وتفعيل خطتك في ORDIUM", "Payment received, plan active",
                      heading=f"شكرًا لك، خطة {plan} مفعّلة",
                      paragraphs=["وصلنا دفعك بنجاح وأصبحت خطتك الجديدة سارية الآن. هذا إيصال العملية:"],
                      button="افتح الفوترة", note="احتفظ بهذه الرسالة كإيصال. سجل كل المدفوعات موجود في لوحة التحكم.",
                      text_lines=[f"تم الدفع وتفعيل خطة {plan}."], details=details)
    if kind == "billing.credits_added":
        orders = _num(meta.get("orders") or (payment.orders_granted if payment else ""))
        details = [("الرصيد المضاف", f"{orders} طلب")]
        if payment is not None:
            details += [("المبلغ المدفوع", _dzd(payment.amount_dzd)),
                        ("طريقة الدفع", METHOD_AR.get(payment.payment_method, payment.payment_method)),
                        ("رقم العملية", str(payment.id)[:8].upper())]
        details.append(("الصلاحية", f"{billing_plans.CREDIT_VALIDITY_DAYS} يومًا من اليوم"))
        return _email("تم الدفع وإضافة رصيد الطلبات", "Payment received, credits added",
                      heading="شكرًا لك، أُضيف الرصيد إلى حسابك",
                      paragraphs=["وصلنا دفعك بنجاح. يُستعمل هذا الرصيد تلقائيًا بعد أن تنفد طلبات خطتك الشهرية."],
                      button="افتح الفوترة", note="احتفظ بهذه الرسالة كإيصال.",
                      text_lines=[f"أُضيف {orders} طلب إلى رصيدك."], details=details)
    if kind == "billing.plan_ending":
        plan, date = meta.get("plan", ""), meta.get("date", "")
        return _email("خطتك في ORDIUM تنتهي قريبًا", "Your plan ends soon",
                      heading=f"خطة {plan} تنتهي في {date}",
                      paragraphs=[f"بعد هذا التاريخ ينتقل حسابك إلى الخطة المجانية ({strong('20 طلبًا في الشهر')} بلا شحن حقيقي). "
                                  "جدّد الآن لتستمر الطلبات في الوصول والتقييم دون توقف."],
                      button="جدّد الخطة", note="التجديد يضيف المدة الجديدة بعد المدة الحالية، فلا تخسر أي يوم.",
                      text_lines=[f"خطة {plan} تنتهي في {date}. جدّد من لوحة التحكم."])
    if kind == "billing.plan_ended":
        plan = meta.get("plan", "")
        return _email("انتهت خطتك في ORDIUM", "Your plan has ended",
                      heading=f"انتهت خطة {plan}",
                      paragraphs=["حسابك الآن على الخطة المجانية: 20 طلبًا في الشهر ولا شحن حقيقي. "
                                  "الطلبات التي تتجاوز الحد تنتظر حتى تجدّد."],
                      button="اختر خطة", note="بياناتك وإعداداتك محفوظة كما هي، ويعود كل شيء فور التجديد.",
                      text_lines=[f"انتهت خطة {plan} وأصبح الحساب على الخطة المجانية."])
    if kind == "usage.quota_warning":
        used, limit = _num(meta.get("used")), _num(meta.get("limit"))
        return _email("اقتربت من حد طلباتك الشهري", "Monthly quota almost used",
                      heading="استعملت معظم طلبات هذا الشهر",
                      paragraphs=[f"استعملت {strong(used)} من {strong(limit)} طلب في هذه الفترة. "
                                  "عند بلوغ الحد تنتظر طلبات متاجرك حتى الترقية أو بداية الفترة القادمة."],
                      button="رقّ الخطة أو أضف رصيدًا", note=f"تبدأ الفترة القادمة في {escape_text(meta.get('period_end', ''))}.",
                      text_lines=[f"استعملت {used} من {limit} طلب هذه الفترة."])
    if kind == "usage.quota_reached":
        limit = _num(meta.get("limit"))
        return _email("بلغت حد طلباتك الشهري", "Monthly quota reached",
                      heading="بلغت حد طلبات هذا الشهر",
                      paragraphs=[f"استعملت كل الطلبات ({strong(limit)}) في هذه الفترة. طلبات متاجرك المربوطة تنتظر وتُقيَّم "
                                  "تلقائيًا بعد الترقية أو إضافة رصيد، أما الطلبات المرسلة مباشرة عبر الـ API فتُرفض حتى ذلك الحين."],
                      button="رقّ الخطة أو أضف رصيدًا", note=f"تبدأ الفترة القادمة في {escape_text(meta.get('period_end', ''))}.",
                      text_lines=[f"بلغت حد {limit} طلب لهذه الفترة."])
    if kind == "usage.credits_low":
        left = _num(meta.get("left"))
        return _email("رصيد طلباتك المسبق يقترب من النفاد", "Prepaid credits running low",
                      heading=f"بقي {left} طلب في رصيدك",
                      paragraphs=["رصيدك المسبق يقترب من النفاد. أضف رصيدًا الآن حتى لا تتوقف الطلبات بعد نفاد حصة الخطة."],
                      button="أضف رصيدًا", note="الرصيد صالح 365 يومًا من تاريخ الشراء.",
                      text_lines=[f"بقي {left} طلب في رصيدك المسبق."])
    if kind == "usage.credits_exhausted":
        return _email("نفد رصيد طلباتك المسبق", "Prepaid credits used up",
                      heading="نفد رصيدك المسبق",
                      paragraphs=["استُعمل آخر طلب في رصيدك. طلبات متاجرك تنتظر حتى تضيف رصيدًا أو تبدأ الفترة القادمة، "
                                  "والطلبات المرسلة مباشرة عبر الـ API تُرفض."],
                      button="أضف رصيدًا", note=f"تبدأ الفترة القادمة في {escape_text(meta.get('period_end', ''))}.",
                      text_lines=["نفد رصيدك المسبق."])
    return None


def escape_text(value) -> str:
    from html import escape
    return escape(str(value or ""))


EMAIL_KINDS = ("billing.plan_activated", "billing.credits_added", "billing.plan_ending", "billing.plan_ended",
               "usage.quota_warning", "usage.quota_reached", "usage.credits_low", "usage.credits_exhausted")


def send(recipient: str, email: RenderedEmail) -> None:
    message = EmailMessage()
    message["Subject"] = email.subject
    message["From"] = settings.email_from
    message["To"] = recipient
    message.set_content(email.text)
    message.add_alternative(email.html, subtype="html")
    message.get_payload()[-1].add_related(LOGO_PNG, maintype="image", subtype="png", cid=f"<{LOGO_CID}>",
                                          filename="ordium.png")
    _deliver(message)


def _deliver(message: EmailMessage) -> None:
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
            smtp.starttls()
            smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailDeliveryError("Unable to deliver email") from exc
