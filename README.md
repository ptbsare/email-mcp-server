# MCP Email Server

A Model Context Protocol (MCP) server for email operations (POP3/SMTP with TLS). Allows an LLM like Claude to read, send, and manage emails.

## Quick Start (uvx)

The fastest way to use the Email MCP Server — no clone, no install:

```bash
uvx git+https://github.com/ptbsare/email-mcp-server
```

That's it. The server starts immediately. On first run, uvx caches the package; subsequent launches are instant.

### Environment Variables

The server reads configuration from environment variables or a `.env` file:

| Variable | Required | Default | Description |
|---|---|---|---|
| `EMAIL_USER` | ✅ | — | Your email address (e.g. `you@example.com`) |
| `EMAIL_PASS` | ✅ | — | Your email password or app password |
| `POP3_SERVER` | ✅ | — | POP3 server hostname (e.g. `pop.gmail.com`) |
| `POP3_PORT` | | `995` | POP3 SSL port |
| `SMTP_SERVER` | ✅ | — | SMTP server hostname (e.g. `smtp.gmail.com`) |
| `SMTP_PORT` | | `587` | SMTP port (auto-set to `465` if `SMTP_USE_SSL=true`) |
| `SMTP_USE_SSL` | | `false` | Set to `true` for direct SSL (port 465); `false` for STARTTLS (port 587) |

```dotenv
EMAIL_USER=you@example.com
EMAIL_PASS=your-app-password
POP3_SERVER=pop.example.com
POP3_PORT=995
SMTP_SERVER=smtp.example.com
SMTP_PORT=587
SMTP_USE_SSL=false
```

## Using with Claude Desktop

Add the following to your Claude Desktop config file:

**macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
**Windows:** `%APPDATA%/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "email-mcp-server": {
      "command": "uvx",
      "args": [
        "git+https://github.com/ptbsare/email-mcp-server"
      ],
      "env": {
        "EMAIL_USER": "your-email@example.com",
        "EMAIL_PASS": "your-app-password",
        "POP3_SERVER": "pop.example.com",
        "SMTP_SERVER": "smtp.example.com"
      }
    }
  }
}
```

> **Tip:** You can put credentials in a `.env` file in the working directory instead of the `env` section. The `env` section overrides `.env` values if both are present.

## Features

- **Poll Emails:** List inbox email headers with configurable limit (`pollEmails`)
- **Fetch Full Emails:** Get complete email content by ID, with automatic attachment extraction (`getEmailsById`)
- **Delete Emails:** Remove emails by ID (`deleteEmailsById`)
- **Send Emails:** Send plain text (`sendTextEmail`) or HTML (`sendHtmlEmail`) emails with optional file attachments
- **Secure Connections:** POP3 over SSL (port 995), SMTP with STARTTLS (port 587) or direct SSL (port 465)
- **Attachment Support:** Send local files as attachments; received attachments are auto-saved to `/tmp/email_mcp_attachments/<email_id>/`

## Tools

### `pollEmails(limit=50)`

Poll the inbox for recent email headers. Does NOT download full email bodies — just metadata. Returns newest emails first.

**Parameters:**

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `limit` | `int` | No | `50` | Maximum number of recent emails to return (newest first) |

**Returns:** `list[dict]` — Each dict contains:

| Key | Type | Description |
|---|---|---|
| `id` | `int` | Server-assigned email ID (1-based) |
| `Subject` | `str` | Decoded email subject line |
| `From` | `str` | Decoded sender address |
| `Date` | `str` | Date string from the email header |
| `Message-ID` | `str` | Unique global message identifier |

**Examples:**

```python
# Get the 10 most recent emails
pollEmails(limit=10)

# Get the default (50) most recent emails
pollEmails()
```

---

### `getEmailsById(ids)`

Fetch the full content of one or more emails by their server IDs (obtained from `pollEmails`). Returns headers, body text, and automatically extracts any attachments.

**⚠️ IMPORTANT:** Always call `pollEmails` first to get valid IDs. POP3 IDs are session-specific and may change between connections.

**Parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `ids` | `list[int]` | ✅ | List of 1-based integer email IDs to fetch. Duplicates are auto-deduplicated. |

**Returns:** `list[dict]` — Each dict contains:

| Key | Type | Description |
|---|---|---|
| `id` | `int` | The requested email ID |
| `headers` | `dict` | Decoded headers: `Subject`, `From`, `To`, `Cc`, `Date`, `Content-Type`, `Message-ID` |
| `body` | `str` | Email body (HTML if available, otherwise plain text) |
| `attachments` | `list[dict]` | *(optional)* Present only if the email has attachments (see below) |
| `error` | `str` | *(optional)* Error message if this specific ID failed |

Each attachment dict contains:

| Key | Type | Description |
|---|---|---|
| `filename` | `str` | Original attachment filename |
| `local_path` | `str` | Local file path where the attachment was saved |
| `size` | `int` | File size in bytes |
| `content_type` | `str` | MIME type of the attachment |

Attachments are saved to `/tmp/email_mcp_attachments/<email_id>/`.

**Examples:**

```python
# Fetch a single email
getEmailsById(ids=[1])

# Fetch multiple emails at once
getEmailsById(ids=[1, 3, 5])
```

