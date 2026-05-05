"""
WhatsApp Couples Task Bot
Twilio Sandbox + Google Calendar Integration
"""

import os
import json
import sqlite3
import threading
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

# ─── CONFIG ───────────────────────────────────────────────────────────────────
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN  = os.environ.get("TWILIO_AUTH_TOKEN")
TWILIO_WHATSAPP_FROM = os.environ.get("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")

# טלפונים של שניכם (עם קידומת וואטסאפ)
PARTNER_1 = os.environ.get("PARTNER_1_PHONE")  # e.g. whatsapp:+972501234567
PARTNER_2 = os.environ.get("PARTNER_2_PHONE")  # e.g. whatsapp:+972509876543

TIMEZONE = os.environ.get("TIMEZONE", "Asia/Jerusalem")
DB_PATH  = os.environ.get("DB_PATH", "tasks.db")

GOOGLE_SCOPES = ["https://www.googleapis.com/auth/calendar"]

twilio_client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)

# ─── DATABASE ─────────────────────────────────────────────────────────────────
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT NOT NULL,
            description TEXT,
            assigned_to TEXT,        -- 'both', phone number, or 'me'
            due_date    TEXT,        -- ISO format
            priority    TEXT DEFAULT 'normal',  -- low/normal/high
            status      TEXT DEFAULT 'open',    -- open/done
            created_by  TEXT,
            created_at  TEXT DEFAULT (datetime('now')),
            calendar_event_id TEXT
        )
    """)
    conn.commit()
    conn.close()

def get_db():
    return sqlite3.connect(DB_PATH)

# ─── GOOGLE CALENDAR ──────────────────────────────────────────────────────────
def get_calendar_service():
    creds = None
    if os.path.exists("token.json"):
        creds = Credentials.from_authorized_user_file("token.json", GOOGLE_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file("credentials.json", GOOGLE_SCOPES)
            creds = flow.run_local_server(port=0)
        with open("token.json", "w") as token:
            token.write(creds.to_json())
    return build("calendar", "v3", credentials=creds)

def add_to_calendar(title, due_date_str, description=""):
    """Add task as Google Calendar event"""
    try:
        service = get_calendar_service()
        tz = pytz.timezone(TIMEZONE)
        due_dt = datetime.fromisoformat(due_date_str)
        if due_dt.tzinfo is None:
            due_dt = tz.localize(due_dt)

        event = {
            "summary": f"✅ {title}",
            "description": description or "משימה מהבוט המשותף",
            "start": {"dateTime": due_dt.isoformat(), "timeZone": TIMEZONE},
            "end":   {"dateTime": (due_dt + timedelta(hours=1)).isoformat(), "timeZone": TIMEZONE},
            "reminders": {
                "useDefault": False,
                "overrides": [
                    {"method": "popup",  "minutes": 60},
                    {"method": "email",  "minutes": 1440},
                ],
            },
        }
        result = service.events().insert(calendarId="primary", body=event).execute()
        return result.get("id")
    except Exception as e:
        print(f"Calendar error: {e}")
        return None

def get_todays_events():
    """Fetch today's Google Calendar events"""
    try:
        service  = get_calendar_service()
        tz       = pytz.timezone(TIMEZONE)
        now      = datetime.now(tz)
        start    = now.replace(hour=0, minute=0, second=0).isoformat()
        end      = now.replace(hour=23, minute=59, second=59).isoformat()
        events_result = service.events().list(
            calendarId="primary",
            timeMin=start, timeMax=end,
            singleEvents=True, orderBy="startTime"
        ).execute()
        return events_result.get("items", [])
    except Exception as e:
        print(f"Calendar fetch error: {e}")
        return []

# ─── SEND WHATSAPP ────────────────────────────────────────────────────────────
def send_whatsapp(to, message):
    twilio_client.messages.create(
        from_=TWILIO_WHATSAPP_FROM,
        body=message,
        to=to
    )

def broadcast(message, exclude=None):
    """Send to both partners"""
    for phone in [PARTNER_1, PARTNER_2]:
        if phone and phone != exclude:
            send_whatsapp(phone, message)

