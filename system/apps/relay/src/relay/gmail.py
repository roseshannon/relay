"""Gmail, through the user's connected account (latchkey injects the sign-in; no token is stored here).

What comes in: inbox conversations from the last 30 days. Each thread's full Gmail response is kept as it came,
under DATA_DIR/gmail/raw/, and each Relay conversation links back to Gmail. Archiving in Relay archives in Gmail
(removes the Inbox label); replies are sent as you, threaded under the original.
"""

from __future__ import annotations

import base64
import hashlib
import concurrent.futures
import html
import json
import re
import subprocess
import threading
import time
import urllib.parse
from email.utils import getaddresses, parseaddr
from pathlib import Path

WINDOW_DAYS = 30
API = "https://gmail.googleapis.com/gmail/v1/users/me"
CATEGORIES = {"CATEGORY_PROMOTIONS": "Promotions", "CATEGORY_SOCIAL": "Social", "CATEGORY_UPDATES": "Updates", "CATEGORY_FORUMS": "Forums"}
_ASKS = re.compile(r"\?|\b(can you|could you|would you|please|let me know|thoughts|any chance|lmk|sign[- ]off|approve|confirm|rsvp)\b", re.I)
_DEADLINE = re.compile(r"\b(asap|urgent|today|tonight|eod|end of (the )?day|by (tomorrow|monday|tuesday|wednesday|thursday|friday|noon|\d{1,2}(:\d\d)? ?(am|pm)))\b", re.I)


class GmailError(RuntimeError):
    pass


def _b64d(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _strip_html(h: str) -> str:
    h = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", h)
    return html.unescape(re.sub(r"<[^>]+>", " ", h))


def _body(payload: dict) -> tuple[str, str]:
    """(plain text, html) of a message, searching nested parts."""
    plain, rich = "", ""
    stack = [payload]
    while stack:
        p = stack.pop()
        mime, data = p.get("mimeType", ""), (p.get("body") or {}).get("data")
        if data and mime == "text/plain" and not plain:
            plain = _b64d(data)
        elif data and mime == "text/html" and not rich:
            rich = _b64d(data)
        stack.extend(reversed(p.get("parts") or []))
    return plain, rich


def _clean_text(t: str) -> str:
    # Drop the quoted history under "On ... wrote:", since earlier messages already appear in the thread.
    t = re.split(r"\n\s*On .{0,200}?wrote:\s*\n", t, maxsplit=1)[0]
    t = "\n".join(l for l in t.splitlines() if not l.startswith(">"))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t ]+", " ", t)).strip()


