import base64
import html
import io
import uuid
from datetime import date
from pathlib import Path

import qrcode
from weasyprint import HTML

BASE = Path(__file__).parent
ORG = {
    "name": "Gocyn",
    "tagline": "Empowering Learning, Building Future.",
    "logo": BASE / "assets" / "logo.png",
    "signature": None,
    "signer_title": "Authorized Signatory",
    "verify_base": "https://www.gocyn.com/verify",
}


def _data_uri(path: Path) -> str:
    suffix = path.suffix.lower()
    mime = {".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg"}[suffix]
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


def _qr_uri(url: str) -> str:
    image = qrcode.make(url, box_size=10, border=1)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def verification_qr_uri(cert_id: str) -> str:
    verify_url = f"{ORG['verify_base']}?id={cert_id}"
    return _qr_uri(verify_url)

def _format_date(value: date) -> str:
    return f"{value.day} {value.strftime('%B %Y')}"


def make_certificate(name, course, completed_on, out_path, *, started_on=None, description=None, cert_id=None):
    cert_id = str(cert_id or f"CERT-{date.today().year}-{uuid.uuid4().hex[:8].upper()}")
    verify_url = f"{ORG['verify_base']}?id={cert_id}"
    if started_on:
        date_label = "DURATION"
        date_text = f"{_format_date(started_on)} - {_format_date(completed_on)}"
    else:
        date_label = "COMPLETED ON"
        date_text = _format_date(completed_on)

    description = description or (
        f"For successfully completing all required lessons of {course}, "
        "demonstrating dedication and a keen learning attitude."
    )
    signature = f'<img src="{_data_uri(Path(ORG["signature"]))}">' if ORG.get("signature") else ""
    escape = html.escape
    page = (BASE / "template.html").read_text(encoding="utf-8")
    values = {
        "LOGO": _data_uri(ORG["logo"]),
        "ORG_NAME": escape(ORG["name"]),
        "ORG_TAGLINE": escape(ORG["tagline"]),
        "NAME": escape(name),
        "COURSE": escape(course),
        "DESCRIPTION": escape(description),
        "DATE_LABEL": date_label,
        "DATE_TEXT": escape(date_text),
        "SIGNER_TITLE": escape(ORG["signer_title"]),
        "SIGNATURE_IMG": signature,
        "QR": _qr_uri(verify_url),
        "CERT_ID": escape(cert_id),
        "VERIFY_DISPLAY": escape(ORG["verify_base"].replace("https://", "")),
    }
    for key, value in values.items():
        page = page.replace("{{" + key + "}}", value)

    HTML(string=page, base_url=str(BASE)).write_pdf(out_path)
    return {"cert_id": cert_id, "verify_url": verify_url, "qr_code": verification_qr_uri(cert_id)}