# ─── COMMAND PARSER ───────────────────────────────────────────────────────────
def parse_command(body: str, sender: str):
    """Parse incoming WhatsApp message and return response"""
    body    = body.strip()
    lower   = body.lower()
    partner = "את" if sender == PARTNER_1 else "אתה"
    name    = "בן/בת הזוג"

    # ─── HELP ───
    if lower in ["עזרה", "help", "?", "?"]:
        return help_message()

    # ─── ADD TASK ───
    if lower.startswith(("הוסף ", "הוסיפי ", "משימה ", "+", "new ")):
        return cmd_add_task(body, sender)

    # ─── LIST TASKS ───
    if lower in ["רשימה", "משימות", "list", "הכל", "מה יש"]:
        return cmd_list_tasks()

    # ─── DONE ───
    if lower.startswith(("סיימתי ", "סיים ", "done ", "✅ ")):
        return cmd_done(body, sender)

    # ─── TODAY ───
    if lower in ["היום", "today", "מה היום"]:
        return cmd_today()

    # ─── DELETE ───
    if lower.startswith(("מחק ", "delete ", "הסר ")):
        return cmd_delete(body)

    # ─── PRIORITY ───
    if lower.startswith(("דחוף ", "urgent ", "!!")):
        body = body.replace("דחוף ", "").replace("urgent ", "").replace("!! ", "")
        return cmd_add_task("הוסף " + body, sender, priority="high")

    # ─── CALENDAR TODAY ───
    if lower in ["יומן", "calendar", "אירועים"]:
        return cmd_calendar_today()

    return (
        "לא הבנתי 🤔\n"
        "שלח *עזרה* לרשימת הפקודות"
    )

def help_message():
    return (
        "🤖 *בוט המשימות שלנו*\n"
        "━━━━━━━━━━━━━━━━\n"
        "➕ *הוסף [משימה]* — הוסף משימה\n"
        "   דוגמה: הוסף לקנות חלב מחר 18:00\n\n"
        "📋 *רשימה* — כל המשימות הפתוחות\n\n"
        "✅ *סיימתי [מספר]* — סמן כבוצע\n"
        "   דוגמה: סיימתי 3\n\n"
        "🗓️ *היום* — משימות ואירועים להיום\n\n"
        "📅 *יומן* — אירועי גוגל יומן היום\n\n"
        "🗑️ *מחק [מספר]* — מחק משימה\n\n"
        "🚨 *דחוף [משימה]* — משימה דחופה\n"
    )

def cmd_add_task(body, sender, priority="normal"):
    """Parse and add a task"""
    # Strip command prefix
    for prefix in ["הוסף ", "הוסיפי ", "משימה ", "+ ", "new ", "הוסף", "דחוף "]:
        body = body.replace(prefix, "", 1).strip()
        break

    if not body:
        return "מה המשימה? שלח: *הוסף [תיאור המשימה]*"

    # Parse date/time from text
    due_date = None
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)

    date_keywords = {
        "מחר":    now + timedelta(days=1),
        "היום":   now,
        "עכשיו":  now,
        "שבוע":   now + timedelta(weeks=1),
    }
    for kw, dt in date_keywords.items():
        if kw in body:
            due_date = dt.replace(hour=9, minute=0, second=0)
            body = body.replace(kw, "").strip()
            break

    # Parse time like 18:00 or 9:30
    import re
    time_match = re.search(r"(\d{1,2}):(\d{2})", body)
    if time_match and due_date:
        h, m = int(time_match.group(1)), int(time_match.group(2))
        due_date = due_date.replace(hour=h, minute=m)
        body = re.sub(r"\d{1,2}:\d{2}", "", body).strip()

    due_str = due_date.isoformat() if due_date else None

    # Save to DB
    conn = get_db()
    c = conn.cursor()
    c.execute("""
        INSERT INTO tasks (title, due_date, priority, created_by, assigned_to)
        VALUES (?, ?, ?, ?, 'both')
    """, (body, due_str, priority, sender))
    task_id = c.lastrowid
    conn.commit()
    conn.close()

    # Add to Google Calendar if has date
    cal_id = None
    if due_str:
        cal_id = add_to_calendar(body, due_str)
        if cal_id:
            conn = get_db()
            conn.execute("UPDATE tasks SET calendar_event_id=? WHERE id=?", (cal_id, task_id))
            conn.commit()
            conn.close()

    emoji = "🚨" if priority == "high" else "✅"
    date_str = due_date.strftime("%d/%m %H:%M") if due_date else "ללא תאריך"
    cal_note = " 📅 נוסף ליומן!" if cal_id else ""

    response = (
        f"{emoji} *משימה #{task_id} נוספה!*\n"
        f"📝 {body}\n"
        f"📅 {date_str}{cal_note}"
    )

    # Notify partner
    partner_msg = (
        f"👋 *משימה חדשה נוספה!*\n"
        f"📝 {body}\n"
        f"📅 {date_str}\n"
        f"_(הוסף על ידי שותף/ה)_"
    )
    for phone in [PARTNER_1, PARTNER_2]:
        if phone and phone != sender:
            send_whatsapp(phone, partner_msg)

    return response

