import asyncio
import re
import smtplib
from email.message import EmailMessage

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.auth import Citizen, Officer
from app.models.execution import Agent6CitizenPreference, Agent6OfficerProfile
from app.models.grievance import Grievance
from app.models.prediction import Agent5EscalationAlert
from app.agents.executor.exceptions import DeliveryError

STATUS_TEMPLATES = {
    "en": {
        "subject": "Update on your grievance {grievance_id}",
        "body": "Your grievance {grievance_id} is assigned to {department}. Current status: {status}.",
    },
    "hi": {
        "subject": "आपकी शिकायत {grievance_id} के संबंध में अपडेट",
        "body": "आपकी शिकायत {grievance_id} को {department} को सौंपा गया है। वर्तमान स्थिति: {status}।",
    },
    "mr": {
        "subject": "तुमच्या तक्रार {grievance_id} बद्दल अपडेट",
        "body": "तुमची तक्रार {grievance_id} {department} विभागाकडे दिली आहे. सध्याची स्थिती: {status}.",
    },
}

E164_PATTERN = re.compile(r"^\+[1-9][0-9]{7,14}$")


def _language(grievance: Grievance) -> str:
    structured = grievance.structured_json if isinstance(grievance.structured_json, dict) else {}
    value = structured.get("language") or structured.get("selected_language") or "en"
    return value if value in STATUS_TEMPLATES else "en"


def _render(grievance: Grievance) -> tuple[str, str]:
    template = STATUS_TEMPLATES[_language(grievance)]
    values = {
        "grievance_id": grievance.grievance_id,
        "department": grievance.department or "the responsible department",
        "status": grievance.status,
    }
    return template["subject"].format(**values), template["body"].format(**values)


def _recipient_officers(
    db: Session, grievance: Grievance, metadata: dict
) -> list[Officer]:
    target_kind = metadata.get("target_kind")
    if target_kind == "agent5_recipients":
        alert = db.get(Agent5EscalationAlert, metadata.get("alert_id"))
        recipient_ids = alert.recipient_ids_json if alert else []
        if not isinstance(recipient_ids, list):
            return []
        query = db.query(Officer).filter(Officer.id.in_(recipient_ids))
    else:
        query = db.query(Officer).filter(
            Officer.department == grievance.department,
            Officer.role.in_(("supervisor", "admin")),
        )
    officers = query.order_by(Officer.id.asc()).all()
    eligible = []
    for officer in officers:
        profile = db.get(Agent6OfficerProfile, officer.id)
        if profile is None or profile.is_active:
            eligible.append(officer)
    return eligible


def _resolve_email_recipients(
    db: Session, grievance: Grievance, metadata: dict
) -> tuple[list[str], str]:
    if metadata.get("target_kind") in {"department_supervisors", "agent5_recipients"}:
        officers = _recipient_officers(db, grievance, metadata)
        addresses = [officer.email for officer in officers if officer.email]
        references = ",".join(f"officer:{officer.id}" for officer in officers)
        return addresses, references or "no_eligible_officer"
    citizen = db.get(Citizen, grievance.citizen_id)
    if citizen is None or not citizen.email:
        return [], f"citizen:{grievance.citizen_id}"
    return [citizen.email], f"citizen:{citizen.id}"


def _send_smtp(subject: str, body: str, recipients: list[str]) -> None:
    if not (
        settings.SMTP_HOST
        and settings.SMTP_FROM_EMAIL
        and settings.SMTP_PORT
        and settings.SMTP_USERNAME
        and settings.SMTP_PASSWORD
    ):
        raise DeliveryError("SMTP_CONFIGURATION_INCOMPLETE")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.SMTP_FROM_EMAIL
    message["To"] = ", ".join(recipients)
    message.set_content(body)
    password = settings.SMTP_PASSWORD.get_secret_value()
    if settings.SMTP_USE_STARTTLS:
        with smtplib.SMTP(
            settings.SMTP_HOST, settings.SMTP_PORT, timeout=settings.SMTP_TIMEOUT_SECONDS
        ) as client:
            client.starttls()
            client.login(settings.SMTP_USERNAME, password)
            client.send_message(message)
    else:
        with smtplib.SMTP_SSL(
            settings.SMTP_HOST, settings.SMTP_PORT, timeout=settings.SMTP_TIMEOUT_SECONDS
        ) as client:
            client.login(settings.SMTP_USERNAME, password)
            client.send_message(message)


