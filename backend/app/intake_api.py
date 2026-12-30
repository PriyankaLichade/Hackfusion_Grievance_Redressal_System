from copy import deepcopy
from datetime import datetime, timedelta
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.exc import IntegrityError

from app.agents.intake.agent import ConversationalIntakeAgent
from app.agents.case_memory.service import CaseMemoryService
from app.agents.decision_engine import evaluate_grievance
from app.agents.incident_detection.service import Agent4Service
from app.auth import citizen_identity, get_db
from app.models.grievance import AgentDecision, Attachment, Grievance, IntakeSession


router = APIRouter(prefix="/intake", tags=["intake"])
LOGGER = logging.getLogger(__name__)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
UPLOAD_ROOT = Path(os.getenv("UPLOAD_ROOT", str(BACKEND_ROOT / "uploads")))
MAX_FILE_SIZE = 25 * 1024 * 1024
MAX_TOTAL_SIZE = 100 * 1024 * 1024
ALLOWED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif",
    ".mp3", ".wav", ".ogg", ".m4a", ".webm",
    ".mp4", ".mov",
}
ALLOWED_MIME = {
    "image/jpeg", "image/png", "image/webp", "image/gif",
    "audio/mpeg", "audio/wav", "audio/x-wav", "audio/ogg", "audio/mp4", "audio/webm",
    "video/mp4", "video/webm", "video/quicktime",
}


class SessionStart(BaseModel):
    language: str = "en"


class MessageInput(BaseModel):
    message: str


class EditInput(BaseModel):
    updates: dict[str, Any]


class LanguageInput(BaseModel):
    language: str


def _agent(version: str = "V4") -> ConversationalIntakeAgent:
    return ConversationalIntakeAgent(version)


def _state(session: IntakeSession) -> dict:
    return session.state_json or {}


def _save(db: Session, session: IntakeSession, state: dict, phase: str | None = None) -> dict:
    session.state_json = deepcopy(state)
    flag_modified(session, "state_json")
    if phase:
        session.phase = phase
    session.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(session)
    return state


def _response(session: IntakeSession, state: dict, reply: str) -> dict:
    if session.language == "hi":
        reply = reply.replace("Please choose the exact issue:", "कृपया सही समस्या चुनें:")
        reply = reply.replace("Which issue best matches your complaint?", "आपकी शिकायत किस समस्या से सबसे अधिक मेल खाती है?")
        reply = reply.replace("All required information has been collected. Please review the summary and confirm.", "सभी आवश्यक जानकारी मिल गई है। कृपया सारांश देखें और पुष्टि करें।")
        reply = reply.replace("Please review the complaint summary and confirm it.", "कृपया शिकायत सारांश देखें और पुष्टि करें।")
        reply = reply.replace("Please explicitly confirm with 'Yes' or use the Confirm button.", "कृपया 'Yes' लिखकर पुष्टि करें या Confirm बटन का उपयोग करें।")
        reply = reply.replace("Confirmed. Submit the grievance now.", "पुष्टि हो गई। अब शिकायत जमा करें।")
        reply = reply.replace("Please provide a nearest landmark, such as a market, school or hospital.", "कृपया नज़दीक का सार्वजनिक स्थल बताएं, जैसे बाजार, स्कूल या अस्पताल।")
        reply = reply.replace("Please answer Yes or No.", "कृपया हाँ या नहीं में उत्तर दें।")
        reply = reply.replace("Please provide a whole number.", "कृपया पूर्ण संख्या दें।")
    elif session.language == "mr":
        reply = reply.replace("Please choose the exact issue:", "कृपया योग्य समस्या निवडा:")
        reply = reply.replace("Which issue best matches your complaint?", "तुमच्या तक्रारीशी कोणती समस्या सर्वाधिक जुळते?")
        reply = reply.replace("All required information has been collected. Please review the summary and confirm.", "सर्व आवश्यक माहिती मिळाली आहे. कृपया सारांश पाहून पुष्टी करा.")
        reply = reply.replace("Please review the complaint summary and confirm it.", "कृपया तक्रार सारांश पाहून पुष्टी करा.")
        reply = reply.replace("Please explicitly confirm with 'Yes' or use the Confirm button.", "कृपया 'Yes' लिहून पुष्टी करा किंवा Confirm बटण वापरा.")
        reply = reply.replace("Confirmed. Submit the grievance now.", "पुष्टी झाली. आता तक्रार सादर करा.")
        reply = reply.replace("Please provide a nearest landmark, such as a market, school or hospital.", "कृपया जवळचे सार्वजनिक स्थान सांगा, जसे बाजार, शाळा किंवा रुग्णालय.")
        reply = reply.replace("Please answer Yes or No.", "कृपया होय किंवा नाही उत्तर द्या.")
        reply = reply.replace("Please provide a whole number.", "कृपया पूर्ण संख्या द्या.")
    return {
        "session_id": session.id,
        "reply": reply,
        "phase": session.phase,
        "state": state,
        "intake_result": state.get("intake_result", {}),
        "extracted": state.get("extracted", {}),
        "missing_fields": state.get("missing_fields", []),
        "follow_up_questions": state.get("follow_up_questions", []),
        "summary": state.get("summary", ""),
        "confirmation_required": session.phase == "summary",
        "citizen_confirmation_status": state.get("citizen_confirmation_status", "pending"),
        "handoff_status": state.get("handoff_status", "not_ready"),
        "grievance_id": state.get("grievance_id"),
        "attachments": state.get("attachments", []),
        "conversation": state.get("conversation", []),
    }