def cmd_list_tasks():
    conn = get_db()
    c = conn.cursor()
    c.execute("""
        SELECT id, title, due_date, priority, created_by
        FROM tasks WHERE status='open'
        ORDER BY
            CASE priority WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END,
            due_date NULLS LAST
    """)
    rows = c.fetchall()
    conn.close()

    if not rows:
        return "🎉 אין משימות פתוחות! כל הכבוד לשניכם 💪"

    lines = ["📋 *המשימות שלנו:*\n━━━━━━━━━━━━━━━━"]
    for row in rows:
        tid, title, due, priority, creator = row
        prio_emoji = "🚨" if priority == "high" else "▫️"
        date_str   = ""
        if due:
            try:
                dt = datetime.fromisoformat(due)
                date_str = f"\n   📅 {dt.strftime('%d/%m %H:%M')}"
            except:
                pass
        lines.append(f"{prio_emoji} *#{tid}* {title}{date_str}")

    lines.append(f"\nסה״כ: {len(rows)} משימות פתוחות")
    return "\n".join(lines)

def cmd_done(body, sender):
    import re
    nums = re.findall(r"\d+", body)
    if not nums:
        return "שלח: *סיימתי [מספר משימה]*\nדוגמה: סיימתי 3"

    task_id = int(nums[0])
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT title FROM tasks WHERE id=? AND status='open'", (task_id,))
    row = c.fetchone()
    if not row:
        conn.close()
        return f"משימה #{task_id} לא נמצאה או כבר הושלמה"

    title = row[0]
    c.execute("UPDATE tasks SET status='done' WHERE id=?", (task_id,))
    conn.commit()
    conn.close()

    # Notify partner
    for phone in [PARTNER_1, PARTNER_2]:
        if phone and phone != sender:
            send_whatsapp(phone, f"🎉 *משימה הושלמה!*\n✅ #{task_id}: {title}")

    return f"✅ *כל הכבוד!*\nמשימה #{task_id}: _{title}_ סומנה כבוצע! 🎉"

def cmd_delete(body):
    import re
    nums = re.findall(r"\d+", body)
    if not nums:
        return "שלח: *מחק [מספר משימה]*"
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
    return f"🗑️ משימה #{task_id}: _{row[0]}_ נמחקה"

def cmd_today():
    tz  = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    today_str = now.date().isoformat()

    conn = get_db()
    c = conn.cursor()
    c.execute("""
        SELECT id, title, due_date, priority FROM tasks
        WHERE status='open' AND (
            due_date LIKE ? OR due_date IS NULL
        )
        ORDER BY due_date
    """, (f"{today_str}%",))
    rows = c.fetchall()
    conn.close()

    # Google Calendar events
    events = get_todays_events()

    lines = [f"☀️ *{now.strftime('%A, %d/%m/%Y')}*\n━━━━━━━━━━━━━━━━"]

    if events:
        lines.append("📅 *אירועים ביומן:*")
        for ev in events[:5]:
            start = ev.get("start", {})
            time_str = ""
            if "dateTime" in start:
                dt = datetime.fromisoformat(start["dateTime"])
                time_str = dt.strftime("%H:%M") + " "
            lines.append(f"  🔵 {time_str}{ev.get('summary', '?')}")

    if rows:
        lines.append("\n📋 *משימות להיום:*")
        for tid, title, due, priority in rows:
            prio_emoji = "🚨" if priority == "high" else "▫️"
            time_str   = ""
            if due:
                try:
                    dt = datetime.fromisoformat(due)
                    time_str = dt.strftime("%H:%M") + " "
                except:
                    pass
            lines.append(f"  {prio_emoji} #{tid} {time_str}{title}")
    else:
        lines.append("\n✨ אין משימות מיוחדות להיום!")

    return "\n".join(lines)

