import argparse
import os
import sys
import poplib
import smtplib
import email
import mimetypes
import uuid
from email.parser import BytesParser
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email.mime.image import MIMEImage
from email.mime.audio import MIMEAudio
from email.header import decode_header, make_header
from email import encoders
import logging
from pathlib import Path
from typing import List, Dict, Any, Optional

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP


logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')


def parse_args():
    """Parse command-line args. CLI values override env/.env for the same key."""
    parser = argparse.ArgumentParser(
        description="MCP Email Server — POP3/SMTP email operations for LLMs.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
  # Run with env vars / .env file:
  uv run main.py

  # Run with CLI arguments:
  uv run main.py --email-user you@example.com --email-pass yourpassword \\
      --pop3-server pop.example.com --smtp-server smtp.example.com

  # Use direct SSL for SMTP (port 465):
  uv run main.py --email-user you@example.com --email-pass yourpassword \\
      --pop3-server pop.example.com --smtp-server smtp.example.com --smtp-use-ssl
""",
    )
    parser.add_argument("--email-user", dest="email_user", help="Email address / username. Env: EMAIL_USER")
    parser.add_argument("--email-pass", dest="email_pass", help="Email password or app password. Env: EMAIL_PASS")
    parser.add_argument("--pop3-server", dest="pop3_server", help="POP3 server hostname. Env: POP3_SERVER")
    parser.add_argument("--pop3-port", dest="pop3_port", type=int, help="POP3 port. Env: POP3_PORT (default: 995)")
    parser.add_argument("--smtp-server", dest="smtp_server", help="SMTP server hostname. Env: SMTP_SERVER")
    parser.add_argument("--smtp-port", dest="smtp_port", type=int, help="SMTP port. Env: SMTP_PORT (default: 587 or 465)")
    parser.add_argument("--smtp-use-ssl", dest="smtp_use_ssl", action="store_true", default=None,
                        help="Use SMTP_SSL (port 465) instead of STARTTLS. Env: SMTP_USE_SSL")
    parser.add_argument("--log-level", dest="log_level", default=None,
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
                        help="Logging level. Default: INFO")
    parser.add_argument("--allow-send-attachment-path", dest="allow_send_attachment_path", default=None,
                        help="Comma-separated list of directories: outgoing attachments must stay inside one of them. "
                             "Env: EMAIL_MCP_ALLOW_SEND_ATTACHMENT_PATH. Unset/empty = no restriction.")
    parser.add_argument("--deny-send-attachment-path", dest="deny_send_attachment_path", default=None,
                        help="Comma-separated list of paths that outgoing attachments must NOT resolve into. "
                             "Takes precedence over the allow list. Env: EMAIL_MCP_DENY_SEND_ATTACHMENT_PATH.")
    parser.add_argument("--attachment-cache-dir", dest="attachment_cache_dir", default=None,
                        help="Directory where received email attachments are saved (default: /tmp/email_mcp_attachments). "
                             "Env: EMAIL_MCP_ATTACHMENT_CACHE_DIR")
    # Only parse known args so MCP stdio doesn't break on unrelated flags
    args, _ = parser.parse_known_args()
    return args


def load_config(args):
    """Load config from .env, then override with CLI args if provided."""
    load_dotenv()

    def pick(cli_val, env_name, default=None):
        if cli_val is not None:
            return cli_val
        v = os.getenv(env_name)
        return v if v is not None else default

    email_user = pick(args.email_user, "EMAIL_USER")
    email_pass = pick(args.email_pass, "EMAIL_PASS")
    pop3_server = pick(args.pop3_server, "POP3_SERVER")
    pop3_port = pick(args.pop3_port, "POP3_PORT", 995)
    smtp_server = pick(args.smtp_server, "SMTP_SERVER")
    smtp_use_ssl = pick(args.smtp_use_ssl, "SMTP_USE_SSL", False)
    smtp_port = pick(args.smtp_port, "SMTP_PORT", 465 if smtp_use_ssl else 587)

    # Normalize types
    pop3_port = int(pop3_port)
    smtp_port = int(smtp_port)
    if isinstance(smtp_use_ssl, str):
        smtp_use_ssl = smtp_use_ssl.lower() in ("true", "1", "yes", "y", "on")

    return {
        "EMAIL_USER": email_user,
        "EMAIL_PASS": email_pass,
        "POP3_SERVER": pop3_server,
        "POP3_PORT": pop3_port,
        "SMTP_SERVER": smtp_server,
        "SMTP_PORT": smtp_port,
        "SMTP_USE_SSL": smtp_use_ssl,
        "LOG_LEVEL": args.log_level or os.getenv("LOG_LEVEL", "INFO"),
        "EMAIL_MCP_ALLOW_SEND_ATTACHMENT_PATH": pick(
            args.allow_send_attachment_path, "EMAIL_MCP_ALLOW_SEND_ATTACHMENT_PATH"
        ),
        "EMAIL_MCP_DENY_SEND_ATTACHMENT_PATH": pick(
            args.deny_send_attachment_path, "EMAIL_MCP_DENY_SEND_ATTACHMENT_PATH"
        ),
        "EMAIL_MCP_ATTACHMENT_CACHE_DIR": pick(
            args.attachment_cache_dir, "EMAIL_MCP_ATTACHMENT_CACHE_DIR"
        ),
    }


cli_args = parse_args()
_config = load_config(cli_args)

EMAIL_USER = _config["EMAIL_USER"]
EMAIL_PASS = _config["EMAIL_PASS"]
POP3_SERVER = _config["POP3_SERVER"]
POP3_PORT = _config["POP3_PORT"]
SMTP_SERVER = _config["SMTP_SERVER"]
SMTP_USE_SSL = _config["SMTP_USE_SSL"]
SMTP_PORT = _config["SMTP_PORT"]

def _parse_path_list(raw: Optional[str]) -> List[Path]:
    """Parse a comma-separated path list ("" / unset => empty list).

    Entries are stripped, blanks are dropped, "~" is expanded and every entry is
    canonicalised so it can be compared against a resolved attachment path.
    """
    if not raw:
        return []
    paths: List[Path] = []
    for chunk in str(raw).split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        paths.append(Path(chunk).expanduser().resolve())
    return paths


# Optional allow/deny lists for outgoing attachments (comma-separated).
# Both empty/unset => no restriction at all (backwards compatible default).
ALLOW_SEND_ATTACHMENT_PATHS: List[Path] = _parse_path_list(_config.get("EMAIL_MCP_ALLOW_SEND_ATTACHMENT_PATH"))
DENY_SEND_ATTACHMENT_PATHS: List[Path] = _parse_path_list(_config.get("EMAIL_MCP_DENY_SEND_ATTACHMENT_PATH"))
if ALLOW_SEND_ATTACHMENT_PATHS:
    logging.info("Outgoing attachments allowed inside: " + ", ".join(str(p) for p in ALLOW_SEND_ATTACHMENT_PATHS))
if DENY_SEND_ATTACHMENT_PATHS:
    logging.info("Outgoing attachments denied inside: " + ", ".join(str(p) for p in DENY_SEND_ATTACHMENT_PATHS))

if _config["LOG_LEVEL"]:
    logging.getLogger().setLevel(_config["LOG_LEVEL"])

if not all([EMAIL_USER, EMAIL_PASS, POP3_SERVER, SMTP_SERVER]):
    logging.error(
        "Missing required config. Provide via .env file or CLI args:\n"
        "  --email-user, --email-pass, --pop3-server, --smtp-server\n"
        "  Or set EMAIL_USER, EMAIL_PASS, POP3_SERVER, SMTP_SERVER env vars."
    )
    sys.exit(1)


def connect_pop3() -> poplib.POP3_SSL:
    try:
        logging.info(f"Connecting to POP3 server: {POP3_SERVER}:{POP3_PORT}")
        mailbox = poplib.POP3_SSL(POP3_SERVER, POP3_PORT)
        mailbox.user(EMAIL_USER)
        mailbox.pass_(EMAIL_PASS)
        logging.info("POP3 connection successful.")
        return mailbox
    except Exception as e:
        logging.error(f"POP3 connection failed: {e}")
        raise ConnectionError(f"Failed to connect to POP3 server: {e}")

def connect_smtp() -> smtplib.SMTP:
    try:
        if SMTP_USE_SSL:
            logging.info(f"Connecting to SMTP server using SMTP_SSL: {SMTP_SERVER}:{SMTP_PORT}")
            server = smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT)
            server.login(EMAIL_USER, EMAIL_PASS)
            logging.info("SMTP_SSL connection successful.")
        else:
            logging.info(f"Connecting to SMTP server using STARTTLS: {SMTP_SERVER}:{SMTP_PORT}")
            server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(EMAIL_USER, EMAIL_PASS)
            logging.info("STARTTLS connection successful.")
        return server
    except Exception as e:
        logging.error(f"SMTP connection failed (SSL={SMTP_USE_SSL}): {e}")
        raise ConnectionError(f"Failed to connect to SMTP server (SSL={SMTP_USE_SSL}): {e}")

def decode_email_header(header_value: Optional[str]) -> str:
    if header_value is None:
        return ""
    try:
        decoded_parts = decode_header(header_value)
        header_str = ""
        for part, encoding in decoded_parts:
            if isinstance(part, bytes):
                try:
                    header_str += part.decode(encoding or 'utf-8', errors='replace')
                except LookupError:
                    header_str += part.decode('utf-8', errors='replace')
            else:
                header_str += part
        return header_str
    except Exception as e:
        logging.warning(f"Could not decode header '{header_value}': {e}")
        return str(header_value)


def parse_email_message(raw_email_bytes: List[bytes]) -> Dict[str, Any]:
    parser = BytesParser()
    msg = parser.parsebytes(b'\r\n'.join(raw_email_bytes))

    headers = {
        "Subject": decode_email_header(msg.get("Subject")),
        "From": decode_email_header(msg.get("From")),
        "To": decode_email_header(msg.get("To")),
        "Cc": decode_email_header(msg.get("Cc")),
        "Date": msg.get("Date"),
        "Content-Type": msg.get("Content-Type"),
        "Message-ID": msg.get("Message-ID"),
    }

    body = ""
    html_body = None
    plain_body = None

    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            content_disposition = str(part.get("Content-Disposition"))

            if "attachment" in content_disposition.lower():
                continue

            if part.get_filename():
                continue

            if part.get_payload(decode=True):
                charset = part.get_content_charset() or 'utf-8'
                try:
                    part_payload = part.get_payload(decode=True).decode(charset, errors='replace')
                except LookupError:
                    part_payload = part.get_payload(decode=True).decode('utf-8', errors='replace')

                if content_type == "text/html":
                    html_body = part_payload
                elif content_type == "text/plain":
                    plain_body = part_payload

    else:
        if msg.get_payload(decode=True):
            charset = msg.get_content_charset() or 'utf-8'
            try:
                plain_body = msg.get_payload(decode=True).decode(charset, errors='replace')
            except LookupError:
                plain_body = msg.get_payload(decode=True).decode('utf-8', errors='replace')

    body = html_body if html_body is not None else plain_body if plain_body is not None else ""

    return {"headers": headers, "body": body}



# Directory for caching downloaded email attachments
# Configurable via EMAIL_MCP_ATTACHMENT_CACHE_DIR / --attachment-cache-dir.
ATTACHMENT_CACHE_DIR = Path(
    str(_config.get("EMAIL_MCP_ATTACHMENT_CACHE_DIR") or "").strip() or "/tmp/email_mcp_attachments"
).expanduser().resolve()
try:
    ATTACHMENT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
except OSError as e:
    logging.error(f"Cannot create attachment cache directory {ATTACHMENT_CACHE_DIR}: {e}")
    sys.exit(1)
logging.info(f"Attachment cache directory: {ATTACHMENT_CACHE_DIR}")

mcp = FastMCP("email-mcp-server")


def _guess_mime_type(filename: str) -> tuple:
    """Guess the MIME type and subtype of a file."""
    ctype, encoding = mimetypes.guess_type(filename)
    if ctype is None or encoding is not None:
        ctype = 'application/octet-stream'
    maintype, subtype = ctype.split('/', 1)
    return maintype, subtype


def _resolve_attachment_path(file_path: str) -> Path:
    """Resolve a caller-supplied attachment path and enforce the optional allow/deny lists.

    The canonical (symlink-resolved) path is checked against the deny list first, so a
    path that matches both lists is always rejected. It is then required to live inside
    at least one allow-list entry. With both lists empty/unset, any readable file path
    is accepted (default, backwards compatible).
    """
    if not isinstance(file_path, str) or not file_path.strip():
        raise ValueError("Attachment path must be a non-empty string.")
    if "\x00" in file_path:
        raise ValueError("Attachment path contains a null byte.")

    path = Path(file_path).expanduser()
    try:
        resolved = path.resolve()
    except OSError as e:
        raise ValueError(f"Attachment path cannot be resolved: {file_path}") from e

    # Deny list wins over the allow list.
    for denied in DENY_SEND_ATTACHMENT_PATHS:
        if resolved.is_relative_to(denied):
            raise ValueError(f"Attachment path is inside a denied path {denied}: {file_path}")

    if ALLOW_SEND_ATTACHMENT_PATHS and not any(
        resolved.is_relative_to(allowed) for allowed in ALLOW_SEND_ATTACHMENT_PATHS
    ):
        allowed_desc = ", ".join(str(p) for p in ALLOW_SEND_ATTACHMENT_PATHS)
        raise ValueError(
            f"Attachment path is outside the allowed directories [{allowed_desc}]: {file_path}"
        )
    return resolved


def _build_attachment_mime(file_path: str) -> MIMEBase:
    """Build a MIME object from a local file path for use as an attachment."""
    path = _resolve_attachment_path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Attachment file not found: {file_path}")
    if not path.is_file():
        raise ValueError(f"Attachment path is not a file: {file_path}")

    maintype, subtype = _guess_mime_type(str(path))

    with open(path, 'rb') as fp:
        file_data = fp.read()

    if maintype == 'text':
        part = MIMEText(file_data.decode('utf-8', errors='replace'), _subtype=subtype)
    elif maintype == 'image':
        part = MIMEImage(file_data, _subtype=subtype)
    elif maintype == 'audio':
        part = MIMEAudio(file_data, _subtype=subtype)
    else:
        part = MIMEBase(maintype, subtype)
        part.set_payload(file_data)
        encoders.encode_base64(part)

    part.add_header(
        'Content-Disposition',
        'attachment',
        filename=path.name,
    )
    return part


def _extract_attachments(msg, email_id: int) -> List[Dict[str, str]]:
    """Extract attachments from a parsed email message and save to cache dir.
    Returns a list of dicts with 'filename' and 'local_path'.
    """
    attachments = []
    if not msg.is_multipart():
        return attachments

    # Create a per-email subdirectory to avoid name collisions
    email_cache_dir = ATTACHMENT_CACHE_DIR / str(email_id)
    email_cache_dir.mkdir(parents=True, exist_ok=True)

    for part in msg.walk():
        content_disposition = str(part.get("Content-Disposition", ""))
        if "attachment" not in content_disposition.lower():
            # Also check for inline with filename
            if not part.get_filename():
                continue

        filename = part.get_filename()
        if filename:
            filename = decode_email_header(filename)

        # Never trust the filename from the email: keep only the basename so that
        # "..", absolute paths and Windows-style separators cannot escape the cache dir.
        safe_name = Path(str(filename or "").replace("\\", "/")).name
        if safe_name in ("", ".", ".."):
            # Generate a fallback filename
            maintype = part.get_content_maintype()
            ext = mimetypes.guess_extension(part.get_content_type()) or '.bin'
            safe_name = f"unnamed_{uuid.uuid4().hex[:8]}{ext}"
            if filename:
                logging.warning(f"Unusable attachment filename {filename!r}, saving as {safe_name!r}")
        elif filename and safe_name != filename:
            logging.warning(f"Attachment filename {filename!r} contains path components, using {safe_name!r}")
        filename = safe_name

        # Defense in depth: the final path must stay inside this email's cache dir
        save_path = (email_cache_dir / filename).resolve()
        if not save_path.is_relative_to(email_cache_dir.resolve()):
            logging.warning(f"Skipping attachment with unsafe path: {filename!r}")
            continue

        # Avoid overwriting if same filename appears twice
        counter = 1
        while save_path.exists():
            stem = Path(filename).stem
            suffix = Path(filename).suffix
            save_path = email_cache_dir / f"{stem}_{counter}{suffix}"
            counter += 1

        payload = part.get_payload(decode=True)
        if payload is None:
            continue

        with open(save_path, 'wb') as f:
            f.write(payload)

        attachments.append({
            "filename": filename,
            "local_path": str(save_path),
            "size": len(payload),
            "content_type": part.get_content_type(),
        })
        logging.info(f"Saved attachment: {save_path} ({len(payload)} bytes)")

    return attachments


@mcp.tool(description="List recent email headers (no body). Returns newest first. Use this first to get IDs for getEmailsById/deleteEmailsById.")
def pollEmails(limit: int = 50) -> List[Dict[str, Any]]:
    """List recent email headers from inbox.

    Args:
        limit: Max emails to return, newest first. Default 50.

    Returns:
        [{"id": int, "Subject": str, "From": str, "Date": str, "Message-ID": str}]
    """
    results = []
    mailbox = None
    try:
        mailbox = connect_pop3()
        num_messages = len(mailbox.list()[1])
        logging.info(f"Found {num_messages} emails on server, limit={limit}.")

        # POP3 IDs: 1 = oldest, num_messages = newest. We want newest first.
        start = max(1, num_messages - limit + 1)
        for i in range(num_messages, start - 1, -1):
            try:
                raw_header_lines = mailbox.top(i, 0)[1]
                parser = BytesParser()
                msg = parser.parsebytes(b'\r\n'.join(raw_header_lines))
                results.append({
                    "id": i,
                    "Subject": decode_email_header(msg.get("Subject")),
                    "From": decode_email_header(msg.get("From")),
                    "Date": msg.get("Date"),
                    "Message-ID": msg.get("Message-ID"),
                })
            except Exception as e:
                 logging.warning(f"Could not process header for email ID {i}: {e}")
                 results.append({
                    "id": i,
                    "error": f"Failed to parse headers for email {i}: {str(e)}"
                 })
        return results
    except Exception as e:
        logging.error(f"pollEmails tool failed: {e}")
        raise Exception(f"Failed to poll emails: {e}") from e
    finally:
        if mailbox:
            try:
                mailbox.quit()
                logging.info("POP3 connection closed after pollEmails.")
            except Exception as e:
                logging.warning(f"Error closing POP3 connection after pollEmails: {e}")


@mcp.tool(description=f"Fetch full email content (headers + body) by IDs from pollEmails. Attachments auto-saved to {ATTACHMENT_CACHE_DIR}/<id>/. Call pollEmails first.")
def getEmailsById(ids: List[int]) -> List[Dict[str, Any]]:
    """Fetch full email content by server IDs.

    Args:
        ids: List of 1-based email IDs from pollEmails(). Example: [1, 3, 5]

    Returns:
        [{"id": int, "headers": dict, "body": str, "attachments": [{"filename": str, "local_path": str, "size": int, "content_type": str}]}]
    """
    results = []
    mailbox = None
    if not isinstance(ids, list):
        raise ValueError("Input 'ids' must be a list of integers.")

    try:
        mailbox = connect_pop3()
        num_messages = len(mailbox.list()[1])
        processed_ids = set()

        for requested_id in ids:
            if requested_id in processed_ids: continue

            if not isinstance(requested_id, int) or not (1 <= requested_id <= num_messages):
                logging.warning(f"Invalid or out-of-range email ID requested: {requested_id}")
                results.append({"id": requested_id, "error": f"Invalid or out-of-range ID ({requested_id}). Max ID: {num_messages}"})
                processed_ids.add(requested_id)
                continue

            try:
                logging.info(f"Fetching email ID: {requested_id}")
                raw_email_lines = mailbox.retr(requested_id)[1]
                parsed_email = parse_email_message(raw_email_lines)

                # Also parse the full message for attachment extraction
                full_msg = BytesParser().parsebytes(b'\r\n'.join(raw_email_lines))
                attachments = _extract_attachments(full_msg, requested_id)

                entry = {
                    "id": requested_id,
                    "headers": parsed_email["headers"],
                    "body": parsed_email["body"],
                }
                if attachments:
                    entry["attachments"] = attachments

                results.append(entry)
            except Exception as e:
                logging.warning(f"Could not retrieve or parse email ID {requested_id}: {e}")
                results.append({
                    "id": requested_id,
                    "error": f"Failed to retrieve or parse email {requested_id}: {str(e)}"
                })
            processed_ids.add(requested_id)

        return results
    except Exception as e:
        logging.error(f"getEmailsById tool failed: {e}")
        raise Exception(f"Failed to get emails by ID: {e}") from e
    finally:
        if mailbox:
            try:
                mailbox.quit()
                logging.info("POP3 connection closed after getEmailsById.")
            except Exception as e:
                logging.warning(f"Error closing POP3 connection after getEmailsById: {e}")


@mcp.tool(description="Permanently delete emails by IDs. Irreversible. Call pollEmails first.")
def deleteEmailsById(ids: List[int]) -> Dict[str, Any]:
    """Delete emails from server by IDs.

    Args:
        ids: List of 1-based email IDs from pollEmails(). Example: [1, 2, 3]

    Returns:
        {"deleted": [int], "failed": {"id": "error msg"}}
    """
    mailbox = None
    deleted_ids = []
    failed_ids = {}
    if not isinstance(ids, list):
        raise ValueError("Input 'ids' must be a list of integers.")

    try:
        mailbox = connect_pop3()
        num_messages = len(mailbox.list()[1])
        processed_ids = set()

        for requested_id in ids:
             if requested_id in processed_ids: continue

             if not isinstance(requested_id, int) or not (1 <= requested_id <= num_messages):
                 logging.warning(f"Invalid or out-of-range email ID requested for deletion: {requested_id}")
                 failed_ids[str(requested_id)] = f"Invalid or out-of-range ID ({requested_id}). Max ID: {num_messages}"
                 processed_ids.add(requested_id)
                 continue

             try:
                 logging.info(f"Marking email ID {requested_id} for deletion.")
                 mailbox.dele(requested_id)
                 deleted_ids.append(requested_id)
             except Exception as e:
                 logging.warning(f"Failed to mark email ID {requested_id} for deletion: {e}")
                 failed_ids[str(requested_id)] = str(e)
             processed_ids.add(requested_id)

        return {"deleted": deleted_ids, "failed": failed_ids}
    except Exception as e:
        logging.error(f"deleteEmailsById tool failed: {e}")
        raise Exception(f"Failed to delete emails by ID: {e}") from e
    finally:
        if mailbox:
            try:
                mailbox.quit()
                logging.info("POP3 connection closed, deletions committed.")
            except Exception as e:
                logging.warning(f"Error closing POP3 connection (deletion might be incomplete): {e}")


@mcp.tool(description="Send a plain text email. Attachments: list of local file paths like ['/tmp/file.pdf'].")
def sendTextEmail(toAddresses: List[str], subject: str, body: str, attachments: Optional[List[str]] = None) -> Dict[str, str]:
    """Send a plain text email.

    Args:
        toAddresses: Recipients. Example: ["alice@example.com", "bob@example.com"]
        subject: Subject line. Example: "Meeting notes"
        body: Plain text body. Example: "Hi Alice, here are the notes..."
        attachments: Local file paths to attach. Example: ["/tmp/report.pdf"]

    Returns:
        {"status": "success"}
    """
    if not isinstance(toAddresses, list) or not toAddresses:
        raise ValueError("Input 'toAddresses' must be a non-empty list.")

    server = None
    try:
        from_address = EMAIL_USER

        if attachments:
            msg = MIMEMultipart()
            msg['Subject'] = make_header(decode_header(subject))
            msg['From'] = from_address
            msg['To'] = ', '.join(toAddresses)
            msg.attach(MIMEText(body, 'plain', 'utf-8'))

            for file_path in attachments:
                part = _build_attachment_mime(file_path)
                msg.attach(part)
                logging.info(f"Attached file: {file_path}")
        else:
            msg = MIMEText(body, 'plain', 'utf-8')
            msg['Subject'] = make_header(decode_header(subject))
            msg['From'] = from_address
            msg['To'] = ', '.join(toAddresses)

        server = connect_smtp()
        server.sendmail(from_address, toAddresses, msg.as_string())
        logging.info(f"Text email sent successfully to {', '.join(toAddresses)}")
        return {"status": "success"}
    except Exception as e:
        logging.error(f"sendTextEmail tool failed: {e}")
        raise Exception(f"Failed to send text email: {e}") from e
    finally:
        if server:
            try:
                server.quit()
                logging.info("SMTP connection closed after sendTextEmail.")
            except Exception as e:
                 logging.warning(f"Error closing SMTP connection after sendTextEmail: {e}")


@mcp.tool(description="Send an HTML email. Attachments: list of local file paths like ['/tmp/file.png'].")
def sendHtmlEmail(toAddresses: List[str], subject: str, body: str, attachments: Optional[List[str]] = None) -> Dict[str, str]:
    """Send an HTML email.

    Args:
        toAddresses: Recipients. Example: ["alice@example.com", "bob@example.com"]
        subject: Subject line. Example: "Weekly Report"
        body: HTML content. Example: "<h1>Report</h1><p>Sales up <b>20%</b>.</p>"
        attachments: Local file paths to attach. Example: ["/tmp/chart.png"]

    Returns:
        {"status": "success"}
    """
    if not isinstance(toAddresses, list) or not toAddresses:
        raise ValueError("Input 'toAddresses' must be a non-empty list.")

    server = None
    try:
        from_address = EMAIL_USER

        if attachments:
            msg = MIMEMultipart()
            msg['Subject'] = make_header(decode_header(subject))
            msg['From'] = from_address
            msg['To'] = ', '.join(toAddresses)
            msg.attach(MIMEText(body, 'html', 'utf-8'))

            for file_path in attachments:
                part = _build_attachment_mime(file_path)
                msg.attach(part)
                logging.info(f"Attached file: {file_path}")
        else:
            msg = MIMEMultipart('alternative')
            msg['Subject'] = make_header(decode_header(subject))
            msg['From'] = from_address
            msg['To'] = ', '.join(toAddresses)
            msg.attach(MIMEText(body, 'html', 'utf-8'))

        server = connect_smtp()
        server.sendmail(from_address, toAddresses, msg.as_string())
        logging.info(f"HTML email sent successfully to {', '.join(toAddresses)}")
        return {"status": "success"}
    except Exception as e:
        logging.error(f"sendHtmlEmail tool failed: {e}")
        raise Exception(f"Failed to send HTML email: {e}") from e
    finally:
        if server:
            try:
                server.quit()
                logging.info("SMTP connection closed after sendHtmlEmail.")
            except Exception as e:
                 logging.warning(f"Error closing SMTP connection after sendHtmlEmail: {e}")


if __name__ == "__main__":
    logging.info(f"Starting MCP Email Server (FastMCP) '{mcp.name}'...")
    logging.info(f"  POP3: {POP3_SERVER}:{POP3_PORT}  SMTP: {SMTP_SERVER}:{POP3_PORT} (SSL={SMTP_USE_SSL})")
    mcp.run(transport='stdio')
    logging.info("MCP Email Server stopped.")


def main():
    """Entry point for uvx / command-line execution."""
    logging.info(f"Starting MCP Email Server (FastMCP) '{mcp.name}'...")
    logging.info(f"  POP3: {POP3_SERVER}:{POP3_PORT}  SMTP: {SMTP_SERVER}:{SMTP_PORT} (SSL={SMTP_USE_SSL})")
    mcp.run(transport='stdio')