def _category_options(agent: ConversationalIntakeAgent, broad: str | None = None) -> list[dict]:
    categories = agent.categories
    if broad:
        categories = [c for c in categories if c["category"].lower() == broad.lower()]
    return [
        {"category_id": c["category_id"], "category": c["category"], "subcategory": c["subcategory"]}
        for c in categories[:30]
    ]


def _parse_category(agent: ConversationalIntakeAgent, text: str) -> str | None:
    value = text.strip().lower()
    ambiguous = {
        "water issue", "water problem", "water complaint",
        "पानी समस्या", "पाणी समस्या",
    }
    if value in ambiguous:
        return "Water Supply"
    generic = {"water", "पानी", "पाणी", "road", "सड़क", "रस्ता", "safety", "सुरक्षा"}
    if value in generic:
        broad = {
            "water": "Water Supply", "पानी": "Water Supply", "पाणी": "Water Supply",
            "road": "Roads and Infrastructure", "सड़क": "Roads and Infrastructure", "रस्ता": "Roads and Infrastructure",
            "safety": "Public Safety", "सुरक्षा": "Public Safety",
        }
        return broad[value]
    if value in {"water supply problem", "water supply disruption", "no water", "no water coming", "water not coming", "irregular water"}:
        return "C004"
    for category in agent.categories:
        if value == category["category_id"].lower():
            return category["category_id"]
        if value == category["category"].lower():
            return category["category"]
        if value in category["subcategory"].lower() or category["subcategory"].lower() in value:
            return category["category_id"]
    stopwords = {"a", "an", "the", "in", "on", "at", "to", "for", "of", "i", "have", "has", "been", "is", "are", "my", "our", "there", "district", "taluka"}
    tokenized = set(re.findall(r"[a-z0-9]+|[\u0900-\u097f]+", value)) - stopwords
    scored = []
    for category in agent.categories:
        category_tokens = set(re.findall(r"[a-z0-9]+|[\u0900-\u097f]+", category["category"].lower())) - stopwords
        subcategory_tokens = set(re.findall(r"[a-z0-9]+|[\u0900-\u097f]+", category["subcategory"].lower())) - stopwords
        score = len(tokenized & category_tokens) + len(tokenized & subcategory_tokens) * 3
        if "no water" in value and "water supply" in category["subcategory"].lower():
            score += 10
        if category["subcategory"].lower() in value:
            score += 5
        scored.append((score, category["category_id"]))
    scored.sort(reverse=True)
    if scored and scored[0][0] >= 1:
        return scored[0][1]
    broad = {
        "road": "Roads and Infrastructure", "pothole": "C001",
        "water": "Water Supply", "पानी": "Water Supply", "पाणी": "Water Supply", "सड़क": "Roads and Infrastructure", "रस्ता": "Roads and Infrastructure",
        "sanitation": "Sanitation and Waste", "waste": "Sanitation and Waste", "कचरा": "Sanitation and Waste", "स्वच्छता": "Sanitation and Waste",
        "drain": "Drainage and Flooding", "flood": "Drainage and Flooding", "नाला": "Drainage and Flooding",
        "light": "Street Lighting and Electricity", "electric": "Street Lighting and Electricity", "बिजली": "Street Lighting and Electricity", "दिवा": "Street Lighting and Electricity",
        "health": "Public Health Services", "आरोग्य": "Public Health Services",
        "education": "Education", "शिक्षण": "Education",
        "transport": "Transport", "बस": "Transport",
        "safety": "Public Safety", "सुरक्षा": "Public Safety",
    }
    for keyword, category in broad.items():
        if keyword in value:
            return category
    return None