---

### `deleteEmailsById(ids)`

Permanently delete one or more emails from the server by their IDs. **Use with caution — deletion is irreversible.**

**⚠️ IMPORTANT:** Always call `pollEmails` first to get valid IDs. POP3 IDs are session-specific.

**Parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `ids` | `list[int]` | ✅ | List of 1-based integer email IDs to delete. Duplicates are auto-deduplicated. Invalid or out-of-range IDs are reported in the `failed` result. |

**Returns:** `dict` with:

| Key | Type | Description |
|---|---|---|
| `deleted` | `list[int]` | IDs successfully marked for deletion |
| `failed` | `dict[str, str]` | Map of ID (as string) to error message for IDs that couldn't be deleted |

**Examples:**

```python
# Delete a single email
deleteEmailsById(ids=[5])

# Delete multiple emails
deleteEmailsById(ids=[1, 2, 3])

# Result example:
# {"deleted": [1, 3], "failed": {"2": "Invalid or out-of-range ID (2). Max ID: 1"}}
```

---

### `sendTextEmail(toAddresses, subject, body, attachments=None)`

Send a plain text email to one or more recipients. Optionally attach local files. The sender (From) is automatically set to the configured `EMAIL_USER` — you do NOT need to specify it.

**Parameters:**

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `toAddresses` | `list[str]` | ✅ | — | One or more recipient email addresses. Example: `["alice@example.com"]` or `["alice@example.com", "bob@example.com"]` |
| `subject` | `str` | ✅ | — | Email subject line. Example: `"Meeting notes from today"` |
| `body` | `str` | ✅ | — | Plain text email body. Example: `"Hi Alice, here are the notes..."` |
| `attachments` | `list[str]` | No | `None` | Local file paths to attach. Each path must exist on the server's filesystem. Example: `["/tmp/report.pdf", "/tmp/data.csv"]` |

**Returns:** `{"status": "success"}` on successful send.

**Examples:**

```python
# Simple text email to one person
sendTextEmail(
    toAddresses=["alice@example.com"],
    subject="Hello",
    body="Hi Alice, just checking in."
)

# Email with multiple recipients and attachments
sendTextEmail(
    toAddresses=["alice@example.com", "bob@example.com"],
    subject="Report + Data",
    body="Please find the attached files.",
    attachments=["/tmp/report.pdf", "/tmp/data.csv"]
)
```

---

### `sendHtmlEmail(toAddresses, subject, body, attachments=None)`

Send an HTML-formatted email to one or more recipients. Optionally attach local files. The sender (From) is automatically set to the configured `EMAIL_USER` — you do NOT need to specify it.

**Parameters:**

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `toAddresses` | `list[str]` | ✅ | — | One or more recipient email addresses. Example: `["alice@example.com"]` |
| `subject` | `str` | ✅ | — | Email subject line. Example: `"Weekly Newsletter"` |
| `body` | `str` | ✅ | — | HTML content for the email body. Can include standard HTML tags. Example: `"<h1>Report</h1><p>Sales are <b>up 20%</b>.</p>"` |
| `attachments` | `list[str]` | No | `None` | Local file paths to attach. Example: `["/tmp/chart.png", "/tmp/data.xlsx"]` |

**Returns:** `{"status": "success"}` on successful send.

**Examples:**

```python
# Simple HTML email
sendHtmlEmail(
    toAddresses=["alice@example.com"],
    subject="Weekly Report",
    body="<h1>Report</h1><p>Sales are <b>up 20%</b> this week.</p>"
)

# HTML email with image attachment
sendHtmlEmail(
    toAddresses=["team@example.com"],
    subject="Dashboard",
    body="<p>See attached dashboard screenshot.</p>",
    attachments=["/tmp/dashboard.png"]
)
```

---

## Development Setup

### Prerequisites
- Python 3.12+
- [uv](https://github.com/astral-sh/uv)

### Steps

1. **Clone the repository:**
   ```bash
   git clone https://github.com/ptbsare/email-mcp-server
   cd email-mcp-server
   ```

2. **Install dependencies:**
   ```bash
   uv pip install -e .
   ```

3. **Create `.env` file:**
   ```dotenv
   EMAIL_USER=your-email@example.com
   EMAIL_PASS=your-app-password
   POP3_SERVER=pop.example.com
   SMTP_SERVER=smtp.example.com
   ```

4. **Run the server:**
   ```bash
   uv run main.py
   ```

## Important Notes

- **App Passwords:** If your email provider uses 2FA, generate an App Password for `EMAIL_PASS`
- **Email IDs:** POP3 IDs are session-specific. Call `pollEmails()` before `getEmailsById()` or `deleteEmailsById()`
- **Attachment Storage:** Received attachments are saved to `/tmp/email_mcp_attachments/<email_id>/`. This directory is created automatically.
- **Security:** Never commit your `.env` file — it's already in `.gitignore`

## Project Structure

```
email-mcp-server/
├── main.py              # MCP server entry point (all logic)
├── pyproject.toml       # Package config & dependencies
├── uv.lock              # Dependency lock file
├── .env                 # Credentials (create your own)
├── .gitignore
└── README.md
```

## License

MIT