def cmd_calendar_today():
    events = get_todays_events()
    if not events:
        return "📅 אין אירועים ביומן היום"
    lines = ["📅 *יומן גוגל — היום:*\n━━━━━━━━━━━━━━━━"]
    for ev in events:
        start = ev.get("start", {})
        time_str = ""
        if "dateTime" in start:
            dt = datetime.fromisoformat(start["dateTime"])
            time_str = dt.strftime("%H:%M") + " "
        lines.append(f"🔵 {time_str}{ev.get('summary', '?')}")
    return "\n".join(lines)

# ─── SCHEDULED REMINDERS ──────────────────────────────────────────────────────
def morning_briefing():
    """7:30 AM daily briefing"""
    tz  = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)

    conn = get_db()
    c = conn.cursor()
    c.execute("""
        SELECT id, title, priority FROM tasks
        WHERE status='open'
        ORDER BY CASE priority WHEN 'high' THEN 1 ELSE 2 END
        LIMIT 10
    """)
    rows = c.fetchall()
    conn.close()

    events = get_todays_events()

    lines = [
        f"☀️ *בוקר טוב! {now.strftime('%d/%m/%Y')}*",
        "━━━━━━━━━━━━━━━━",
    ]

    if events:
        lines.append("📅 *אירועים היום:*")
        for ev in events[:5]:
            start = ev.get("start", {})
            time_str = ""
            if "dateTime" in start:
                dt = datetime.fromisoformat(start["dateTime"])
                time_str = dt.strftime("%H:%M") + " "
            lines.append(f"  🔵 {time_str}{ev.get('summary', '?')}")

    if rows:
        lines.append(f"\n📋 *{len(rows)} משימות פתוחות:*")
        for tid, title, priority in rows[:5]:
            emoji = "🚨" if priority == "high" else "▫️"
            lines.append(f"  {emoji} #{tid} {title}")
        if len(rows) > 5:
            lines.append(f"  _(ועוד {len(rows)-5}...)_")
    else:
        lines.append("\n🎉 אין משימות פתוחות! יום נהדר לשניכם!")

    lines.append("\nשלח *עזרה* לפקודות הבוט")
    msg = "\n".join(lines)
    broadcast(msg)

def evening_summary():
    """9:00 PM summary"""
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM tasks WHERE status='open'")
    open_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM tasks WHERE status='done' AND DATE(created_at)=DATE('now')")
    done_today = c.fetchone()[0]
    conn.close()

    msg = (
        f"🌙 *סיכום יומי*\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"✅ הושלמו היום: {done_today} משימות\n"
        f"📋 פתוחות: {open_count} משימות\n\n"
        f"לילה טוב! 💙"
    )
    broadcast(msg)

def due_soon_reminder():
    """Check tasks due in the next hour"""
    tz  = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    soon = (now + timedelta(hours=1)).isoformat()
    now_str = now.isoformat()

    conn = get_db()
    c = conn.cursor()
    c.execute("""
        SELECT id, title, due_date FROM tasks
        WHERE status='open' AND due_date BETWEEN ? AND ?
    """, (now_str, soon))
    rows = c.fetchall()
    conn.close()

    for tid, title, due in rows:
        dt = datetime.fromisoformat(due)
        time_str = dt.strftime("%H:%M")
        msg = f"⏰ *תזכורת!*\nמשימה #{tid}: _{title}_\nמסתיימת ב-{time_str} — עוד שעה!"
        broadcast(msg)

def run_scheduler():
    schedule.every().day.at("07:30").do(morning_briefing)
    schedule.every().day.at("21:00").do(evening_summary)
    schedule.every().hour.at(":00").do(due_soon_reminder)

    while True:
        schedule.run_pending()
        time.sleep(60)

# ─── FLASK WEBHOOK ────────────────────────────────────────────────────────────
@app.route("/webhook", methods=["POST"])
def webhook():
    body   = request.form.get("Body", "").strip()
    sender = request.form.get("From", "")

    response_text = parse_command(body, sender)

    resp = MessagingResponse()
    resp.message(response_text)
    return str(resp)

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "time": datetime.now().isoformat()})

# ─── MAIN ─────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    init_db()
    # Start scheduler in background thread
    scheduler_thread = threading.Thread(target=run_scheduler, daemon=True)
    scheduler_thread.start()
    print("🤖 WhatsApp Bot started!")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
