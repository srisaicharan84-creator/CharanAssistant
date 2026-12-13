import re
import base64
from email.mime.text import MIMEText
from pathlib import Path
from datetime import datetime, timezone
from docx import Document
import openpyxl
from pptx import Presentation

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/spreadsheets",
]

BASE_DIR = Path(__file__).parent
CRED_FILE = BASE_DIR / "credentials.json"
TOKEN_FILE = BASE_DIR / "token.json"

def _get_google_creds():
    if not CRED_FILE.exists():
        return None
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES) if TOKEN_FILE.exists() else None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(CRED_FILE), SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN_FILE.write_text(creds.to_json())
    return creds

# --- LOCAL MICROSOFT OFFICE TOOLS ---

def read_or_edit_word(file_path: str, action: str = "read", text_to_add: str = "") -> str:
    """Reads or appends paragraphs to a local .docx Word document."""
    p = Path(file_path)
    if not p.exists():
        return f"Word file not found: {file_path}"
    doc = Document(str(p))
    if action.lower() == "edit" and text_to_add:
        doc.add_paragraph(text_to_add)
        doc.save(str(p))
        return f"Added text to {p.name}."
    content = "\n".join(para.text for para in doc.paragraphs if para.text.strip())
    return content[:1500] or f"{p.name} is empty."

def read_or_edit_excel(file_path: str, action: str = "read", cell: str = "A1", value: str = "") -> str:
    """Reads sheet values or edits a specific cell in a local .xlsx Excel workbook."""
    p = Path(file_path)
    if not p.exists():
        return f"Excel file not found: {file_path}"
    wb = openpyxl.load_workbook(str(p))
    sheet = wb.active
    if action.lower() == "edit":
        sheet[cell.upper()] = value
        wb.save(str(p))
        return f"Updated {cell.upper()} to '{value}' in {p.name}."
    rows = []
    for row in sheet.iter_rows(max_row=15, values_only=True):
        if any(row):
            rows.append(" | ".join(str(c) if c is not None else "" for c in row))
    return "\n".join(rows) or f"{p.name} has no data."

def read_or_edit_powerpoint(file_path: str, action: str = "read", title: str = "", body: str = "") -> str:
    """Reads slide text or adds a new slide to a local .pptx PowerPoint presentation."""
    p = Path(file_path)
    if not p.exists():
        return f"PowerPoint file not found: {file_path}"
    prs = Presentation(str(p))
    if action.lower() == "edit":
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title or "New Slide"
        if len(slide.placeholders) > 1:
            slide.placeholders[1].text = body
        prs.save(str(p))
        return f"Added slide '{title}' to {p.name}."
    slides_text = []
    for idx, slide in enumerate(prs.slides, 1):
        texts = [sh.text.strip() for sh in slide.shapes if sh.has_text_frame and sh.text.strip()]
        slides_text.append(f"Slide {idx}: " + " - ".join(texts))
    return "\n".join(slides_text)[:1500] or f"{p.name} has no text."

# --- GOOGLE WORKSPACE TOOLS (GMAIL, CALENDAR, DOCS, SHEETS) ---

def _extract_email_body(payload: dict) -> str:
    """Recursively extracts clean plain text from a Gmail message payload."""
    if "parts" in payload:
        for part in payload["parts"]:
            if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
                raw = base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="ignore")
                return re.sub(r"\s+", " ", raw).strip()
        for part in payload["parts"]:
            nested = _extract_email_body(part)
            if nested:
                return nested
    if payload.get("body", {}).get("data"):
        raw = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="ignore")
        return re.sub(r"\s+", " ", raw).strip()
    return ""

def check_emails_and_notices(query: str = "is:unread", max_results: int = 5, read_full: bool = False) -> str:
    """Checks matching emails (sender, date range, keywords) or fetches full bodies for summarization."""
    creds = _get_google_creds()
    if not creds:
        return "Add credentials.json in CharanAssistant folder to connect Gmail."
    service = build("gmail", "v1", credentials=creds)
    res = service.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
    msgs = res.get("messages", [])
    if not msgs:
        return f"No emails found for query: {query}"

    results = []
    for m in msgs:
        fmt = "full" if read_full else "metadata"
        detail = service.users().messages().get(
            userId="me", id=m["id"], format=fmt, metadataHeaders=["Subject", "From", "Date"]
        ).execute()
        headers = {h["name"]: h["value"] for h in detail.get("payload", {}).get("headers", [])}
        sender = headers.get("From", "Unknown").split("<")[0].strip().strip('"')
        subject = headers.get("Subject", "(No Subject)")
        date_str = headers.get("Date", "")[:16]

        if read_full:
            body = _extract_email_body(detail.get("payload", {})) or detail.get("snippet", "")
            results.append(f"From {sender} ({date_str}) | Subject: {subject}\nContent: {body[:1200]}")
        else:
            results.append(f"From {sender} ({date_str}): {subject}")

    return f"Found {len(msgs)} email(s):\n" + "\n".join(results)

