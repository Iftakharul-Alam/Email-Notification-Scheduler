# Email Notification Scheduler

Project 013 / 180 — Python Fundamentals & Automation.

A local Tkinter email scheduler using SQLite and Python's standard-library SMTP client. Supports one-time, daily, weekly and monthly emails, editing, cancellation, manual retry, CSV export, and SMTP testing.

## Requirements

- Python 3.10+
- Tkinter (included with most Windows/macOS Python distributions; on some Linux systems install `python3-tk`)
- Internet access and credentials for an SMTP server

## Configure SMTP

**PowerShell** (run in the same terminal before launching):

```powershell
$env:SMTP_HOST="smtp.gmail.com"
$env:SMTP_PORT="587"
$env:SMTP_SECURITY="starttls"
$env:SMTP_USER="you@gmail.com"
$env:SMTP_PASSWORD="your-app-password"
$env:SMTP_FROM="you@gmail.com"
python email_notification_scheduler.py
```

**macOS / Linux**:

```bash
export SMTP_HOST='smtp.gmail.com'
export SMTP_PORT='587'
export SMTP_SECURITY='starttls'
export SMTP_USER='you@gmail.com'
export SMTP_PASSWORD='your-app-password'
export SMTP_FROM='you@gmail.com'
python3 email_notification_scheduler.py
```

For Gmail, an App Password may be available with two-step verification; use the SMTP credentials supported by your email provider. For other SMTP servers, change the host, port and security mode. Do not commit credentials to GitHub.

## Usage

1. Launch the program and click **Test SMTP**.
2. Open **Compose / Edit**, enter recipients, subject, message, future local date/time, and recurrence.
3. Click **Save Schedule**, then **Start**.
4. Keep the application open and your computer awake.
5. Manage jobs on **Dashboard**; export metadata with **Export CSV**.

## Important behavior

- Times are in your **computer's local timezone**. Changing system timezone can alter delivery timing.
- The scheduler starts paused so no saved job is sent unexpectedly at launch.
- Failed jobs are **not automatically retried**. Select one and choose Retry after checking the recipient's inbox.
- SMTP acceptance does not guarantee final inbox delivery.
- If the program is interrupted while sending, a job is marked **failed / delivery uncertain** to avoid silent duplicates.
- Repeating tasks skip missed occurrences rather than sending a backlog.
- Data is stored in `scheduler.db` beside the script; message bodies are stored in plaintext in this database. Protect the file accordingly.
- SMTP passwords are read from environment variables; they are never stored in the database.
- Use only for consent-based, legitimate notifications, not unsolicited bulk email.

## Security and reliability notes

This is an educational desktop scheduler, not a production delivery service. For reliable 24/7 delivery, use a hosted worker and an email provider's transactional API with idempotency controls. SMTP failures and unexpected shutdowns can create uncertain delivery outcomes.

## License

MIT — see LICENSE.
