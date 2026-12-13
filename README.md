WhatsApp Task Assistant
Category: Personal Project · Automation & AI GitHub: github.com/Thushar14/whatsapp-task-assistant

Short version (for a project card)
A personal assistant you talk to on WhatsApp. It turns casual messages like "meeting tomorrow 5pm" into tasks, sends reminders as WhatsApp messages or phone calls, and finds deadlines in your Gmail and Google Calendar on its own. Built with Claude's tool use and the WhatsApp Cloud API.

Tech: Python · Flask · Claude API (tool use) · WhatsApp Cloud API · Twilio · Google Calendar & Gmail APIs · SQLite · Google Apps Script

Full version (for a project page)
A WhatsApp chatbot that works like a personal assistant for tasks and reminders. You message it the way you'd text a person, and it keeps your to-do list and reminds you on time.

What it does

Natural-language task management: Claude reads messages like "meeting tomorrow 5pm" and uses tools to add, list, update, complete, reopen and delete tasks. It asks follow-up questions when details are missing.
Flexible reminders: "remind me 30 and 10 min before", one-off reminders at a set time, snoozing, and saved default reminder preferences.
Phone-call reminders: an optional Twilio voice call reads the reminder aloud, with a WhatsApp follow-up so a missed call isn't a missed reminder.
Tap-to-reply buttons: WhatsApp interactive buttons for Done, Snooze and reminder choices.
Gmail and Calendar sync: upcoming Google Calendar events become tasks automatically. New Gmail messages are checked by Claude Haiku, which pulls out real deadlines as structured output and skips newsletters, receipts and OTPs. Supports a second work account, with read-only access.
Cost-aware design: a regex fast path answers common messages ("list", "done 3", "snooze 10", "thanks", including Hinglish like "ho gaya") without calling the model. It also uses prompt caching and logs the cost of each message.
Privacy and safety: only allow-listed phone numbers can use the bot, and each user's tools only touch their own data. Email text is treated as data so it can't inject instructions.
Two implementations

Python/Flask server: webhook, SQLite storage and background reminder and sync loops. Runs on Windows or on an Ubuntu server with ngrok.
Google Apps Script port: the same assistant running serverless as an Apps Script web app with time-based triggers. Storage is Script Properties, so there's no server to host.
Tech stack: Python, Flask, Anthropic Claude API (tool use, structured outputs), WhatsApp Business Cloud API (Meta Graph API), Twilio Voice, Google Calendar API, Gmail API, OAuth 2.0, SQLite, Google Apps Script (JavaScript), ngrok.