class GmailSync:
    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "gmail"
        self.lock = threading.Lock()
        self.running = False
        self.last_error: str | None = None
        self.me = ""

    @staticmethod
    def accounts() -> list[str]:
        """Every Google account connected for Gmail in Imbue Studio ('' means the one unnamed account)."""
        out = subprocess.run(["latchkey", "services", "info", "google-gmail"], capture_output=True, text=True).stdout
        try:
            names = list((json.loads(out).get("credentials") or {}).keys())
        except ValueError:
            names = []
        return names or [""]

    def api(self, path: str, post: dict | None = None, raw_name: str | None = None, account: str = "") -> dict:
        argv = ["latchkey"] + (["--account", account] if account else []) + ["curl", "-s", "--max-time", "40", API + path]
        if post is not None:
            argv[-1:-1] = ["-X", "POST", "-H", "Content-Type: application/json", "-d", json.dumps(post)]
        for attempt in range(6):
            out = subprocess.run(argv, capture_output=True, text=True).stdout
            try:
                data = json.loads(out)
            except ValueError as exc:
                raise GmailError("Gmail sent something unexpected") from exc
            # Google limits requests per minute; wait and try again rather than failing the whole sync.
            err = data.get("error") if isinstance(data, dict) else None
            if isinstance(err, dict) and (err.get("code") == 429 or "quota" in str(err.get("message", "")).lower()) and attempt < 5:
                time.sleep(min(60, 5 * 2 ** attempt))
                continue
            break
        if isinstance(data, dict) and data.get("latchkeyError"):
            raise GmailError("Gmail isn't connected (or the connection was turned off in Imbue Studio).")
        if isinstance(data, dict) and "error" in data:
            err = data["error"]
            raise GmailError(f"Gmail said: {err.get('message') if isinstance(err, dict) else err}")
        if raw_name:
            d = self.dir / "raw"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{raw_name}.json").write_text(out, encoding="utf-8")
        return data

    def sync(self) -> dict:
        with self.lock:
            if self.running:
                return {"started": False}
            self.running = True
        try:
            r = self._sync()
            self.last_error = None
            return r
        except GmailError as exc:
            self.last_error = str(exc)
            raise
        finally:
            self.running = False

    def _sync(self) -> dict:
        self.dir.mkdir(parents=True, exist_ok=True)
        out, mes, errors = [], [], []
        accounts = self.accounts()
        for acct in accounts:
            try:
                out += self._sync_account(acct, len(accounts) > 1)
                mes.append(self.me)
            except GmailError as exc:
                errors.append(f"{acct or 'Gmail'}: {exc}")
        if errors and not mes:
            raise GmailError("; ".join(errors))
        out.sort(key=lambda x: -x["time"])
        (self.dir / "messages.json").write_text(json.dumps({"messages": out, "synced_at": time.time(), "me": mes[0] if mes else "", "accounts": mes,
                                                            "partial_errors": errors}), encoding="utf-8")
        return {"started": True, "count": len(out)}

    def _sync_account(self, acct: str, several: bool) -> list[dict]:
        self.me = self.api("/profile", account=acct)["emailAddress"].lower()
        q = urllib.parse.quote(f"in:inbox newer_than:{WINDOW_DAYS}d")
        ids, token = [], None
        for _ in range(10):
            page = self.api(f"/threads?q={q}&maxResults=500" + (f"&pageToken={token}" if token else ""), account=acct)
            ids += page.get("threads", [])
            token = page.get("nextPageToken")
            if not token:
                break

        # A thread whose latest change (historyId) matches the copy already kept is reused, not refetched.
        def fetch(t: dict) -> dict:
            kept = self.dir / "raw" / f"thread-{t['id']}.json"
            if kept.exists():
                old = json.loads(kept.read_text(encoding="utf-8"))
                if old.get("historyId") == t.get("historyId"):
                    return old
            return self.api(f"/threads/{t['id']}?format=full", raw_name=f"thread-{t['id']}", account=acct)

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            threads = list(pool.map(fetch, ids))
        msgs = [self._to_message(t) for t in threads if t.get("messages")]
        for m in msgs:
            m["account"] = self.me
            m["gmail"]["account"] = acct
            # With several accounts, each place says which account it belongs to ("you@x.com · Inbox").
            if several:
                m["channel"] = f"{self.me} · {m['channel']}"
            m["gmail"]["link"] = f"https://mail.google.com/mail/u/{urllib.parse.quote(self.me)}/#inbox/{m['gmail']['threadId']}"
        return msgs

    def _to_message(self, t: dict) -> dict:
        msgs = t["messages"]
        hdr = lambda m, name: next((h["value"] for h in m["payload"].get("headers", []) if h["name"].lower() == name), "")
        is_me = lambda m: parseaddr(hdr(m, "from"))[1].lower() == self.me
        last = msgs[-1]
        lastother = next((m for m in reversed(msgs) if not is_me(m)), last)
        name, email = parseaddr(hdr(lastother, "from"))
        labels = {l for m in msgs for l in m.get("labelIds", [])}
        category = next((v for k, v in CATEGORIES.items() if k in labels), "Inbox")
        bulk = category != "Inbox" or bool(hdr(lastother, "list-unsubscribe") or hdr(lastother, "list-id")) or bool(re.search(r"no-?reply", email, re.I))
        recipients = [a.lower() for _, a in getaddresses([hdr(lastother, "to"), hdr(lastother, "cc")])]
        direct = not bulk and self.me in recipients
        subject = hdr(msgs[0], "subject") or "(no subject)"

        def text_of(m):
            plain, rich = _body(m["payload"])
            return _clean_text(plain or _strip_html(rich)) or html.unescape(m.get("snippet", ""))

        body_other = text_of(lastother)
        # Marketing mail that never set the mailing-list headers still says "unsubscribe" in its footer.
        if re.search(r"\bunsubscribe\b", body_other, re.I):
            bulk, direct = True, False
        # Only the opening of the latest message counts, so a question buried in a footer or a long quote doesn't.
        last_text = subject + "\n" + body_other[:800]
        needs = direct and not is_me(last) and bool(_ASKS.search(last_text))
        deadline = needs and _DEADLINE.search(last_text)
        unsub = hdr(lastother, "list-unsubscribe")
        return {
            "id": "gmail:" + t["id"], "connector": "gmail", "source": "email", "channel": category,
            "direct": direct, "needsReply": needs, "urgent": f"Says “{deadline[0]}”" if deadline else None,
            "address": email.lower(), "from": name or email, "subject": subject, "time": int(last["internalDate"]),
            "unread": "UNREAD" in labels, "important": "IMPORTANT" in labels and not bulk, "summary": "",
            "thread": [{"from": "Me" if is_me(m) else (parseaddr(hdr(m, "from"))[0] or parseaddr(hdr(m, "from"))[1]), "me": is_me(m),
                        "gid": m["id"], "html": bool(_body(m["payload"])[1]),
                        "body": text_of(m), "time": int(m["internalDate"])} for m in msgs],
            "gmail": {"threadId": t["id"], "replyTo": hdr(lastother, "reply-to") or hdr(lastother, "from"),
                      "messageId": hdr(lastother, "message-id"), "references": hdr(lastother, "references"),
                      "unsubscribe": unsub, "link": f"https://mail.google.com/mail/u/0/#inbox/{t['id']}"},
        }

    def load(self) -> dict:
        p = self.dir / "messages.json"
        store = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"messages": [], "synced_at": None}
        return {**store, "syncing": self.running, "error": self.last_error}

    # ---------- actions ----------
    def modify(self, thread_id: str, add: list[str] | None = None, remove: list[str] | None = None, account: str = "") -> None:
        self.api(f"/threads/{thread_id}/modify", post={"addLabelIds": add or [], "removeLabelIds": remove or []}, account=account)

    def reply(self, g: dict, subject: str, text: str) -> None:
        def enc(s: str) -> str:
            return base64.b64encode(s.encode()).decode()
        subj = subject if re.match(r"(?i)^re:", subject) else "Re: " + subject
        lines = [f"To: {g['replyTo']}", f"Subject: =?UTF-8?B?{enc(subj)}?="]
        if g.get("messageId"):
            lines += [f"In-Reply-To: {g['messageId']}", f"References: {(g.get('references', '') + ' ' + g['messageId']).strip()}"]
        lines += ["MIME-Version: 1.0", 'Content-Type: text/plain; charset="UTF-8"', "Content-Transfer-Encoding: base64", "", enc(text)]
        raw = base64.urlsafe_b64encode("\r\n".join(lines).encode()).decode().rstrip("=")
        self.api("/messages/send", post={"raw": raw, "threadId": g["threadId"]}, account=g.get("account", ""))


