"""Branded HTML layout for ORDIUM transactional emails.

Arabic first (RTL), with a short French/English line in the footer. Table-based
and inline-styled so it renders in Gmail, Outlook and mobile mail apps. Colours
are the logo palette only (cyan on navy), matching web/src/index.css tokens.
Every caller-supplied value is HTML-escaped here.
"""
from html import escape

LOGO_CID = "ordium-logo"

_FONT = "'IBM Plex Sans Arabic','Segoe UI',Tahoma,Arial,sans-serif"
_CANVAS = "#080b12"
_SURFACE = "#0e1420"
_RAISED = "#131d2c"
_BORDER = "#1b2738"
_TEXT = "#f4f7fb"
_MUTED = "#a5b1c3"
_SUBTLE = "#8291a7"
_FOOT = "#6b7a90"
_ACCENT = "#22d3ee"
_SIGNAL = "#52d9e8"
_FILL = "#0e7490"


def strong(value: str) -> str:
    """Highlighted inline value (already-trusted markup is not accepted: value is escaped)."""
    return f'<strong style="color:{_TEXT};">{escape(value)}</strong>'


def render_email(
    *,
    title: str,
    preheader: str,
    heading: str,
    paragraphs: list[str],
    button_label: str,
    link: str,
    note: str,
    footer_ar: str,
    footer_intl: str,
) -> str:
    """`heading`, `button_label`, `preheader`, `title`, footers are plain text and get escaped.
    `paragraphs` and `note` are markup built by callers with escape()/strong()."""
    safe_link = escape(link, quote=True)
    body = "".join(
        f'<p style="margin:0 0 24px 0;font-size:16px;line-height:1.8;color:{_MUTED};">{p}</p>' for p in paragraphs
    )
    return f"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<meta name="supported-color-schemes" content="dark">
<title>{escape(title)}</title>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Arabic:wght@400;700&display=swap" rel="stylesheet">
<style>
  body{{margin:0;padding:0;background:{_CANVAS};}}
  a{{color:{_SIGNAL};}}
  @media (max-width:600px){{
    .card{{width:100% !important;border-radius:0 !important;}}
    .pad{{padding-left:24px !important;padding-right:24px !important;}}
    .h1{{font-size:22px !important;}}
  }}
</style>
</head>
<body style="margin:0;padding:0;background:{_CANVAS};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{escape(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{_CANVAS};">
<tr><td align="center" style="padding:40px 12px;">
  <table role="presentation" class="card" width="560" cellpadding="0" cellspacing="0" border="0" style="width:560px;max-width:560px;background:{_SURFACE};border:1px solid {_BORDER};border-radius:16px;">
    <tr><td class="pad" style="padding:28px 40px 0 40px;" dir="ltr" align="right">
      <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
        <td style="font-family:{_FONT};font-size:15px;font-weight:700;letter-spacing:3px;color:{_TEXT};padding-right:10px;">ORDIUM</td>
        <td><img src="cid:{LOGO_CID}" width="32" height="32" alt="ORDIUM" style="display:block;border:0;"></td>
      </tr></table>
    </td></tr>
    <tr><td class="pad" style="padding:24px 40px 0 40px;" align="right"><div style="height:2px;width:48px;background:{_ACCENT};border-radius:2px;font-size:0;line-height:0;">&nbsp;</div></td></tr>
    <tr><td class="pad" style="padding:20px 40px 8px 40px;font-family:{_FONT};color:{_TEXT};text-align:right;">
      <h1 class="h1" style="margin:0 0 14px 0;font-size:24px;line-height:1.4;font-weight:700;color:{_TEXT};">{escape(heading)}</h1>
      {body}
      <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
        <td style="background:{_FILL};border-radius:10px;">
          <a href="{safe_link}" style="display:inline-block;padding:14px 32px;font-family:{_FONT};font-size:16px;font-weight:700;color:#ffffff;text-decoration:none;">{escape(button_label)}</a>
        </td>
      </tr></table>
      <p style="margin:24px 0 0 0;font-size:14px;line-height:1.8;color:{_SUBTLE};">{note}</p>
    </td></tr>
    <tr><td class="pad" style="padding:20px 40px 0 40px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{_RAISED};border-radius:10px;"><tr>
        <td style="padding:14px 16px;font-family:{_FONT};font-size:13px;line-height:1.7;color:{_SUBTLE};text-align:right;">
          الزر لا يعمل؟ انسخ هذا الرابط في المتصفح:<br>
          <a href="{safe_link}" dir="ltr" style="color:{_SIGNAL};word-break:break-all;">{safe_link}</a>
        </td>
      </tr></table>
    </td></tr>
    <tr><td class="pad" style="padding:28px 40px 32px 40px;font-family:{_FONT};font-size:12px;line-height:1.8;color:{_FOOT};text-align:right;">
      <div style="height:1px;background:{_BORDER};margin-bottom:20px;font-size:0;line-height:0;">&nbsp;</div>
      {escape(footer_ar)}<br>
      <span dir="ltr">{escape(footer_intl)}</span><br><br>
      ORDIUM — تأكيد الطلبات والشحن للتجارة الإلكترونية في الجزائر
    </td></tr>
  </table>