def delete_emails_to_trash(query: str, max_delete: int = 3) -> str:
    """Moves matching Gmail messages to the Trash folder (requires user confirmation first)."""
    creds = _get_google_creds()
    if not creds:
        return "Add credentials.json in CharanAssistant folder to connect Gmail."
    service = build("gmail", "v1", credentials=creds)
    res = service.users().messages().list(userId="me", q=query, maxResults=max_delete).execute()
    msgs = res.get("messages", [])
    if not msgs:
        return f"No emails found matching '{query}'."
    for m in msgs:
        service.users().messages().trash(userId="me", id=m["id"]).execute()
    return f"Moved {len(msgs)} email(s) matching '{query}' to Gmail Trash."

def compose_or_send_email(to_email: str, subject: str, body: str, send_now: bool = False) -> str:
    """Creates a Gmail draft or sends an email directly via Gmail API."""
    creds = _get_google_creds()
    if not creds:
        return "Add credentials.json in CharanAssistant folder to connect Gmail."
    service = build("gmail", "v1", credentials=creds)

    msg = MIMEText(body)
    msg["to"] = to_email.strip()
    msg["subject"] = subject.strip()
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")

    if send_now:
        service.users().messages().send(userId="me", body={"raw": raw}).execute()
        return f"Sent email to {to_email} with subject '{subject}'."
    service.users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()
    return f"Saved Gmail draft to {to_email} with subject '{subject}'."

def check_calendar_reminders(max_events: int = 5) -> str:
    """Fetches upcoming Google Calendar events and reminders."""
    creds = _get_google_creds()
    if not creds:
        return "Add credentials.json in CharanAssistant folder to connect Calendar."
    service = build("calendar", "v3", credentials=creds)
    now = datetime.now(timezone.utc).isoformat()
    events_res = service.events().list(
        calendarId="primary", timeMin=now, maxResults=max_events, singleEvents=True, orderBy="startTime"
    ).execute()
    events = events_res.get("items", [])
    if not events:
        return "No upcoming calendar events or reminders."
    items = []
    for ev in events:
        start = ev["start"].get("dateTime", ev["start"].get("date"))
        items.append(f"{ev.get('summary', 'Untitled')} at {start}")
    return "Upcoming: " + " | ".join(items)

def manage_google_workspace(file_title: str, service_type: str = "docs", action: str = "read", text_or_cell: str = "", value: str = "") -> str:
    """Finds a Google Doc or Google Sheet by name on Drive and reads or edits it."""
    creds = _get_google_creds()
    if not creds:
        return "Add credentials.json to connect Google Docs and Sheets."
    drive = build("drive", "v3", credentials=creds)
    mime = "application/vnd.google-apps.document" if "doc" in service_type.lower() else "application/vnd.google-apps.spreadsheet"
    q = f"name contains '{file_title}' and mimeType = '{mime}' and trashed = false"
    files = drive.files().list(q=q, pageSize=1, fields="files(id, name)").execute().get("files", [])
    if not files:
        return f"No Google {service_type} found matching '{file_title}'."
    file_id, name = files[0]["id"], files[0]["name"]

    if "doc" in service_type.lower():
        docs = build("docs", "v1", credentials=creds)
        if action.lower() == "edit" and text_or_cell:
            docs.documents().batchUpdate(
                documentId=file_id,
                body={"requests": [{"insertText": {"location": {"index": 1}, "text": text_or_cell + "\n"}}]},
            ).execute()
            return f"Inserted text into Google Doc '{name}'."
        doc_data = docs.documents().get(documentId=file_id).execute()
        text = "".join(
            el.get("textRun", {}).get("content", "")
            for block in doc_data.get("body", {}).get("content", [])
            for el in block.get("paragraph", {}).get("elements", [])
        )
        return f"{name}: {text[:1200]}"
    else:
        sheets = build("sheets", "v4", credentials=creds)
        if action.lower() == "edit" and text_or_cell:
            sheets.spreadsheets().values().update(
                spreadsheetId=file_id,
                range=text_or_cell,
                valueInputOption="USER_ENTERED",
                body={"values": [[value]]},
            ).execute()
            return f"Updated {text_or_cell} in Google Sheet '{name}'."
        res = sheets.spreadsheets().values().get(spreadsheetId=file_id, range="A1:F15").execute()
        rows = [" | ".join(r) for r in res.get("values", [])]
        return f"{name}:\n" + ("\n".join(rows) or "Empty sheet.")