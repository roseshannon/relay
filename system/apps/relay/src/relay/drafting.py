"""AI reply drafts in the user's own voice.

The user's voice-and-tone notes live in DATA_DIR/drafting/voice.md (Settings > Drafting). Each draft is one
completion that sees: those notes, the user's note on how they know the person, a few of the user's own recent
messages as examples of how they write, and the conversation so far. Every draft request and answer is kept
under DATA_DIR/drafting/raw/ so a strange draft can be traced back.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import threading
import time
from pathlib import Path

DRAFT_MODEL = os.environ.get("RELAY_DRAFT_MODEL", "claude-haiku-4-5")

DEFAULT_VOICE = """# My voice

How I want my replies to sound. Relay follows this when it drafts a reply for me.

## Always
- Short and warm. Get to the point in the first line.
- No exclamation-mark pile-ups, no corporate filler ("I hope this email finds you well").
- Sign emails with my first name. No sign-off on Slack.

## Slack, with colleagues
- Casual, lowercase is fine, a quick emoji is fine.

## Email
- A little more polished. Full sentences.

## People and situations
- (e.g. With my manager: concise, lead with the answer.)
"""

SYSTEM = """You draft a reply for the user, in the user's own voice, for them to edit and send.
Follow their voice-and-tone notes closely; they override any default style.
Match the medium: Slack replies are short chat messages; emails are emails.
Write only the reply text: no subject line, no quotation of the thread, no commentary, no placeholders in brackets unless a fact is truly unknown.
Never decide for the user. If answering needs a choice or fact they haven't given (yes or no, a time, which option, a price),
leave a short [bracketed] gap for them to fill, e.g. "Friday works for me, [in person or video]?" Never invent commitments, dates or facts."""


HEDGE_AFTER_S = 8      # a request still running after this gets a second, parallel attempt; the first answer wins
CACHE_MAX = 200


class Drafting:
    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "drafting"
        self.lock = threading.Lock()
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=6)
        self.cache: dict[str, concurrent.futures.Future] = {}   # drafts started early (when you open a message), by content

    def key(self, convo: dict, person_note: str, my_examples: list[str]) -> str:
        """Same conversation, notes and hint -> same draft, so an early draft is reused when you click."""
        blob = json.dumps([convo.get("thread", [])[-12:], convo.get("hint", ""), person_note, my_examples[:6], self.voice()], sort_keys=True, default=str)
        return hashlib.sha1(blob.encode()).hexdigest()

    def start(self, convo: dict, person_note: str, my_examples: list[str]) -> concurrent.futures.Future:
        """Begin a draft (or join one already under way) and return it without waiting."""
        k = self.key(convo, person_note, my_examples)
        with self.lock:
            fut = self.cache.get(k)
            if fut is None or (fut.done() and fut.exception() is not None):
                fut = self.pool.submit(self._hedged, convo, person_note, my_examples)
                self.cache[k] = fut
                while len(self.cache) > CACHE_MAX:
                    self.cache.pop(next(iter(self.cache)))
        return fut

    def _hedged(self, convo: dict, person_note: str, my_examples: list[str]) -> dict:
        # The AI service sometimes stalls on one request; a second attempt started after a few seconds usually
        # finishes first. Whichever answers first is used.
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as both:
            first = both.submit(self.draft, convo, person_note, my_examples)
            done, _ = concurrent.futures.wait([first], timeout=HEDGE_AFTER_S)
            if done:
                return first.result()
            second = both.submit(self.draft, convo, person_note, my_examples)
            done, _ = concurrent.futures.wait([first, second], return_when=concurrent.futures.FIRST_COMPLETED)
            winner = next(iter(done))
            try:
                return winner.result()
            except Exception:  # noqa: BLE001 -- fall back to the other attempt
                return (second if winner is first else first).result()

    @property
    def voice_path(self) -> Path:
        return self.dir / "voice.md"

    def voice(self) -> str:
        return self.voice_path.read_text(encoding="utf-8") if self.voice_path.exists() else DEFAULT_VOICE

    def save_voice(self, text: str) -> None:
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.voice_path.write_text(text, encoding="utf-8")

    def draft(self, convo: dict, person_note: str, my_examples: list[str]) -> dict:
        from .claude_p import _default_account_dir, claude_p_completion  # noqa: PLC0415

        if not os.environ.get("CLAUDE_CONFIG_DIR") and _default_account_dir():
            os.environ["CLAUDE_CONFIG_DIR"] = _default_account_dir()
        # No hidden "thinking" before answering: for a short reply it added 15-60 seconds and changed nothing useful.
        os.environ["MAX_THINKING_TOKENS"] = "0"
        thread = convo.get("thread", [])[-12:]
        lines = "\n\n".join(f"{'Me (the user)' if t.get('me') else t.get('from', 'Them')}: {str(t.get('body', ''))[:2500]}" for t in thread)
        examples = "\n".join(f"- {e[:400]}" for e in my_examples[:6]) or "(none yet)"
        prompt = (
            f"The user's voice-and-tone notes:\n{self.voice()}\n\n"
            f"Who they're replying to: {convo.get('from', '')} ({convo.get('place', '')})\n"
            f"The user's note about this person: {person_note or '(none)'}\n\n"
            f"Examples of how the user actually writes (recent messages they sent):\n{examples}\n\n"
            f"Medium: {'Slack' if convo.get('source') == 'slack' else 'Email'}\n"
            f"Subject: {convo.get('subject', '')}\n\nConversation so far (oldest first):\n{lines}\n\n"
            f"{('The user wants the reply to say: ' + convo['hint']) if convo.get('hint') else ''}\n"
            + ("The user sent the last message. Only if a follow-up clearly makes sense, write it; otherwise answer exactly NOTHING_TO_ADD.\n"
               if thread and thread[-1].get("me") and not convo.get("hint") else
               "If this needs no reply at all (an automatic notice, a calendar update, a receipt), answer exactly NOTHING_TO_ADD.\n"
               if not convo.get("hint") else "")
            + "Write the user's reply."
        )
        result = claude_p_completion(prompt, system=SYSTEM, model=DRAFT_MODEL, strip_mngr_agent_vars=True)
        text = result.text.strip()
        reason = ""
        if text.strip(" .") == "NOTHING_TO_ADD":
            text, reason = "", ("you_last" if thread and thread[-1].get("me") else "no_reply_needed")
        raw = self.dir / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        (raw / f"{time.strftime('%Y%m%dT%H%M%S')}.json").write_text(json.dumps({"prompt": prompt, "reply": text, "cost_usd": result.cost_usd}, indent=2), encoding="utf-8")
        return {"text": text, "reason": reason, "cost_usd": result.cost_usd}