</td></tr>
</table>
</body>
</html>
"""


def verification_email_html(*, first_name: str, link: str) -> str:
    return render_email(
        title="فعّل حسابك في ORDIUM",
        preheader="رابط التفعيل صالح 30 دقيقة.",
        heading=f"مرحبًا {first_name}، فعّل حسابك",
        paragraphs=[
            "شكرًا لتسجيلك في ORDIUM. خطوة واحدة بقيت: أكّد بريدك الإلكتروني لتبدأ بتأكيد الطلبات وشحنها من لوحة واحدة."
        ],
        button_label="فعّل الحساب",
        link=link,
        note=f"الرابط صالح {strong('30 دقيقة')}. إذا انتهت صلاحيته فاطلب رابطًا جديدًا من صفحة تسجيل الدخول.",
        footer_ar="إذا لم تنشئ هذا الحساب فتجاهل هذه الرسالة.",
        footer_intl="Vous n'avez pas créé ce compte ? Ignorez ce message. · Didn't sign up? Ignore this email.",
    )


def team_invitation_email_html(*, organization_name: str, inviter_name: str, link: str, expires_days: int) -> str:
    return render_email(
        title=f"دعوة للانضمام إلى فريق {organization_name}",
        preheader=f"دعاك {inviter_name} للانضمام إلى فريق {organization_name} على ORDIUM.",
        heading=f"انضم إلى فريق {organization_name}",
        paragraphs=[
            f"دعاك {strong(inviter_name)} للانضمام إلى فريق {strong(organization_name)} على ORDIUM لمتابعة الطلبات وتأكيدها."
        ],
        button_label="اقبل الدعوة وأنشئ حسابك",
        link=link,
        note=f"الدعوة صالحة {strong(f'{expires_days} أيام')}. بعدها يجب أن يرسل لك صاحب الفريق دعوة جديدة.",
        footer_ar="إذا لم تكن تتوقع هذه الدعوة فتجاهل هذه الرسالة.",
        footer_intl="Vous n'attendiez pas cette invitation ? Ignorez ce message. · "
        "Not expecting this invitation? Ignore this email.",
    )


def password_reset_email_html(*, first_name: str, link: str, minutes: int) -> str:
    return render_email(
        title="إعادة تعيين كلمة المرور في ORDIUM",
        preheader=f"رابط إعادة التعيين صالح {minutes} دقيقة.",
        heading=f"مرحبًا {first_name}، أعد تعيين كلمة المرور",
        paragraphs=[
            "وصلنا طلب لإعادة تعيين كلمة مرور حسابك في ORDIUM. اختر كلمة مرور جديدة من الزر أدناه.",
            "بعد التغيير نُخرج حسابك من كل الأجهزة، وتدخل من جديد بكلمة المرور الجديدة.",
        ],
        button_label="اختر كلمة مرور جديدة",
        link=link,
        note=f"الرابط صالح {strong(f'{minutes} دقيقة')} ويعمل مرة واحدة فقط.",
        footer_ar="إذا لم تطلب ذلك فتجاهل هذه الرسالة، وستبقى كلمة مرورك كما هي.",
        footer_intl="Vous n'avez rien demandé ? Ignorez ce message. · Didn't ask for this? Ignore this email.",
    )


def password_changed_email_html(*, first_name: str, link: str, when: str) -> str:
    return render_email(
        title="تغيّرت كلمة مرور حسابك في ORDIUM",
        preheader="تنبيه أمني: تغيّرت كلمة مرور حسابك.",
        heading=f"مرحبًا {first_name}، تغيّرت كلمة المرور",
        paragraphs=[
            f"تغيّرت كلمة مرور حسابك في ORDIUM يوم {strong(when)} (بتوقيت الجزائر)، وأُخرج حسابك من الأجهزة الأخرى.",
            "إذا كنت أنت من غيّرها فلا تحتاج إلى أي شيء.",
        ],
        button_label="لم تكن أنت؟ أمّن حسابك",
        link=link,
        note="إذا لم تغيّرها أنت فاختر كلمة مرور جديدة فورًا من الزر أعلاه، ثم راجع الجلسات المفتوحة في إعدادات الحساب.",
        footer_ar="رسالة أمنية تلقائية، تصلك عند كل تغيير لكلمة المرور.",
        footer_intl="Security notice: your ORDIUM password was changed. · Avis de sécurité : votre mot de passe ORDIUM a été modifié.",
    )


def google_linked_email_html(*, first_name: str, link: str) -> str:
    return render_email(
        title="رُبط حساب Google بحسابك في ORDIUM",
        preheader="تنبيه أمني: صار بإمكانك الدخول إلى ORDIUM بحساب Google.",
        heading=f"مرحبًا {first_name}، رُبط حساب Google بحسابك",
        paragraphs=[
            "دخل أحدهم إلى حسابك في ORDIUM بحساب Google يحمل بريدك نفسه، فربطناه بحسابك. من الآن يمكن الدخول بالزر «المتابعة بحساب Google».",
            "إذا كنت أنت فلا تحتاج إلى أي شيء.",
        ],
        button_label="لم تكن أنت؟ أمّن حسابك",
        link=link,
        note="إذا لم تكن أنت فغيّر كلمة المرور فورًا، ثم أغلق الجلسات الأخرى من إعدادات الحساب، وأمّن حساب Google الذي يحمل بريدك.",
        footer_ar="رسالة أمنية تلقائية، تصلك عند ربط حساب Google بحسابك.",
        footer_intl="Security notice: a Google account was linked to your ORDIUM account. · Avis de sécurité : un compte Google a été lié à votre compte ORDIUM.",
    )
