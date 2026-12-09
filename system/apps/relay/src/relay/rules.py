"""Rules as one plain-text document.

The user's rules live in ``rules.md`` under DATA_DIR: notes in their own words,
which Relay turns into the structured rules the inbox sorts by. Compiling asks
Claude (one completion) to read the notes; lines in the fixed shape Relay writes
itself ("Messages from X go to Urgent.") are also understood without AI, so the
learned rules keep working if a compile fails.

Every compile keeps its raw model output beside the result, so a rule that came
out wrong can be traced back to what the model said.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

CATEGORIES = ("urgent", "reply", "inbox", "archive")
KINDS = ("person", "channel", "domain", "source", "keyword")
COMPILE_MODEL = os.environ.get("RELAY_RULES_MODEL", "claude-haiku-4-5")

DEFAULT_MARKDOWN = """# My rules

Write how you want your messages sorted, in your own words. Relay reads this and turns it into rules.
Categories: Urgent, Needs reply, Inbox, or Archive (skips the inbox).

## Notes

## Learned from what you do
"""

SYSTEM_PROMPT = """You turn a person's plain-English notes about their inbox into sorting rules for an app called Relay.
Relay has four categories: "urgent", "reply" (needs reply), "inbox" (leave unsorted), "archive" (skip the inbox).
A rule matches one of: "person" (a sender's display name), "channel" (a Slack channel, starting with #),
"domain" (an email domain like acme.com), "source" ("email" or "slack"), or "keyword" (a word or phrase in the subject).
"scope" is "direct" when the note limits it to direct/1:1 messages, otherwise "all".
Ignore headings, instructions to the reader, and lines that are not about sorting.
Answer with JSON only, no prose:
{"rules":[{"kind":"person|channel|domain|source|keyword","value":"...","category":"urgent|reply|inbox|archive","scope":"all|direct","line":"<the exact note line this came from>"}],
 "unclear":["<note lines about sorting you could not turn into a rule>"]}
One note can produce several rules (for example "#a and #b skip the inbox" is two rules)."""


class RulesStore:
    """Reads and writes rules.md, the compiled rules, and the raw compile output."""

    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "rules"
        self.lock = threading.Lock()

    @property
    def markdown_path(self) -> Path:
        return self.dir / "rules.md"

    @property
    def compiled_path(self) -> Path:
        return self.dir / "rules.json"

    @property
    def dismissed_path(self) -> Path:
        return self.dir / "dismissed.json"

    def dismissed(self) -> list[dict]:
        """Rules you deleted whose note also made other rules, so the note stays. Matched by rule and note text."""
        return json.loads(self.dismissed_path.read_text(encoding="utf-8")) if self.dismissed_path.exists() else []

    def drop_dismissed(self, rules: list[dict]) -> list[dict]:
        gone = {_rule_key(d) for d in self.dismissed()}
        return [r for r in rules if _rule_key(r) not in gone]

    def edit(self, markdown: str, rules: list[dict], dismissed: list[dict]) -> dict:
        """Save notes and rules exactly as given (deleting a rule, or undoing that), without rereading the notes."""
        current = self.load()
        compiled = {k: v for k, v in current.items() if k not in ("markdown", "dismissed")}
        compiled["rules"] = rules
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.dismissed_path.write_text(json.dumps(dismissed, indent=2), encoding="utf-8")
        return self.save(markdown, compiled, None)

    def load(self) -> dict:
        markdown = self.markdown_path.read_text(encoding="utf-8") if self.markdown_path.exists() else DEFAULT_MARKDOWN
        compiled = json.loads(self.compiled_path.read_text(encoding="utf-8")) if self.compiled_path.exists() else None
        if compiled is None:
            compiled = {"rules": parse_fixed_lines(markdown), "unclear": [], "compiled_with": "built-in reader", "compiled_at": None}
        return {"markdown": markdown, **compiled, "dismissed": self.dismissed()}

    def save(self, markdown: str, compiled: dict, raw: str | None) -> dict:
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.markdown_path.write_text(markdown, encoding="utf-8")
            self.compiled_path.write_text(json.dumps(compiled, indent=2), encoding="utf-8")
            if raw is not None:
                raw_dir = self.dir / "compile-raw"
                raw_dir.mkdir(exist_ok=True)
                stamp = time.strftime("%Y%m%dT%H%M%S")
                (raw_dir / f"{stamp}.json").write_text(json.dumps({"markdown": markdown, "raw": raw}, indent=2), encoding="utf-8")
        return {"markdown": markdown, **compiled, "dismissed": self.dismissed()}


_FIXED = re.compile(
    r"^\s*[-*]\s*(?P<what>messages from|direct messages from|anything in|messages in|emails from)\s+"
    r"(?P<value>.+?)\s+(?:go to|goes to|always go to|are|is)\s+(?P<cat>urgent|needs reply|inbox|archive)\b",
    re.IGNORECASE,
)
_CAT_WORDS = {"urgent": "urgent", "needs reply": "reply", "inbox": "inbox", "archive": "archive"}


def parse_fixed_lines(markdown: str) -> list[dict]:
    """Understand the lines Relay writes itself, without AI ("Messages from X go to Urgent.")."""
    rules = []
    for line in markdown.splitlines():
        m = _FIXED.match(line)
        if not m:
            continue
        what, value = m["what"].lower(), m["value"].strip().strip(".")
        if what in ("anything in", "messages in") or value.startswith("#"):
            kind = "channel"
        elif what == "emails from" or re.fullmatch(r"[\w.-]+\.[a-z]{2,}", value, re.IGNORECASE):
            kind = "domain"
        else:
            kind = "person"
        rules.append({"kind": kind, "value": value, "category": _CAT_WORDS[m["cat"].lower()],
                      "scope": "direct" if what.startswith("direct") else "all", "line": line.strip()})
    return rules


def _rule_key(r: dict) -> tuple:
    return (r.get("kind"), str(r.get("value", "")).strip().lower(), r.get("category"), str(r.get("line", "")).strip().lstrip("-* ").strip())


def _clean(rules: object) -> list[dict]:
    out = []
    for r in rules if isinstance(rules, list) else []:
        if not isinstance(r, dict):
            continue
        kind, cat, value = r.get("kind"), r.get("category"), str(r.get("value") or "").strip()
        if kind in KINDS and cat in CATEGORIES and value:
            out.append({"kind": kind, "value": value, "category": cat,
                        "scope": "direct" if r.get("scope") == "direct" else "all", "line": str(r.get("line") or "").strip()})
    return out


def compile_rules(markdown: str, known: dict | None = None) -> tuple[dict, str | None]:
    """Turn the notes into rules. Returns (compiled, raw model output or None)."""
    fixed = parse_fixed_lines(markdown)
    hints = ""
    if known:
        hints = "\n\nNames, channels and domains seen in the inbox (to match spelling):\n" + json.dumps(known)[:4000]
    try:
        from .claude_p import _default_account_dir, claude_p_completion  # noqa: PLC0415 -- only needed when compiling

        # A service has no chat to inherit a sign-in from: point `claude` at the workspace's
        # most recently used account (the helper documents this fallback but does not apply it
        # to the command's own environment).
        if not os.environ.get("CLAUDE_CONFIG_DIR") and _default_account_dir():
            os.environ["CLAUDE_CONFIG_DIR"] = _default_account_dir()
        # No hidden "thinking" before answering: for a short reply it added 15-60 seconds and changed nothing useful.
        os.environ["MAX_THINKING_TOKENS"] = "0"

        result = claude_p_completion(
            f"Notes:\n\n{markdown}{hints}",
            system=SYSTEM_PROMPT,
            model=COMPILE_MODEL,
            strip_mngr_agent_vars=True,
        )
        raw = result.text
        body = re.sub(r"^```(?:json)?\s*|\s*```\s*$", "", raw.strip())
        data = json.loads(body[body.find("{"): body.rfind("}") + 1])
        rules = _clean(data.get("rules"))
        # Relay's own learned lines are never dropped, even if the model skipped one.
        seen = {(r["kind"], r["value"].lower()) for r in rules}
        rules += [r for r in fixed if (r["kind"], r["value"].lower()) not in seen]
        unclear = [str(u) for u in data.get("unclear", []) if str(u).strip()]
        return {"rules": rules, "unclear": unclear, "compiled_with": "ai", "compiled_at": time.time(),
                "cost_usd": getattr(result, "cost_usd", None)}, raw
    except Exception as exc:  # noqa: BLE001 -- any failure falls back to the built-in reader
        return {"rules": fixed, "unclear": [], "compiled_with": "built-in reader", "compiled_at": time.time(),
                "error": f"{type(exc).__name__}: {exc}"[:300]}, None