def _extract(text: str, language: str, existing: dict | None = None, location_response: bool = False) -> dict:
    result = deepcopy(existing or {})
    lower = text.lower()
    urgency = list(result.get("urgency_indicators", []))
    for word in ["danger", "hazard", "fire", "accident", "blocked", "immediate", "खतरा", "धोका", "ज्वलन", "अडक", "धोकादायक"]:
        if word in lower:
            if word not in urgency:
                urgency.append(word)
    location = result.get("location_details", {})
    comma_parts = [part.strip() for part in text.split(",") if part.strip()]
    if len(comma_parts) >= 3:
        for part in comma_parts:
            if re.search(r"\b(road|rd|street|st|lane|marg)\b", part.lower()):
                location["street"] = part.title()
            elif re.search(r"\b(district)\b", part.lower()):
                location["district"] = re.sub(r"\s+district$", "", part.lower()).title()
            elif re.search(r"\b(taluka)\b", part.lower()):
                location["taluka"] = re.sub(r"\s+taluka$", "", part.lower()).title()
            elif "area" not in location:
                location["area"] = part.title()
    elif len(comma_parts) == 2:
        first, second = comma_parts
        if re.search(r"\b(road|rd|street|st|lane|marg)\b", first.lower()):
            location["street"] = first.title()
            location["area"] = second.title()
        elif re.search(r"\b(district)\b", second.lower()):
            location["area"] = first.title()
            location["district"] = re.sub(r"\s+district$", "", second.lower()).title()
        elif re.search(r"\b(taluka)\b", second.lower()):
            location["area"] = first.title()
            location["taluka"] = re.sub(r"\s+taluka$", "", second.lower()).title()
        else:
            location["area"] = first.title()
            location["district"] = second.title()
    comma_location = re.search(r"^\s*([a-z0-9 .'-]+?)\s*,\s*([a-z0-9 .'-]+?)\s*$", text.lower())
    if comma_location and not re.search(r"\b(road|street|lane|marg|district|taluka)\b", comma_location.group(1)):
        location["area"] = comma_location.group(1).strip().title()
        location["district"] = comma_location.group(2).strip().title()
    district = re.search(r"([a-z0-9 .'-]+?)\s+district", lower)
    if district:
        location["district"] = district.group(1).strip().title()
    taluka = re.search(r"([a-z0-9 .'-]+?)\s+taluka", lower)
    if taluka:
        location["taluka"] = taluka.group(1).strip().title()
    area = re.search(r"(?:in|area|locality)\s+([a-z0-9 .'-]+?)(?=\s*,|\s+(?:district|taluka)|$)", lower)
    if area and not re.search(r"\b(district|taluka)\b", area.group(1)):
        location["area"] = area.group(1).strip().title()
    street = re.search(r"(?:on|street)\s+([a-z0-9 .'-]+?(?:road|rd|street|st|lane|marg))", lower)
    if street:
        location["street"] = street.group(1).strip().title()
    landmark = re.search(r"(?:near|beside|opposite|next to|landmark)\s+([a-z0-9 .'-]+?)(?=,|$)", lower)
    if landmark:
        location["landmark"] = landmark.group(1).strip().title()
    if location_response and not location and re.fullmatch(r"[a-z .'-]+", lower):
        words = lower.split()
        complaint_words = {"water", "supply", "problem", "issue", "leak", "leakage", "pothole", "garbage", "waste", "light", "drain", "road", "street"}
        if len(words) == 1:
            location["district"] = lower.title()
        elif len(words) >= 2 and not set(words) & complaint_words:
            location["area"] = lower.title()
        elif len(words) >= 2 and re.search(r"\b(road|rd|street|st|lane|marg)\b", lower):
            location["street"] = lower.title()
    duration = re.search(r"(?:for\s+(?:the\s+)?last|last|past|for|पिछले|मागील)?\s*(\d+)\s*(?:days?|दिन|दिवस)", lower)
    if duration:
        result["duration_days"] = int(duration.group(1))
        result["problem_duration"] = f"{duration.group(1)} days"
    result["complaint_description"] = text
    result["language"] = language
    result["location_details"] = location
    result["location"] = location.get("area") or location.get("street") or location.get("landmark") or ""
    result["urgency_indicators"] = urgency
    return result


def _extract_answers(text: str, existing: dict | None = None) -> dict:
    answers = deepcopy(existing or {})
    lower = text.lower()
    days = re.search(r"(?:for\s+(?:the\s+)?last|last|past|for|पिछले|मागील)?\s*(\d+)\s*(?:days?|दिन|दिवस)", lower)
    if days:
        answers["days_seen"] = int(days.group(1))
    landmark = re.search(r"(?:near|beside|opposite|next to|landmark)\s+([a-z0-9 .'-]+?)(?=,|$)", lower)
    if landmark:
        answers["landmark"] = landmark.group(1).strip().title()
    if re.search(r"\b(blocked|closed|no access|road blocked|access blocked)\b", lower):
        answers["access_blocked"] = True
    if re.search(r"\b(open|clear|access available)\b", lower):
        answers["access_blocked"] = False
    if re.search(r"\b(before|previously|again|recurring|पहले|आधी)\b", lower):
        answers["recurring"] = True
    sites = re.search(r"(\d+)\s*(?:sites?|places?|स्थान|ठिकाणे)", lower)
    if sites:
        answers["affected_sites"] = int(sites.group(1))
    if re.search(r"\b(no water|no supply|no water coming|water not coming|street)\b", lower):
        answers["impact"] = "street"
    elif re.search(r"\b(area|locality|neighbourhood)\b", lower):
        answers["impact"] = "area"
    elif re.search(r"\bdistrict\b", lower):
        answers["impact"] = "district"
    if re.search(r"\bmorning\b", lower):
        answers["time_band"] = "morning"
    elif re.search(r"\bafternoon\b", lower):
        answers["time_band"] = "afternoon"
    elif re.search(r"\bnight\b", lower):
        answers["time_band"] = "night"
    if re.search(r"\bsms\b", lower):
        answers["channel"] = "sms"
    elif re.search(r"\bemail\b", lower):
        answers["channel"] = "email"
    elif re.search(r"\bportal\b", lower):
        answers["channel"] = "portal"
    return answers


