"""
WhatsApp Couples Task Bot - Natural Hebrew Version
"""
import os
import re
import sqlite3
import threading
import unicodedata
from datetime import datetime, timedelta
from flask import Flask, request, jsonify
from twilio.rest import Client
from twilio.twiml.messaging_response import MessagingResponse
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
import schedule
import time
import pytz

app = Flask(__name__)

TWILIO_ACCOUNT_SID   = os.environ.get("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN    = os.environ.get("TWILIO_AUTH_TOKEN")
TWILIO_WHATSAPP_FROM = os.environ.get("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")
PARTNER_1  = os.environ.get("PARTNER_1_PHONE")
PARTNER_2  = os.environ.get("PARTNER_2_PHONE")
TIMEZONE   = os.environ.get("TIMEZONE", "Asia/Jerusalem")
DB_PATH    = os.environ.get("DB_PATH", "tasks.db")
GOOGLE_SCOPES = ["https://www.googleapis.com/auth/calendar"]

twilio_client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)

def clean(text):
    return ''.join(c for c in text if unicodedata.category(c) != 'Cf').strip()

def contains(text, words):
    return any(w in text for w in words)

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            due_date TEXT,
            priority TEXT DEFAULT 'normal',
            status TEXT DEFAULT 'open',
            created_by TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            calendar_event_id TEXT
        )
    """)
    conn.commit()
    conn.close()

def get_db():
    return sqlite3.connect(DB_PATH)

def get_calendar_service():
    creds = None
    if os.path.exists("token.json"):
        creds = Credentials.from_authorized_user_file("token.json", GOOGLE_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
    return build("calendar", "v3", credentials=creds)

def add_to_calendar(title, due_date_str):
    try:
        service = get_calendar_service()
        tz = pytz.timezone(TIMEZONE)
        due_dt = datetime.fromisoformat(due_date_str)
        if due_dt.tzinfo is None:
            due_dt = tz.localize(due_dt)
        event = {
            "summary": f"checkmark {title}",
            "start": {"dateTime": due_dt.isoformat(), "timeZone": TIMEZONE},
            "end":   {"dateTime": (due_dt + timedelta(hours=1)).isoformat(), "timeZone": TIMEZONE},
        }
        result = service.events().insert(calendarId="primary", body=event).execute()
        return result.get("id")
    except Exception as e:
        print(f"Calendar error: {e}")
        return None

def get_todays_events():
    try:
        service = get_calendar_service()
        tz  = pytz.timezone(TIMEZONE)
        now = datetime.now(tz)
        start = now.replace(hour=0, minute=0, second=0).isoformat()
        end   = now.replace(hour=23, minute=59, second=59).isoformat()
        result = service.events().list(
            calendarId="primary", timeMin=start, timeMax=end,
            singleEvents=True, orderBy="startTime"
        ).execute()
        return result.get("items", [])
    except Exception as e:
        print(f"Calendar fetch error: {e}")
        return []

def send_whatsapp(to, message):
    try:
        twilio_client.messages.create(from_=TWILIO_WHATSAPP_FROM, body=message, to=to)
    except Exception as e:
        print(f"Send error: {e}")

def broadcast(message, exclude=None):
    for phone in [PARTNER_1, PARTNER_2]:
        if phone and phone != exclude:
            send_whatsapp(phone, message)

def parse_date_from_text(text):
    tz  = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    due = None

    if "מחר" in text:
        due = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        text = text.replace("מחר", "").strip()
    elif "שבוע" in text:
        due = (now + timedelta(weeks=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        text = text.replace("שבוע", "").strip()

    time_match = re.search(r"(\d{1,2}):(\d{2})", text)
    if time_match:
        if due is None:
            due = now.replace(second=0, microsecond=0)
        due = due.replace(hour=int(time_match.group(1)), minute=int(time_match.group(2)), second=0)
        text = re.sub(r"\d{1,2}:\d{2}", "", text).strip()

    return text.strip(" ,-"), due

def cmd_add_task(text, sender, priority="normal"):
    title, due = parse_date_from_text(text)
    if not title:
        return "מה המשימה? תכתוב למשל: *קנה חלב מחר 18:00*"

    conn = get_db()
    c = conn.cursor()
    due_str = due.isoformat() if due else None
    c.execute("INSERT INTO tasks (title, due_date, priority, created_by) VALUES (?, ?, ?, ?)",
              (title, due_str, priority, sender))
    task_id = c.lastrowid
    conn.commit()
    conn.close()

    cal_id = None
    if due_str:
        cal_id = add_to_calendar(title, due_str)
        if cal_id:
            conn = get_db()
            conn.execute("UPDATE tasks SET calendar_event_id=? WHERE id=?", (cal_id, task_id))
            conn.commit()
            conn.close()

    emoji    = "!!!" if priority == "high" else "ok"
    date_str = due.strftime("%d/%m %H:%M") if due else "ללא תאריך"
    cal_note = " - נוסף ליומן!" if cal_id else ""

    for phone in [PARTNER_1, PARTNER_2]:
        if phone and phone != sender:
            send_whatsapp(phone, f"משימה חדשה!\n{title}\n{date_str}")

    return f"נוסף #{task_id}\n{title}\n{date_str}{cal_note}"

def cmd_list():
    conn = get_db()
    c = conn.cursor()
    c.execute("""SELECT id, title, due_date, priority FROM tasks WHERE status='open'
                 ORDER BY CASE priority WHEN 'high' THEN 1 ELSE 2 END, due_date""")
    rows = c.fetchall()
    conn.close()

    if not rows:
        return "אין משימות פתוחות! כל הכבוד"

    lines = [f"המשימות שלנו - {len(rows)} פתוחות:\n"]
    for tid, title, due, priority in rows:
        prefix = "!! " if priority == "high" else "- "
        date_str = ""
        if due:
            try:
                dt = datetime.fromisoformat(due)
                date_str = f" | {dt.strftime('%d/%m %H:%M')}"
            except:
                pass
        lines.append(f"{prefix}#{tid} {title}{date_str}")
    return "\n".join(lines)

def cmd_done(text, sender):
    nums = re.findall(r"\d+", text)
    if not nums:
        return "איזו משימה סיימת? כתוב: סיימתי 3"

    task_id = int(nums[0])
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT title FROM tasks WHERE id=? AND status='open'", (task_id,))
    row = c.fetchone()
    if not row:
        conn.close()
        return f"משימה #{task_id} לא נמצאה"
    title = row[0]
    c.execute("UPDATE tasks SET status='done' WHERE id=?", (task_id,))
    conn.commit()
    conn.close()

    for phone in [PARTNER_1, PARTNER_2]:
        if phone and phone != sender:
            send_whatsapp(phone, f"הושלם! #{task_id}: {title}")

    return f"כל הכבוד! #{task_id}: {title} הושלם!"

def cmd_today():
    tz  = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    today_str = now.date().isoformat()

    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT id, title, due_date, priority FROM tasks WHERE status='open' AND due_date LIKE ? ORDER BY due_date",
              (f"{today_str}%",))
    rows = c.fetchall()
    conn.close()
    events = get_todays_events()

    lines = [f"היום {now.strftime('%d/%m/%Y')}:\n"]
    if events:
        lines.append("יומן:")
        for ev in events[:5]:
            start = ev.get("start", {})
            t = ""
            if "dateTime" in start:
                dt = datetime.fromisoformat(start["dateTime"])
                t = dt.strftime("%H:%M") + " "
            lines.append(f"  {t}{ev.get('summary', '?')}")
    if rows:
        lines.append("\nמשימות להיום:")
        for tid, title, due, priority in rows:
            t = ""
            if due:
                try:
                    dt = datetime.fromisoformat(due)
                    t = dt.strftime("%H:%M") + " "
                except:
                    pass
            lines.append(f"  #{tid} {t}{title}")
    elif not events:
        lines.append("אין משימות להיום!")
    return "\n".join(lines)

def cmd_delete(text):
    nums = re.findall(r"\d+", text)
    if not nums:
        return "כתוב: מחק 3"
    task_id = int(nums[0])
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT title FROM tasks WHERE id=?", (task_id,))
    row = c.fetchone()
    if not row:
        conn.close()
        return f"משימה #{task_id} לא נמצאה"
    conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
    conn.commit()
    conn.close()
    return f"נמחקה: #{task_id} {row[0]}"

def help_message():
    return (
        "בוט המשימות שלנו\n"
        "---\n"
        "פשוט כתוב בטבעי!\n\n"
        "קנה חלב מחר 18:00\n"
        "להתקשר לרופא\n"
        "דחוף - לשלם חשבון\n\n"
        "רשימה - כל המשימות\n"
        "סיימתי 3 - סמן כבוצע\n"
        "היום - מה יש היום\n"
        "יומן - אירועי גוגל\n"
        "מחק 5 - מחק משימה\n"
        "עזרה - תפריט זה"
    )

def parse_command(raw_body, sender):
    body  = clean(raw_body)
    lower = body.lower().strip()
    print(f"[BOT] '{lower}' from {sender}")

    if contains(lower, ["עזרה", "help", "תפריט"]):
        return help_message()

    if contains(lower, ["רשימה", "משימות", "list", "מה יש", "הכל"]):
        return cmd_list()

    if contains(lower, ["היום", "today", "מה היום"]):
        return cmd_today()

    if contains(lower, ["יומן", "calendar", "אירועים"]):
        events = get_todays_events()
        if not events:
            return "אין אירועים ביומן היום"
        lines = ["יומן היום:"]
        for ev in events:
            start = ev.get("start", {})
            t = ""
            if "dateTime" in start:
                dt = datetime.fromisoformat(start["dateTime"])
                t = dt.strftime("%H:%M") + " "
            lines.append(f"{t}{ev.get('summary', '?')}")
        return "\n".join(lines)

    if contains(lower, ["סיימתי", "סיים", "done", "הושלם", "בוצע"]):
        return cmd_done(body, sender)

    if contains(lower, ["מחק", "delete", "הסר"]):
        return cmd_delete(body)

    if contains(lower, ["דחוף", "urgent", "!!!"]):
        text = body
        for w in ["דחוף", "urgent", "!!!", "דחוף - ", "דחוף: "]:
            text = text.replace(w, "").strip()
        return cmd_add_task(text, sender, priority="high")

    # Strip common prefixes
    text = body
    for w in ["הוסף ", "הוסיפי ", "תוסיף ", "צריך ", "צריכה ", "new ", "+ "]:
        if lower.startswith(w):
            text = body[len(w):].strip()
            break

    # Add as task
    if len(text) > 1:
        return cmd_add_task(text, sender)

    return "לא הבנתי\nשלח עזרה לתפריט"

def morning_briefing():
    tz  = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT id, title, priority FROM tasks WHERE status='open' LIMIT 10")
    rows = c.fetchall()
    conn.close()
    events = get_todays_events()
    lines = [f"בוקר טוב! {now.strftime('%d/%m/%Y')}"]
    if events:
        lines.append("\nיומן היום:")
        for ev in events[:3]:
            start = ev.get("start", {})
            t = ""
            if "dateTime" in start:
                dt = datetime.fromisoformat(start["dateTime"])
                t = dt.strftime("%H:%M") + " "
            lines.append(f"  {t}{ev.get('summary', '?')}")
    if rows:
        lines.append(f"\n{len(rows)} משימות פתוחות:")
        for tid, title, priority in rows[:5]:
            lines.append(f"  #{tid} {title}")
    else:
        lines.append("\nאין משימות! יום נהדר!")
    broadcast("\n".join(lines))

def evening_summary():
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM tasks WHERE status='open'")
    open_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM tasks WHERE status='done' AND DATE(created_at)=DATE('now')")
    done_today = c.fetchone()[0]
    conn.close()
    broadcast(f"סיכום יומי\nהושלמו היום: {done_today}\nפתוחות: {open_count}\n\nלילה טוב!")

def run_scheduler():
    schedule.every().day.at("07:30").do(morning_briefing)
    schedule.every().day.at("21:00").do(evening_summary)
    while True:
        schedule.run_pending()
        time.sleep(60)

@app.route("/webhook", methods=["POST"])
def webhook():
    body   = request.form.get("Body", "").strip()
    sender = request.form.get("From", "")
    print(f"[WEBHOOK] From:{sender} Body:'{body}'")
    response_text = parse_command(body, sender)
    resp = MessagingResponse()
    resp.message(response_text)
    return str(resp)

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    init_db()
    threading.Thread(target=run_scheduler, daemon=True).start()
    print("Bot started!")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
