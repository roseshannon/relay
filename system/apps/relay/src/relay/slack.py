"""Slack, through the user's connected account (latchkey injects the sign-in; no token is stored here).

What comes in (the last 60 days):
  - every direct message and group chat, one Relay conversation each;
  - channel messages that mention you (@you, @here, @channel, @everyone), found with Slack search;
  - every message in a channel your rules name ("Anything in #ops-office ...").

Every Slack response is kept as it came, under DATA_DIR/slack/raw/, so a change to how messages are shown
never needs a refetch, and each Relay conversation carries a permalink back to Slack.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

WINDOW_DAYS = 60
_ASKS = re.compile(r"\?|\b(can you|could you|would you|please|pls|let me know|thoughts|wdyt|any chance|lmk)\b", re.I)
_DEADLINE = re.compile(r"\b(asap|urgent|today|tonight|eod|end of (the )?day|by (tomorrow|monday|tuesday|wednesday|thursday|friday|noon|\d{1,2}(:\d\d)? ?(am|pm)))\b", re.I)


class SlackError(RuntimeError):
    pass


class SlackSync:
    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "slack"
        self.lock = threading.Lock()
        self.running = False
        self.last_error: str | None = None

    # ---------- talking to Slack ----------
    def _raw_dir(self) -> Path:
        d = self.dir / "raw" / time.strftime("%Y%m%d")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def api(self, method: str, post: dict | None = None, **params) -> dict:
        url = f"https://slack.com/api/{method}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        argv = ["latchkey", "curl", "-s", "--max-time", "30", url]
        if post is not None:
            argv[3:3] = ["-X", "POST", "-H", "Content-Type: application/json; charset=utf-8", "-d", json.dumps(post)]
        for attempt in range(4):
            out = subprocess.run(argv, capture_output=True, text=True).stdout
            try:
                data = json.loads(out)
            except ValueError as exc:
                raise SlackError(f"Slack sent something unexpected for {method}") from exc
            if data.get("error") == "ratelimited" and attempt < 3:
                time.sleep(2 * (attempt + 1))
                continue
            break
        if data.get("latchkeyError"):
            raise SlackError("Slack isn't connected (or the connection was turned off in Imbue Studio).")
        # One file per distinct request per day: a sync every few minutes refreshes these files rather than
        # piling up thousands of copies, and each day's folder keeps that day's latest originals.
        key = hashlib.sha1(json.dumps([method, params, post], sort_keys=True, default=str).encode()).hexdigest()[:12]
        (self._raw_dir() / f"{method}-{key}.json").write_text(out, encoding="utf-8")
        if not data.get("ok"):
            raise SlackError(f"Slack said: {data.get('error', 'unknown error')}")
        return data

    def _paged(self, method: str, key: str, limit_pages: int = 20, **params) -> list:
        items, cursor = [], None
        for _ in range(limit_pages):
            data = self.api(method, **params, **({"cursor": cursor} if cursor else {}))
            items += data.get(key, [])
            cursor = (data.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
        return items

    # ---------- the sync ----------
    def sync(self, named_channels: list[str] | None = None) -> dict:
        with self.lock:
            if self.running:
                return {"started": False}
            self.running = True
        try:
            result = self._sync(named_channels or [])
            self.last_error = None
            return result
        except SlackError as exc:
            self.last_error = str(exc)
            raise
        finally:
            self.running = False

    def _sync(self, named_channels: list[str]) -> dict:
        self.dir.mkdir(parents=True, exist_ok=True)
        me = self.api("auth.test")
        my_id, team_url = me["user_id"], me.get("url", "")
        oldest = time.time() - WINDOW_DAYS * 86400
        users = self._users()
        convs = self._paged("users.conversations", "channels", types="im,mpim,public_channel,private_channel", exclude_archived="true", limit=200)

        out: list[dict] = []
        wanted = {c.lstrip("#").lower() for c in named_channels}
        for c in convs:
            is_dm = c.get("is_im") or c.get("is_mpim")
            if not is_dm and (c.get("name") or "").lower() not in wanted:
                continue
            msgs = self._paged("conversations.history", "messages", limit_pages=10, channel=c["id"], oldest=f"{oldest:.6f}", limit=200)
            msgs = [m for m in msgs if m.get("type") == "message" and not m.get("subtype")]
            if not msgs:
                continue
            if is_dm:
                out.append(self._conversation(c, msgs, my_id, users, team_url))
            else:
                out += [self._single(c, m, my_id, users, team_url) for m in msgs[:100]]

        # Channel messages that mention you, found with search (cheaper than reading every channel).
        after = time.strftime("%Y-%m-%d", time.localtime(oldest))
        seen = {(x["slack"]["channel"], x["slack"]["ts"]) for x in out if "ts" in x["slack"]}
        for kind, q in (("me", f"<@{my_id}> after:{after}"), ("all", f"@here after:{after}"), ("all", f"@channel after:{after}")):
            try:
                found = self.api("search.messages", query=q, count=100, sort="timestamp").get("messages", {}).get("matches", [])
            except SlackError:
                continue
            for m in found:
                ch = m.get("channel") or {}
                if ch.get("is_im") or ch.get("is_mpim") or (ch.get("id"), m.get("ts")) in seen:
                    continue
                seen.add((ch.get("id"), m.get("ts")))
                out.append(self._single({"id": ch.get("id"), "name": ch.get("name")}, m, my_id, users, team_url, mention=kind))

        out.sort(key=lambda x: -x["time"])
        store = {"messages": out, "synced_at": time.time(), "me": {"id": my_id, "name": users.get(my_id, {}).get("name", ""), "team": me.get("team")}}
        (self.dir / "messages.json").write_text(json.dumps(store), encoding="utf-8")
        return {"started": True, "count": len(out)}

    def _users(self) -> dict:
        cache = self.dir / "users-v2.json"   # v2 adds photo, title, email and time zone
        if cache.exists() and time.time() - cache.stat().st_mtime < 86400:
            return json.loads(cache.read_text(encoding="utf-8"))
        users = {}
        for u in self._paged("users.list", "members", limit=200):
            p = u.get("profile") or {}
            users[u["id"]] = {"name": p.get("display_name") or p.get("real_name") or u.get("name", ""), "real": p.get("real_name") or "", "handle": u.get("name", ""),
                              "image": p.get("image_192") or p.get("image_72") or "", "title": p.get("title") or "", "email": (p.get("email") or "").lower(),
                              "tz": u.get("tz") or "", "status": p.get("status_text") or "", "bot": bool(u.get("is_bot")) or u.get("id") == "USLACKBOT"}
        cache.write_text(json.dumps(users), encoding="utf-8")
        return users

    # ---------- turning Slack messages into Relay conversations ----------
    def _text(self, t: str, users: dict) -> str:
        t = re.sub(r"<@([UW][A-Z0-9]+)(\|[^>]+)?>", lambda m: "@" + (users.get(m[1], {}).get("handle") or users.get(m[1], {}).get("name") or m[1]), t or "")
        t = re.sub(r"<#[A-Z0-9]+\|([^>]+)>", r"#\1", t)
        t = re.sub(r"<!(here|channel|everyone)[^>]*>", r"@\1", t)
        t = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"\2", t)
        t = re.sub(r"<(https?://[^>]+)>", r"\1", t)
        return html.unescape(t)

    def _who(self, m: dict, users: dict) -> str:
        return users.get(m.get("user") or "", {}).get("name") or m.get("username") or (m.get("bot_profile") or {}).get("name") or "Someone"

    def _conversation(self, c: dict, msgs: list, my_id: str, users: dict, team_url: str) -> dict:
        msgs = sorted(msgs, key=lambda m: float(m["ts"]))[-30:]
        last = msgs[-1]
        others = [m for m in msgs if m.get("user") != my_id]
        lastother = others[-1] if others else last
        if c.get("is_im"):
            title = users.get(c.get("user") or "", {}).get("name") or "Direct message"
            channel = "DM"
        else:
            names = re.sub(r"^mpdm-|-\d+$", "", c.get("name") or "").split("--")
            people = [n for n in names if n and n != users.get(my_id, {}).get("handle")]
            title = ", ".join(people[:3]) + (f" +{len(people)-3}" if len(people) > 3 else "")
            channel = "Group DM"
        last_text = self._text(last.get("text", ""), users)
        awaiting = last.get("user") != my_id
        needs = awaiting and (bool(c.get("is_im")) or bool(_ASKS.search(last_text)))
        deadline = needs and _DEADLINE.search(last_text)
        return {
            "id": f"slack:{c['id']}", "connector": "slack", "source": "slack", "channel": channel,
            "direct": bool(c.get("is_im")), "needsReply": needs, "urgent": f"Says “{deadline[0]}”" if deadline else None,
            "from": title if not c.get("is_im") else self._who(lastother, users), "subject": last_text[:140] or "(attachment)",
            "time": float(last["ts"]) * 1000, "unread": awaiting and float(last["ts"]) > float(c.get("last_read") or 0), "important": False,
            "summary": "", "thread": [{"from": "Me" if m.get("user") == my_id else self._who(m, users), "me": m.get("user") == my_id, "uid": m.get("user"),
                                      "body": self._text(m.get("text", ""), users), "time": float(m["ts"]) * 1000} for m in msgs],
            "fromId": lastother.get("user") if c.get("is_im") or lastother.get("user") != my_id else None,
            "people": sorted({m.get("user") for m in msgs if m.get("user") and m.get("user") != my_id}
                             | ({c.get("user")} if c.get("is_im") and c.get("user") else set())
                             | {uid for uid, u in users.items() if u.get("handle") in (re.sub(r"^mpdm-|-\d+$", "", c.get("name") or "").split("--")) and uid != my_id}),
            "slack": {"channel": c["id"], "permalink": f"{team_url}archives/{c['id']}"},
        }

    def _single(self, c: dict, m: dict, my_id: str, users: dict, team_url: str, mention: str | None = None) -> dict:
        # mention: "me" = you were @-mentioned by name; "all" = an @here / @channel announcement; None = a channel you follow.
        text = self._text(m.get("text", ""), users)
        mine = m.get("user") == my_id
        bot = bool(m.get("bot_id") or m.get("subtype") == "bot_message" or (m.get("username") or "").lower() == "slackbot")
        asks = bool(_ASKS.search(text))
        needs = not mine and not bot and (mention == "me" or (mention is None and asks))
        deadline = needs and _DEADLINE.search(text)
        return {
            "id": f"slack:{c.get('id')}:{m.get('ts')}", "connector": "slack", "source": "slack", "channel": "#" + (c.get("name") or "channel"),
            "direct": False, "needsReply": needs, "urgent": f"Says “{deadline[0]}”" if deadline else None,
            "from": self._who(m, users) if not m.get("username") or m.get("user") else m.get("username"), "subject": text[:140] or "(attachment)",
            "time": float(m.get("ts", 0)) * 1000, "unread": not mine and mention == "me", "important": mention == "me", "summary": "",
            "broadcast": mention == "all",
            "thread": [{"from": "Me" if mine else self._who(m, users), "me": mine, "uid": m.get("user"), "body": text, "time": float(m.get("ts", 0)) * 1000}],
            "fromId": m.get("user"), "people": [m.get("user")] if m.get("user") and not mine else [],
            "slack": {"channel": c.get("id"), "ts": m.get("ts"), "thread_ts": m.get("thread_ts") or m.get("ts"),
                      "permalink": m.get("permalink") or f"{team_url}archives/{c.get('id')}/p{str(m.get('ts','')).replace('.', '')}"},
        }

    # ---------- reading and replying ----------
    def people(self) -> dict:
        """Everyone in the workspace Relay knows about (photo, title, email, time zone), for the person panel."""
        cache = self.dir / "users-v2.json"
        users = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
        p = self.dir / "messages.json"
        me = json.loads(p.read_text(encoding="utf-8")).get("me", {}) if p.exists() else {}
        return {"users": users, "me": me}

    def load(self) -> dict:
        path = self.dir / "messages.json"
        store = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"messages": [], "synced_at": None}
        return {**store, "syncing": self.running, "error": self.last_error}

    def reply(self, channel: str, text: str, thread_ts: str | None = None) -> dict:
        body = {"channel": channel, "text": text}
        if thread_ts:
            body["thread_ts"] = thread_ts
        return self.api("chat.postMessage", post=body)