def _localize_question(question: dict, language: str) -> dict:
    prompts = {
        "hi": {
            "landmark": "सबसे नज़दीक सार्वजनिक स्थल क्या है?",
            "affected_sites": "कितने स्थान प्रभावित हैं?",
            "recurring": "क्या यह पहले भी हुआ है?",
            "impact": "समस्या कितनी व्यापक है? single/street/area/district",
            "time_band": "यह कब हुआ? morning/afternoon/night",
            "access_blocked": "क्या रास्ता बंद है?",
            "days_seen": "यह कितने दिनों से है?",
            "channel": "उत्तर का पसंदीदा माध्यम? portal/sms/email",
        },
        "mr": {
            "landmark": "जवळचे सार्वजनिक स्थान कोणते?",
            "affected_sites": "किती ठिकाणे प्रभावित आहेत?",
            "recurring": "हे आधीही झाले आहे का?",
            "impact": "समस्या किती व्यापक आहे? single/street/area/district",
            "time_band": "हे कधी झाले? morning/afternoon/night",
            "access_blocked": "रस्ता बंद आहे का?",
            "days_seen": "हे किती दिवसांपासून आहे?",
            "channel": "उत्तरासाठी पसंतीचा मार्ग? portal/sms/email",
        },
    }
    localized = deepcopy(question)
    if language in prompts:
        localized["question"] = prompts[language].get(question["field_id"], question["question"])
    return localized


def _location_question(language: str) -> str:
    if language == "hi":
        return "यह समस्या कहाँ हुई? कृपया सड़क, क्षेत्र, जिला या तालुका और नज़दीकी स्थल बताएं."
    if language == "mr":
        return "ही समस्या कुठे झाली? कृपया रस्ता, परिसर, जिल्हा किंवा तालुका आणि जवळचे स्थान सांगा."
    return "Where did this happen? Please provide the street, area, district or taluka, and a nearby landmark."


