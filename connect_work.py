"""One-time read-only sign-in for a second (work) Google account. Saves token_work.json."""
import json
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

HERE = Path(__file__).parent
SCOPES = ["https://www.googleapis.com/auth/calendar.readonly", "https://www.googleapis.com/auth/gmail.readonly"]
flow = InstalledAppFlow.from_client_secrets_file(str(HERE / "credentials.json"), SCOPES)
print("A browser window will open: sign in with your WORK account.")
creds = flow.run_local_server(port=0, prompt="consent select_account")
email = build("gmail", "v1", credentials=creds, cache_discovery=False).users().getProfile(userId="me").execute()["emailAddress"]
(HERE / "token_work.json").write_text(creds.to_json())
print(f"Connected work account: {email}")
