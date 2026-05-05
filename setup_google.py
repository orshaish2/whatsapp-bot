"""
Run this ONCE locally to authenticate with Google Calendar.
After running, upload the generated token.json to Render.
"""
from google_auth_oauthlib.flow import InstalledAppFlow
import json

SCOPES = ["https://www.googleapis.com/auth/calendar"]

def setup():
    print("🔑 Google Calendar Setup")
    print("=" * 40)
    print("1. Make sure credentials.json is in this folder")
    print("2. A browser will open — approve access")
    print("3. token.json will be created — keep it safe!\n")

    flow = InstalledAppFlow.from_client_secrets_file("credentials.json", SCOPES)
    creds = flow.run_local_server(port=0)

    with open("token.json", "w") as f:
        f.write(creds.to_json())

    print("\n✅ Done! token.json created.")
    print("📤 Upload token.json to your Render environment as a secret file.")

if __name__ == "__main__":
    setup()