def _process(session: IntakeSession, db: Session, message: str) -> tuple[dict, str]:
    state = _state(session)
    agent = _agent(state.get("policy_version", "V4"))
    text = message.strip()
    phase = session.phase

    if phase == "understanding":
        extracted = _extract(text, session.language)
        llm = agent.extract_with_llm(text, session.language)
        if llm and llm.get("confidence", 0) >= 0.6:
            extracted["location_details"].update(llm.get("location_details", {}))
            if llm.get("duration_days") is not None:
                extracted["duration_days"] = llm["duration_days"]
            if llm.get("problem_duration"):
                extracted["problem_duration"] = llm["problem_duration"]
            extracted["urgency_indicators"] = list(set(extracted["urgency_indicators"] + llm.get("urgency_indicators", [])))
        state["original_complaint"] = text
        state["extracted"] = extracted
        category = llm.get("category_id") if llm and llm.get("confidence", 0) >= 0.6 and llm.get("category_id") in {c["category_id"] for c in agent.categories} else _parse_category(agent, text)
        category_ids = {c["category_id"] for c in agent.categories}
        if category and category in category_ids:
            state["category_id"] = category
            row = agent.get_category(category)
            state["extracted"]["category"] = row["category"]
            state["extracted"]["subcategory"] = row["subcategory"]
            state["follow_up_questions"] = [_localize_question(q, session.language) for q in agent.get_follow_up_questions(category)]
            extracted_answers = _extract_answers(text)
            if llm and llm.get("confidence", 0) >= 0.6:
                extracted_answers.update(llm.get("answers", {}))
                if llm.get("impact"):
                    extracted_answers["impact"] = llm["impact"]
            state["answers"] = extracted_answers
            state["extracted"]["answers"] = extracted_answers
            state["missing_fields"] = [q["field_id"] for q in state["follow_up_questions"] if q["field_id"] not in extracted_answers]
            state["intake_result"] = {"category_identified": True, "category_id": category}
            state["clarification_required"] = False
            _save(db, session, state, "collecting")
            if not state["extracted"].get("location_details"):
                _save(db, session, state, "location_collection")
                return state, _location_question(session.language)
            missing_questions = [q for q in state["follow_up_questions"] if q["field_id"] in state["missing_fields"]]
            return state, missing_questions[0]["question"] if missing_questions else "All required information is available. Please review the summary."
        if category:
            state["broad_category"] = category
            state["clarification_required"] = True
            state["category_options"] = _category_options(agent, category)
            state["intake_result"] = {"category_identified": False, "broad_category": category}
            _save(db, session, state, "category_clarification")
            options = ", ".join(f"{o['category_id']} {o['subcategory']}" for o in state["category_options"])
            return state, f"Please choose the exact issue: {options}"
        state["clarification_required"] = True
        state["category_options"] = _category_options(agent)
        state["intake_result"] = {"category_identified": False}
        _save(db, session, state, "category_clarification")
        return state, "Which issue best matches your complaint? " + ", ".join(f"{o['category_id']} {o['subcategory']}" for o in state["category_options"])

    if phase == "category_clarification":
        category = _parse_category(agent, text)
        if not category:
            category = text.strip().upper()
        if category not in {c["category_id"] for c in agent.categories}:
            return state, "Please choose a valid category ID or describe the issue more clearly."
        state["category_id"] = category
        row = agent.get_category(category)
        state["extracted"]["category"] = row["category"]
        state["extracted"]["subcategory"] = row["subcategory"]
        state["follow_up_questions"] = [_localize_question(q, session.language) for q in agent.get_follow_up_questions(category)]
        extracted_answers = _extract_answers(state.get("original_complaint", ""))
        state["answers"] = extracted_answers
        state["extracted"]["answers"] = extracted_answers
        state["missing_fields"] = [q["field_id"] for q in state["follow_up_questions"] if q["field_id"] not in extracted_answers]
        state["intake_result"] = {"category_identified": True, "category_id": category}
        state["clarification_required"] = False
        _save(db, session, state, "collecting")
        if not state["extracted"].get("location_details"):
            _save(db, session, state, "location_collection")
            return state, _location_question(session.language)
        missing_questions = [q for q in state["follow_up_questions"] if q["field_id"] in state["missing_fields"]]
        return state, missing_questions[0]["question"] if missing_questions else "All required information is available. Please review the summary."

    if phase == "location_collection":
        extracted = _extract(text, session.language, state.get("extracted", {}), location_response=True)
        state["extracted"] = extracted
        if not extracted.get("location_details"):
            _save(db, session, state, "location_collection")
            return state, _location_question(session.language)
        state["extracted"]["location"] = extracted.get("location", "")
        answers = state.get("answers", {})
        questions = state.get("follow_up_questions", [])
        missing = [q["field_id"] for q in questions if q["field_id"] not in answers]
        state["missing_fields"] = missing
        _save(db, session, state, "collecting")
        missing_questions = [q for q in questions if q["field_id"] in missing]
        if missing_questions:
            return state, missing_questions[0]["question"]
        draft = agent.create_draft(state["original_complaint"], session.language, state["category_id"], extracted.get("location", ""), answers, extracted)
        state["summary"] = draft
        state["citizen_confirmation_status"] = "pending"
        _save(db, session, state, "summary")
        return state, "Please review the complaint summary and confirm it."

    if phase == "collecting":
        answers = state.get("answers", {})
        questions = state.get("follow_up_questions", [])
        answers_before = deepcopy(answers)
        current_before = next((q for q in questions if q["field_id"] not in answers_before), None)
        extracted = _extract(text, session.language, state.get("extracted", {}))
        state["extracted"] = extracted
        answers = _extract_answers(text, answers)
        state["answers"] = answers
        state["extracted"]["answers"] = answers
        consumed_field = (
            current_before["field_id"]
            if current_before
            and current_before["field_id"] not in answers_before
            and current_before["field_id"] in answers
            else None
        )
        pending = state.get("pending_clarification")
        if pending == "impact_medium":
            normalized = text.strip().lower()
            if "," in text and state["extracted"].get("location_details", {}).get("area"):
                state["pending_clarification"] = "impact_location"
                _save(db, session, state, "collecting")
                return state, "I saved your location. For impact, choose exactly one: single, street, area or district."
            if normalized in {"yes", "y", "area", "हाँ", "हां", "होय"}:
                answers["impact"] = "area"
                state["answers"] = answers
                state.pop("pending_clarification", None)
            elif normalized in {"single", "street", "district"}:
                answers["impact"] = normalized
                state["answers"] = answers
                state.pop("pending_clarification", None)
            else:
                return state, "Please reply Yes if medium means an area, or choose single, street or district."
        elif pending == "impact_location":
            normalized = text.strip().lower()
            if normalized in {"single", "street", "area", "district"}:
                answers["impact"] = normalized
                state["answers"] = answers
                state.pop("pending_clarification", None)
            else:
                return state, "Please choose exactly one: single, street, area or district."
        elif pending == "landmark_location":
            if "," in text or state["extracted"].get("location_details", {}).get("area") == text.strip().title():
                return state, "Please provide a nearest public landmark, not the area or district."
            parsed, error = agent.parse_answer(next(f for f in agent.fields if f["field_id"] == "landmark"), text)
            if error:
                return state, error
            answers["landmark"] = parsed
            state["answers"] = answers
            state.pop("pending_clarification", None)
        current = next((q for q in questions if q["field_id"] not in answers), None)
        if consumed_field:
            remaining = [q for q in questions if q["field_id"] not in answers]
            state["missing_fields"] = [q["field_id"] for q in remaining]
            if remaining:
                _save(db, session, state, "collecting")
                return state, remaining[0]["question"]
            draft = agent.create_draft(state["original_complaint"], session.language, state["category_id"], state["extracted"].get("location", ""), answers, state["extracted"])
            state["summary"] = draft
            state["citizen_confirmation_status"] = "pending"
            _save(db, session, state, "summary")
            return state, "All required information has been collected. Please review the summary and confirm."
        if current is None:
            draft = agent.create_draft(state["original_complaint"], session.language, state["category_id"], state["extracted"].get("location", ""), answers, state["extracted"])
            state["summary"] = draft
            state["citizen_confirmation_status"] = "pending"
            _save(db, session, state, "summary")
            return state, "Please review the complaint summary and confirm it."
        definition = next(f for f in agent.fields if f["field_id"] == current["field_id"])
        if current["field_id"] not in answers:
            if current["field_id"] == "impact" and text.strip().lower() == "medium":
                state["pending_clarification"] = "impact_medium"
                _save(db, session, state, "collecting")
                return state, "You said medium. Did you mean an area-wide impact? Reply Yes for area, or choose single, street or district."
            if current["field_id"] == "impact" and "," in text and state["extracted"].get("location_details", {}).get("area"):
                state["pending_clarification"] = "impact_location"
                _save(db, session, state, "collecting")
                return state, "I saved your location. For impact, choose exactly one: single, street, area or district."
            if current["field_id"] == "landmark" and "," in text and state["extracted"].get("location_details", {}).get("area"):
                state["pending_clarification"] = "landmark_location"
                _save(db, session, state, "collecting")
                return state, "I saved your location. Please now provide a nearest public landmark, such as a market, school or hospital."
            location_values = {
                str(value).strip().lower()
                for value in state["extracted"].get("location_details", {}).values()
                if value
            }
            if current["field_id"] == "landmark" and ("," in text or text.strip().lower() in location_values) and not re.search(r"(?:near|beside|opposite|next to|landmark)", text.lower()):
                return state, "Please provide a nearest landmark, such as a market, school or hospital."
            parsed, error = agent.parse_answer(definition, text)
            if error:
                return state, error
            answers[current["field_id"]] = parsed
        state["answers"] = answers
        state["extracted"]["answers"] = answers
        remaining = [q for q in questions if q["field_id"] not in answers]
        state["missing_fields"] = [q["field_id"] for q in remaining]
        if remaining:
            _save(db, session, state, "collecting")
            return state, remaining[0]["question"]
        draft = agent.create_draft(state["original_complaint"], session.language, state["category_id"], state["extracted"].get("location", ""), answers, state["extracted"])
        state["summary"] = draft
        state["citizen_confirmation_status"] = "pending"
        _save(db, session, state, "summary")
        return state, "All required information has been collected. Please review the summary and confirm."

    if phase == "summary":
        if text.lower() in {"yes", "confirm", "confirmed", "हाँ", "हां", "नक्की", "होय"}:
            state["citizen_confirmation_status"] = "confirmed"
            state["confirmation_timestamp"] = datetime.utcnow().isoformat()
            _save(db, session, state, "confirmed")
            return state, "Confirmed. Submit the grievance now."
        return state, "Please explicitly confirm with 'Yes' or use the Confirm button."

    if phase == "confirmed":
        return state, "The complaint is confirmed. Use Submit to create the grievance."
    return state, "This intake session has ended."


