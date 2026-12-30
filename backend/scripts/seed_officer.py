import os
import sys
from pathlib import Path
from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_ROOT.parent
sys.path.insert(0, str(BACKEND_ROOT))
load_dotenv(BACKEND_ROOT / ".env", override=False)
load_dotenv(PROJECT_ROOT / ".env", override=False)

from app.auth import hash_password, verify_password
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.models.auth import Officer


def main() -> None:
    if os.getenv("ENVIRONMENT", "development").lower() == "production":
        raise SystemExit("Officer seeding is disabled in production.")
    email = os.getenv("OFFICER_SEED_EMAIL", "").strip().lower()
    password = os.getenv("OFFICER_SEED_PASSWORD", "")
    name = os.getenv("OFFICER_SEED_NAME", "").strip()
    if not email or not password or not name:
        raise SystemExit("Set OFFICER_SEED_EMAIL, OFFICER_SEED_PASSWORD and OFFICER_SEED_NAME.")
    if len(password) < 8:
        raise SystemExit("OFFICER_SEED_PASSWORD must be at least 8 characters.")
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        officer = db.query(Officer).filter(Officer.email == email).first()
        if officer:
            if verify_password(password, officer.password_hash):
                print(f"Verified existing officer account: {email}")
            else:
                raise SystemExit("Existing officer account found, but the supplied password does not match.")
            return
        officer = Officer(name=name, email=email, password_hash=hash_password(password), role="officer")
        db.add(officer)
        db.commit()
        db.refresh(officer)
        print(f"Created development officer account: {email}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
