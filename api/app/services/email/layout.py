"""Branded HTML layout for ORDIUM merchant emails (copy of control-plane/app/services/email_templates.py layout, plus a details table).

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
    details: list[tuple[str, str]] | None = None,
) -> str:
    """`heading`, `button_label`, `preheader`, `title`, footers are plain text and get escaped.
    `paragraphs` and `note` are markup built by callers with escape()/strong()."""
    safe_link = escape(link, quote=True)
    body = "".join(
        f'<p style="margin:0 0 24px 0;font-size:16px;line-height:1.8;color:{_MUTED};">{p}</p>' for p in paragraphs
    )
    rows = "".join(
        f'<tr><td style="padding:10px 16px;font-size:14px;color:{_SUBTLE};border-bottom:1px solid {_BORDER};">{escape(label)}</td>'
        f'<td style="padding:10px 16px;font-size:14px;font-weight:700;color:{_TEXT};text-align:left;border-bottom:1px solid {_BORDER};" dir="auto">{escape(value)}</td></tr>'
        for label, value in (details or [])
    )
    if rows:
        body += (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
                 f'style="background:{_RAISED};border-radius:10px;margin:0 0 24px 0;font-family:{_FONT};">{rows}</table>')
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