@router.post("/session")
def start_session(payload: SessionStart, citizen_id: str = Depends(citizen_identity), db: Session = Depends(get_db)):
    session = IntakeSession(citizen_id=citizen_id, language=payload.language)
    reply = "Please describe your complaint in English, Hindi or Marathi."
    session.state_json = {"policy_version": "V4", "intake_result": {}, "extracted": {}, "conversation": [{"role": "agent", "text": reply}]}
    db.add(session)
    db.commit()
    db.refresh(session)
    return _response(session, session.state_json, reply)


@router.post("/session/{session_id}/message")
def message(session_id: str, payload: MessageInput, citizen_id: str = Depends(citizen_identity), db: Session = Depends(get_db)):
    session = db.get(IntakeSession, session_id)
    if session is None or session.citizen_id != citizen_id:
        raise HTTPException(status_code=404, detail="Intake session not found.")
    state, reply = _process(session, db, payload.message)
    state.setdefault("conversation", []).append({"role": "citizen", "text": payload.message})
    state["conversation"].append({"role": "agent", "text": reply})
    _save(db, session, state)
    return _response(session, state, reply)


@router.get("/session/{session_id}")
def get_session(session_id: str, citizen_id: str = Depends(citizen_identity), db: Session = Depends(get_db)):
    session = db.get(IntakeSession, session_id)
    if session is None or session.citizen_id != citizen_id:
        raise HTTPException(status_code=404, detail="Intake session not found.")
    state = session.state_json or {}
    return _response(session, state, "Conversation restored.")


@router.post("/session/{session_id}/confirm")
def confirm(session_id: str, citizen_id: str = Depends(citizen_identity), db: Session = Depends(get_db)):
    session = db.get(IntakeSession, session_id)
    if session is None or session.citizen_id != citizen_id:
        raise HTTPException(status_code=404, detail="Intake session not found.")
    state = session.state_json or {}
    if session.phase != "summary":
        raise HTTPException(status_code=400, detail="The complaint summary is not ready for confirmation.")
    state["citizen_confirmation_status"] = "confirmed"
    state["confirmation_timestamp"] = datetime.utcnow().isoformat()
    state.setdefault("conversation", []).append({"role": "agent", "text": "Complaint confirmed. Submit now."})
    _save(db, session, state, "confirmed")
    return _response(session, state, "Complaint confirmed. Submit now.")


@router.post("/session/{session_id}/confirm-and-submit")
def confirm_and_submit(session_id: str, citizen_id: str = Depends(citizen_identity), db: Session = Depends(get_db)):
    session = db.get(IntakeSession, session_id)
    if session is None or session.citizen_id != citizen_id:
        raise HTTPException(status_code=404, detail="Intake session not found.")
    state = session.state_json or {}
    if state.get("grievance_id"):
        return _response(session, state, "This grievance was already submitted.")
    if session.phase == "summary":
        state["citizen_confirmation_status"] = "confirmed"
        state["confirmation_timestamp"] = datetime.utcnow().isoformat()
        _save(db, session, state, "confirmed")
    if session.phase != "confirmed" or state.get("citizen_confirmation_status") != "confirmed":
        raise HTTPException(status_code=400, detail="The complaint summary is not ready for confirmation.")
    return submit(session_id, citizen_id, db)