async def deliver_email(
    db: Session, grievance: Grievance, payload: dict, provider: str
) -> dict:
    subject, body = _render(grievance)
    recipients, recipient_reference = _resolve_email_recipients(
        db, grievance, payload.get("metadata", {})
    )
    if not recipients:
        return {
            "status": "SKIPPED_NO_RECIPIENT",
            "recipient_reference": recipient_reference,
            "subject": subject,
            "content": body,
        }
    if provider == "mock":
        return {
            "status": "SIMULATED",
            "recipient_reference": recipient_reference,
            "subject": subject,
            "content": body,
            "result": {"mode": "mock"},
        }
    if provider != "smtp":
        raise DeliveryError("UNSUPPORTED_EMAIL_PROVIDER")
    try:
        await asyncio.to_thread(_send_smtp, subject, body, recipients)
    except DeliveryError:
        raise
    except (OSError, smtplib.SMTPException):
        raise DeliveryError("SMTP_DELIVERY_FAILED", retryable=True) from None
    return {
        "status": "ACCEPTED",
        "recipient_reference": recipient_reference,
        "subject": subject,
        "content": body,
        "result": {"meaning": "Accepted by configured SMTP server; mailbox delivery is not confirmed."},
    }


async def deliver_whatsapp(
    db: Session,
    grievance: Grievance,
    payload: dict,
    provider: str,
    client: httpx.AsyncClient,
) -> dict:
    citizen = db.get(Citizen, grievance.citizen_id)
    preference = db.get(Agent6CitizenPreference, grievance.citizen_id)
    recipient_reference = f"citizen:{grievance.citizen_id}"
    _, body = _render(grievance)
    phone = citizen.phone.strip() if citizen and citizen.phone else ""
    if provider == "mock":
        if not phone or not E164_PATTERN.fullmatch(phone):
            return {
                "status": "SKIPPED_NO_RECIPIENT",
                "recipient_reference": recipient_reference,
                "content": body,
                "result": {"mode": "mock", "reason": "A valid phone number is unavailable."},
            }
        return {
            "status": "SIMULATED",
            "recipient_reference": recipient_reference,
            "content": body,
            "result": {"mode": "mock"},
        }
    if provider != "meta":
        raise DeliveryError("UNSUPPORTED_WHATSAPP_PROVIDER")
    if preference is None or not preference.whatsapp_opt_in:
        return {
            "status": "SKIPPED_NO_OPT_IN",
            "recipient_reference": recipient_reference,
            "content": body,
            "result": {"reason": "Verified WhatsApp opt-in is not recorded."},
        }
    if not phone or not E164_PATTERN.fullmatch(phone):
        return {
            "status": "SKIPPED_NO_RECIPIENT",
            "recipient_reference": recipient_reference,
            "content": body,
            "result": {"reason": "A valid E.164 phone number is unavailable."},
        }
    token = settings.META_WHATSAPP_ACCESS_TOKEN
    phone_number_id = settings.META_WHATSAPP_PHONE_NUMBER_ID
    version = settings.META_GRAPH_API_VERSION
    template_name = settings.META_WHATSAPP_TEMPLATE_NAME
    language = settings.META_WHATSAPP_TEMPLATE_LANGUAGE
    if not (token and phone_number_id and version and template_name):
        raise DeliveryError("META_WHATSAPP_CONFIGURATION_INCOMPLETE")
    if not re.fullmatch(r"v[0-9]+\.[0-9]+", version):
        raise DeliveryError("META_GRAPH_API_VERSION_INVALID")
    values = {
        "messaging_product": "whatsapp",
        "to": phone[1:],
        "type": "template",
        "template": {
            "name": template_name,
            "language": {"code": language},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": grievance.grievance_id},
                        {"type": "text", "text": grievance.department or "the responsible department"},
                        {"type": "text", "text": grievance.status},
                    ],
                }
            ],
        },
    }
    url = (
        f"https://graph.facebook.com/{version}/"
        f"{phone_number_id}/messages"
    )
    try:
        response = await client.post(
            url,
            json=values,
            headers={"Authorization": f"Bearer {token.get_secret_value()}"},
            follow_redirects=False,
        )
    except httpx.TimeoutException:
        raise DeliveryError("META_WHATSAPP_TIMEOUT", retryable=True) from None
    except httpx.HTTPError:
        raise DeliveryError("META_WHATSAPP_CONNECTION_FAILED", retryable=True) from None
    if response.status_code >= 500 or response.status_code in {408, 425, 429}:
        raise DeliveryError(
            "META_WHATSAPP_TRANSIENT_FAILURE",
            retryable=True,
            response_status=response.status_code,
        )
    if response.status_code >= 400:
        raise DeliveryError(
            "META_WHATSAPP_REJECTED",
            response_status=response.status_code,
        )
    try:
        data = response.json()
        message_id = data.get("messages", [{}])[0].get("id")
    except (ValueError, IndexError, AttributeError):
        message_id = None
    return {
        "status": "ACCEPTED",
        "recipient_reference": recipient_reference,
        "content": body,
        "provider_reference": message_id,
        "response_status": response.status_code,
        "result": {"meaning": "Accepted by Meta; delivery confirmation requires a configured callback."},
    }