# ---------- showing an email the way it was designed ----------
def _find_parts(payload: dict) -> tuple[str, dict]:
    """(html, {content-id: part}) for one message."""
    html, inline, stack = "", {}, [payload]
    while stack:
        p = stack.pop()
        headers = {h["name"].lower(): h["value"] for h in p.get("headers", [])}
        cid = headers.get("content-id", "").strip("<>")
        if cid:
            inline[cid] = p
        if p.get("mimeType") == "text/html" and (p.get("body") or {}).get("data") and not html:
            html = _b64d(p["body"]["data"])
        stack.extend(p.get("parts") or [])
    return html, inline


def email_html(sync: "GmailSync", thread_id: str, msg_id: str, account: str) -> str | None:
    """The email's own HTML, with embedded images pointed at Relay so they show."""
    import re as _re  # noqa: PLC0415

    kept = sync.dir / "raw" / f"thread-{thread_id}.json"
    if not kept.exists():
        return None
    thread = json.loads(kept.read_text(encoding="utf-8"))
    msg = next((m for m in thread.get("messages", []) if m.get("id") == msg_id), None)
    if not msg:
        return None
    html, inline = _find_parts(msg["payload"])
    if not html:
        return None

    def cid_url(m: "_re.Match") -> str:
        part = inline.get(m.group(1))
        if not part:
            return m.group(0)
        body = part.get("body") or {}
        mime = part.get("mimeType", "image/png")
        if body.get("data"):
            return f"data:{mime};base64," + base64.b64encode(base64.urlsafe_b64decode(body["data"] + "==")).decode()
        if body.get("attachmentId"):
            q = urllib.parse.urlencode({"mime": mime, "account": account})
            return f"/api/gmail/image/{msg_id}/{urllib.parse.quote(body['attachmentId'], safe='')}?{q}"
        return m.group(0)

    html = _re.sub(r"cid:([^\"'\s)>]+)", cid_url, html)
    html = _re.sub(r"(?is)<script.*?</script>", "", html)
    # Emails show the way they look in Gmail, on white: an email that offers its own dark version would otherwise turn
    # its text white on a computer in dark mode, on Relay's white email background.
    html = _re.sub(r"(?is)<meta[^>]+(?:name=[\"']?(?:color-scheme|supported-color-schemes))[^>]*>", "", html)
    html = _re.sub(r"(?i)prefers-color-scheme\s*:\s*dark", "prefers-color-scheme: no-preference-relay", html)
    # Links open in a new tab; nothing in the email can run code (the page also blocks it).
    return '<!doctype html><html><head><meta charset="utf-8"><meta name="color-scheme" content="light only"><base target="_blank">' \
           '<style>:root{color-scheme:light only}html,body{margin:0;padding:0;background:#fff;color:#222;font:14px/1.5 -apple-system,Helvetica,Arial,sans-serif;overflow:hidden}' \
           'img{max-width:100%;height:auto} table{max-width:100%}</style></head><body>' + html + "</body></html>"


def email_image(sync: "GmailSync", msg_id: str, attachment_id: str, account: str) -> bytes | None:
    """An image sent inside an email, fetched once from Gmail and kept."""
    cache = sync.dir / "images"
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{msg_id}:{attachment_id}".encode()).hexdigest()
    path = cache / key
    if path.exists():
        return path.read_bytes()
    data = sync.api(f"/messages/{msg_id}/attachments/{urllib.parse.quote(attachment_id, safe='')}", account=account)
    raw = base64.urlsafe_b64decode((data.get("data") or "") + "==")
    if not raw:
        return None
    path.write_bytes(raw)
    return raw