@router.post("/session/{session_id}/language")
def update_language(session_id: str, payload: LanguageInput, citizen_id: str = Depends(citizen_identity), db: Session = Depends(get_db)):
    session = db.get(IntakeSession, session_id)
    if session is None or session.citizen_id != citizen_id:
        raise HTTPException(status_code=404, detail="Intake session not found.")
    if payload.language not in {"en", "hi", "mr"}:
        raise HTTPException(status_code=400, detail="Supported languages are English, Hindi and Marathi.")
    session.language = payload.language
    db.commit()
    db.refresh(session)
    return {"session_id": session.id, "language": session.language}


@router.post("/session/{session_id}/attachments")
async def upload_attachments(
    session_id: str,
    files: list[UploadFile] = File(...),
    citizen_id: str = Depends(citizen_identity),
    db: Session = Depends(get_db),
):
    session = db.get(IntakeSession, session_id)
    if session is None or session.citizen_id != citizen_id:
        raise HTTPException(status_code=404, detail="Intake session not found.")
    if not files:
        raise HTTPException(status_code=400, detail="Select at least one file.")
    existing = db.query(Attachment).filter(Attachment.session_id == session_id).all()
    existing_size = sum(a.size_bytes for a in existing)
    incoming_size = 0
    prepared = []
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    for upload in files:
        content = await upload.read(MAX_FILE_SIZE + 1)
        if len(content) > MAX_FILE_SIZE:
            raise HTTPException(status_code=413, detail=f"{upload.filename} exceeds the 25 MB limit.")
        incoming_size += len(content)
        suffix = Path(upload.filename or "").suffix.lower()
        mime = (upload.content_type or "").lower()
        if suffix not in ALLOWED_EXTENSIONS or mime not in ALLOWED_MIME:
            raise HTTPException(status_code=400, detail=f"{upload.filename} is not a supported image, audio or video.")
        if mime.startswith("image/"):
            kind = "image"
        elif mime.startswith("audio/"):
            kind = "audio"
        elif mime.startswith("video/"):
            kind = "video"
        else:
            raise HTTPException(status_code=400, detail=f"{upload.filename} has an unsupported media type.")
        prepared.append((upload, content, suffix, mime, kind))
    if existing_size + incoming_size > MAX_TOTAL_SIZE:
        raise HTTPException(status_code=413, detail="The session attachment total exceeds 100 MB.")
    created = []
    paths = []
    try:
        for upload, content, suffix, mime, kind in prepared:
            stored_name = f"{uuid.uuid4().hex}{suffix}"
            path = UPLOAD_ROOT / stored_name
            path.write_bytes(content)
            paths.append(path)
            attachment = Attachment(
                session_id=session_id,
                citizen_id=citizen_id,
                kind=kind,
                mime_type=mime,
                size_bytes=len(content),
                original_name=(upload.filename or "attachment")[:255],
                stored_name=stored_name,
                stored_path=str(path),
            )
            db.add(attachment)
            created.append(attachment)
        db.commit()
        for attachment in created:
            db.refresh(attachment)
    except Exception:
        db.rollback()
        for path in paths:
            path.unlink(missing_ok=True)
        raise
    metadata = [
        {
            "id": a.id,
            "kind": a.kind,
            "mime_type": a.mime_type,
            "size_bytes": a.size_bytes,
            "original_name": a.original_name,
            "created_at": a.created_at.isoformat(),
        }
        for a in created
    ]
    state = _state(session)
    state["attachments"] = state.get("attachments", []) + metadata
    _save(db, session, state)
    return {"attachments": metadata, "session_attachments": state["attachments"]}


@router.post("/session/{session_id}/edit")
def edit(session_id: str, payload: EditInput, citizen_id: str = Depends(citizen_identity), db: Session = Depends(get_db)):
    session = db.get(IntakeSession, session_id)
    if session is None or session.citizen_id != citizen_id:
        raise HTTPException(status_code=404, detail="Intake session not found.")
    state = session.state_json or {}
    agent = _agent(state.get("policy_version", "V4"))
    category_id = payload.updates.get("category_id", state.get("category_id"))
    if category_id not in {c["category_id"] for c in agent.categories}:
        raise HTTPException(status_code=400, detail="Choose a valid category ID.")
    answers = payload.updates.get("answers", state.get("answers", {}))
    if not isinstance(answers, dict):
        raise HTTPException(status_code=400, detail="Answers must be an object.")
    validation = agent.validate_answers(category_id, answers)
    if not validation["valid"]:
        raise HTTPException(status_code=400, detail=f"Missing or invalid fields: {validation['missing_fields'] + validation['invalid_fields']}")
    original = payload.updates.get("original_complaint", state.get("original_complaint", "")).strip()
    if not original:
        raise HTTPException(status_code=400, detail="Complaint description cannot be empty.")
    location = payload.updates.get("location", state.get("extracted", {}).get("location", ""))
    row = agent.get_category(category_id)
    state["category_id"] = category_id
    state["original_complaint"] = original
    state["answers"] = answers
    state["extracted"] = {
        **state.get("extracted", {}),
        "complaint_description": original,
        "location": location,
        "category": row["category"],
        "subcategory": row["subcategory"],
        "answers": answers,
    }
    state["follow_up_questions"] = agent.get_follow_up_questions(category_id)
    state["missing_fields"] = []
    state["intake_result"] = {"category_identified": True, "category_id": category_id}
    state["clarification_required"] = False
    state["summary"] = agent.create_draft(original, session.language, category_id, location, answers, state["extracted"])
    state["citizen_confirmation_status"] = "pending"
    state["handoff_status"] = "not_ready"
    state.pop("grievance_id", None)
    state.setdefault("conversation", []).append({"role": "agent", "text": "Corrections saved. Review and confirm again."})
    _save(db, session, state, "summary")
    return _response(session, state, "Corrections saved. Review and confirm again.")


