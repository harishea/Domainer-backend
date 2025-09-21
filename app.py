import os
import re
import smtplib
import sqlite3
from email.mime.text import MIMEText
from typing import List

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, BackgroundTasks, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# ------------------ Load .env ------------------
load_dotenv()
WHOISXML_API_KEY = os.getenv("WHOISXML_API_KEY")
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASS = os.getenv("SMTP_PASS", "")
NOTIFY_FROM = os.getenv("NOTIFY_FROM", "alerts@example.com")

if not WHOISXML_API_KEY:
    raise RuntimeError("WHOISXML_API_KEY missing in .env")

# ------------------ FastAPI app ------------------
app = FastAPI(title="Domain Suggester SaaS")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],          # In production set specific frontend origin
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ------------------ SQLite setup ------------------
DB_PATH = "notifications.db"
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cur = conn.cursor()
cur.execute(
    """CREATE TABLE IF NOT EXISTS notifications (
           id INTEGER PRIMARY KEY AUTOINCREMENT,
           email TEXT,
           domain TEXT,
           notified INTEGER DEFAULT 0
       )"""
)
conn.commit()

# ------------------ Models ------------------
class DomainCheck(BaseModel):
    domain: str
    available: bool
    source: str

class SuggestionResponse(BaseModel):
    domain: str
    available: bool

# ------------------ Utils ------------------
def is_full_domain(text: str) -> bool:
    return bool(re.match(r"^[a-z0-9-]+\.[a-z]{2,}$", text.strip().lower()))

async def whois_available(domain: str) -> bool:
    """Return True if domain seems available via WHOISXML"""
    endpoint = "https://www.whoisxmlapi.com/whoisserver/WhoisService"
    params = {
        "apiKey": WHOISXML_API_KEY,
        "domainName": domain,
        "outputFormat": "JSON",
    }
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(endpoint, params=params)
        if r.status_code != 200:
            raise HTTPException(502, "WHOISXML API error")
        data = r.json()
        # if WhoisRecord exists and registryData createdDate present, it's taken
        record = data.get("WhoisRecord", {})
        registry = record.get("registryData", {})
        return not bool(registry.get("createdDate"))

def generate_alternatives(domain: str) -> List[str]:
    """Swap TLD for a set of alternates"""
    sld, _, _tld = domain.partition(".")
    alt_tlds = ["com", "co", "io", "xyz", "net", "tech", "dev"]
    return [f"{sld}.{t}" for t in alt_tlds if t != _tld]

def send_email(to_email: str, domain: str):
    """Simple SMTP email when domain is available"""
    if not (SMTP_HOST and SMTP_USER and SMTP_PASS):
        print(f"[WARN] SMTP not configured. Would email {to_email} for {domain}")
        return
    msg = MIMEText(f"Good news! The domain {domain} is now available.")
    msg["Subject"] = f"Domain Available: {domain}"
    msg["From"] = NOTIFY_FROM
    msg["To"] = to_email
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
        s.starttls()
        s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg)

async def recheck_and_notify(domain: str, email: str):
    """Background task: check again later (demo: immediate) and send email"""
    available = await whois_available(domain)
    if available:
        send_email(email, domain)
        cur.execute(
            "UPDATE notifications SET notified=1 WHERE email=? AND domain=?",
            (email, domain),
        )
        conn.commit()

# ------------------ Routes ------------------
@app.get("/check-domain", response_model=DomainCheck)
async def check_domain(domain: str = Query(..., description="Full domain, e.g. example.com")):
    domain = domain.lower().strip()
    if not is_full_domain(domain):
        raise HTTPException(400, "Invalid domain format")
    available = await whois_available(domain)
    return {"domain": domain, "available": available, "source": "whoisxml"}

@app.get("/suggest", response_model=List[SuggestionResponse])
async def suggest_alternatives(domain: str):
    """Return alternative available domains if original is unavailable"""
    if not is_full_domain(domain):
        raise HTTPException(400, "Invalid domain format")
    suggestions = []
    for alt in generate_alternatives(domain):
        try:
            available = await whois_available(alt)
            if available:
                suggestions.append({"domain": alt, "available": True})
        except Exception:
            continue
    return suggestions

@app.post("/notify")
async def notify(domain: str, email: str, background: BackgroundTasks):
    """Store email to notify when domain becomes available"""
    if not is_full_domain(domain):
        raise HTTPException(400, "Invalid domain format")
    cur.execute(
        "INSERT INTO notifications(email, domain) VALUES (?, ?)", (email, domain)
    )
    conn.commit()
    # background check (for demo we immediately check once)
    background.add_task(recheck_and_notify, domain, email)
    return {"message": f"You will be notified when {domain} becomes available."}