@router.post("/session/{session_id}/submit")
def submit(session_id: str, citizen_id: str = Depends(citizen_identity), db: Session = Depends(get_db)):
    session = db.get(IntakeSession, session_id)
    if session is None or session.citizen_id != citizen_id:
        raise HTTPException(status_code=404, detail="Intake session not found.")
    state = session.state_json or {}
    if state.get("grievance_id"):
        return _response(session, state, "This grievance was already submitted.")
    if session.phase != "confirmed" or state.get("citizen_confirmation_status") != "confirmed":
        raise HTTPException(status_code=400, detail="Explicit citizen confirmation is required before submission.")
    agent = _agent(state.get("policy_version", "V4"))
    category = agent.get_category(state["category_id"])
    grievance_id = f"JAN-{datetime.utcnow().strftime('%Y%m%d')}-{session.id[:8].upper()}"
    due_date = datetime.utcnow() + timedelta(days=int(category["sla_days"]))
    state["language"] = session.language
    structured_snapshot = deepcopy(state)
    handoff = {
        "target_agent": "Agent 2 – Classification & Routing",
        "interface": "structured_grievance_v1",
        "status": "ready_for_agent_2",
        "payload": {
            "grievance_id": grievance_id,
            "original_complaint": state["original_complaint"],
            "category_id": state["category_id"],
            "structured": structured_snapshot,
            "policy_version": state.get("policy_version", "V4"),
        },
    }
    grievance = Grievance(
        grievance_id=grievance_id,
        citizen_id=citizen_id,
        original_complaint=state["original_complaint"],
        category_id=state["category_id"],
        category=category["category"],
        subcategory=category["subcategory"],
        location=state["extracted"].get("location"),
        department=category["responsible_department"],
        policy_version=state.get("policy_version", "V4"),
        status="Submitted",
        due_date=due_date,
        structured_json=deepcopy(state),
        handoff_json=deepcopy(handoff),
        status_history_json=[{"status": "Submitted", "timestamp": datetime.utcnow().isoformat()}],
    )
    case_memory = CaseMemoryService(db).retrieve(state["original_complaint"], top_k=5)
    decision = evaluate_grievance(
        state["category_id"],
        state.get("policy_version", "V4"),
        state,
        case_memory=case_memory,
    )
    decision_row = AgentDecision(
        grievance_id=grievance_id,
        policy_version=decision.policy_version,
        category_id=decision.category_id,
        decision=decision.decision,
        human_review_required=decision.human_review_required,
        automated_processing_eligible=decision.automated_processing_eligible,
        auto_close_allowed=decision.auto_close_allowed,
        category_confidence=decision.category_confidence,
        confidence_calibrated=decision.confidence_calibrated,
        readiness_score=decision.readiness_score,
        readiness_score_type=decision.readiness_score_type,
        required_fields_complete=decision.required_fields_complete,
        field_validation_passed=decision.field_validation_passed,
        unresolved_ambiguity=decision.unresolved_ambiguity,
        sensitive=decision.sensitive,
        identity_hiding=decision.identity_hiding,
        auto_resolution_allowed=decision.auto_resolution_allowed,
        approved_action=decision.approved_action,
        policy_flags_json=decision.policy_flags,
        evaluation_json=decision.evaluation,
        reason_codes_json=decision.reason_codes,
    )
    db.add(grievance)
    db.add(decision_row)
    for attachment in db.query(Attachment).filter(Attachment.session_id == session_id, Attachment.grievance_id.is_(None)).all():
        attachment.grievance_id = grievance_id
    state["grievance_id"] = grievance_id
    state["handoff_status"] = "ready_for_agent_2"
    state["agent2_decision"] = decision.model_dump()
    state["handoff"] = handoff
    state["handoff"]["status"] = "agent2_evaluated"
    state["handoff"]["payload"]["agent2_decision"] = decision.model_dump()
    state.setdefault("conversation", []).append({"role": "agent", "text": f"Grievance submitted successfully. ID: {grievance_id}"})
    session.status = "submitted"
    try:
        _save(db, session, state, "submitted")
    except IntegrityError:
        db.rollback()
        existing = db.query(Grievance).filter(Grievance.grievance_id == grievance_id).first()
        if existing is None:
            raise
        state["grievance_id"] = existing.grievance_id
        state["handoff_status"] = "ready_for_agent_2"
        state["handoff"] = deepcopy(existing.handoff_json)
        session.status = "submitted"
        _save(db, session, state, "submitted")
    try:
        state["agent4_detection"] = Agent4Service(db).process_grievance(grievance_id)
    except Exception as exc:
        db.rollback()
        LOGGER.error("Agent 4 post-submission processing failed (%s).", type(exc).__name__)
        state["agent4_detection"] = {
            "status": "DETECTION_UNAVAILABLE",
            "incident_id": None,
            "review_required": True,
            "message": "Incident detection is temporarily unavailable. The grievance was saved and can be retried.",
        }
    return _response(session, state, f"Grievance submitted successfully. ID: {grievance_id}")
