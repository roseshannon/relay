---
title: "Relay"
description: "Keyboard-first unified inbox for Gmail and Slack, with plain-English sorting rules and AI-drafted replies in your own voice."
thumbnail: "template.svg"
version: v1
format: v2
---

# Relay

This file is the manifest for the **Relay** template (slug:
`relay`). It is the one document a future agent reads to understand,
present, and adapt this template. If you are an agent in a workspace that was
created from this template, this file is your script: read all of it, then
follow "How to adapt it" below.

## What it is

Keyboard-first unified inbox for Gmail and Slack, with plain-English sorting rules and AI-drafted replies in your own voice.

Relay puts your Gmail and your Slack in one keyboard-driven list, so you can clear both without switching tabs. Every message is sorted into **Urgent**, **Needs reply**, **Inbox** or **Archive** by rules you write in plain English ("anything from my manager is urgent", "newsletters go straight to archive"); Claude turns those notes into concrete matching rules. On any conversation, Relay drafts a reply in your own voice -- following a short "my voice" note you edit in Settings, per-person notes, and examples of messages you actually sent -- for you to edit and send from the same window. Archiving in Relay archives in Gmail, and replies go out through your own Gmail and Slack accounts. When it is running, the user sees a three-pane inbox: sources and categories on the left, the message list in the middle, and the open thread with its draft reply on the right.

## How it works

The snapshot includes these paths (each is a repo-root-relative path copied
from the original agent onto a clean default-workspace-template base):

- `system/apps/relay/`
- `system/supervisord.conf.d/relay.conf`

- `system/apps/relay/` -- the app: a uv project (Flask) whose `relay` entry point (`src/relay/runner.py`) serves the frontend and a small JSON API.
  - `src/relay/gmail.py` -- Gmail sync, archive and send, by running `latchkey curl` against the Gmail API (`https://gmail.googleapis.com/gmail/v1/users/me`); supports several connected Gmail accounts.
  - `src/relay/slack.py` -- Slack sync (your channels, DMs and @-mentions via `users.conversations`, `conversations.history`, `search.messages`, `users.list`) and replies (`chat.postMessage`), also through `latchkey curl`.
  - `src/relay/rules.py` -- reads the user's plain-English `rules.md` and compiles it into matching rules with Claude.
  - `src/relay/drafting.py` -- drafts replies with Claude from the thread, the "my voice" note, a per-person note and recent sent examples; slow requests are hedged with a second parallel attempt.
  - `src/relay/claude_p.py` -- the helper that runs headless `claude -p` on the workspace's Claude account.
  - `src/relay/assets/` -- the single-page frontend (`index.html`), the browser-side Gmail/Slack glue, and `config.js` (an optional, empty `googleClientId`).
  - `app.toml`, `icon.svg` -- the app's manifest and its icon; `test_relay_ratchets.py` -- its tests.
- `system/supervisord.conf.d/relay.conf` -- the supervisord program `relay`: syncs the app's venv, registers it with `forward_port.py` (port **8086**) so the desktop can open it as a window, and runs the `relay` entry point.

At runtime there is one program, `relay`, listening on port 8086 (override with `RELAY_PORT`). The shell stops it a minute after the last Relay window closes and starts it again on the next request (`stop_when_no_windows = true`), so syncing happens while a window is open. All state lives under `data/.apps/relay/` (override with `RELAY_DATA_DIR`): the raw Gmail and Slack API responses (kept as they came, so each conversation links back to its source), `rules.md` and its compiled rules, `drafting/voice.md` and raw draft output, and `people/notes.json`. Nothing under `data/` ships with the template.

## Recipe

This template is version `v1`. It is not a fork of the
workspace it came from -- it is DERIVED from it by a recipe: include these
paths, leave these out, apply these published-version rules. An update re-runs
the recipe against the current workspace and publishes the result as the next
version, so anything excluded stays excluded even though it still exists in the
source workspace.

The recipe is machine-read, so it lives in the sibling
[`template.toml`](template.toml) -- its `[recipe]` table -- along with
the structured requirements and the environment this template needs
installed. That file is authoritative for all of it; this one holds the prose.

## Requirements

Everything the adopting agent must deal with before this template is really
theirs. Two kinds of entry, handled at different times:

- **Activation** -- what must be SET UP before anything runs, in the
  machine-readable `requires_` forms below. The adopting agent acts on these
  ITSELF, first, before asking anything.
- **Adaptation** -- what must be DECIDED or REWIRED, in prose. Worked through
  interactively with the user, after activation.


- requires_permission: google-gmail-api / google-gmail-read-all (user-approved; the adopting agent initiates it during setup -- reads mail threads, messages, attachments and the profile)
- requires_permission: google-gmail-api / google-gmail-write-threads (user-approved; the adopting agent initiates it during setup -- archiving a conversation in Relay removes its Inbox label in Gmail)
- requires_permission: google-gmail-api / google-gmail-send-messages (user-approved; the adopting agent initiates it during setup -- sends replies)
- requires_permission: slack-api / slack-read-all (user-approved; the adopting agent initiates it during setup -- reads channels, DMs, mentions and the member list)
- requires_permission: slack-api / slack-chat-write (user-approved; the adopting agent initiates it during setup -- posts replies)
- requires_llm: keyless -- rule compiling and reply drafting run headless `claude -p` (claude-haiku-4-5 by default, overridable with `RELAY_RULES_MODEL` / `RELAY_DRAFT_MODEL`) on the workspace's own Claude account, found via `CLAUDE_CONFIG_DIR` or the workspace's default account dir; no API key is needed. An adopter on a keyed setup must switch `claude_p.py` calls per the use-ai-integration skill.

Adaptation:

- **The "my voice" note is a neutral starter.** The default note in `drafting.py` (`DEFAULT_VOICE`) says only "sign emails with my first name"; drafts get much better once the user writes their own tone, sign-off and per-person notes in Settings > Drafting. Ask the user how they like to sound and save it there.
- **Sorting rules start empty.** No `rules.md` ships (the publisher's rules were personal). Ask the user what counts as urgent, what always needs a reply, and what to archive, and write it in Settings as plain sentences.
- **The demo inbox and placeholder sources.** Until Gmail or Slack is connected the UI shows sample conversations with fictional people (including a fictional "Alex" as the owner). "Texts" and other sources such as Linear appear only as demo placeholders and have no connector; either hide them or build a connector if the user wants them.

## Environment

What this template needs INSTALLED, beyond what the template already has.
Declared in `template.toml`'s `[environment]` table; an adopting agent
converges it at ITS OWN pinned apt snapshot timestamp, so package versions come
out consistent with the rest of that agent's environment rather than frozen to
whatever this publisher happened to have.

Nothing extra -- runs on the stock workspace environment. It shells out only to `latchkey` and `claude`, both part of the stock workspace; its Python dependencies (Flask, flask-sock, pydantic) install into its own venv from `uv.lock` when the program starts.

## How to adapt it

Instructions for the NEXT agent -- the one adapting this template into a
new agent. This is the `use-template` skill's template path; in short:

1. Read this entire file first, especially "Requirements" below. It holds two
   kinds of entry and they are handled at different times: the machine-readable
   `requires_` lines are ACTIVATION (set them up before anything runs), and
   the prose bullets are ADAPTATION (decide or rewire them afterwards).
2. Present the template to the user in plain, non-technical language: what
   it is, what it does, and what it needs from them (name the activation
   requirements).
3. Ask whether they want to use the same connectors (e.g. their own Slack).
   If YES: ACTIVATE FIRST -- initiate every `requires_permission` line NOW
   via a latchkey permission request (see the `connect-external-service` skill; the request
   opens the approval/login flow in the Imbue Studio app), wire up any
   `requires_secret` values, start the services, and get the app showing
   THE USER'S OWN DATA. Done for a data-backed app means the user can open it
   and see their own data -- NOT that a service starts or an endpoint returns
   200. Then tell them it is live and to take a look.
4. Only AFTER that (or immediately, if they chose different connectors -- the
   swap is then the first adaptation) ask: "How do you want to adapt it?"
5. Work through each requirement interactively, one at a time. Translate each
   into plain language, ask for a decision only when you genuinely need one,
   and resolve the obvious ones yourself.
6. When done, append a dated entry to "Adaptation history" below (never
   rewrite earlier entries) and commit.

## Publication history

This template's changelog: what each published version changed. The PUBLISHER
appends one entry per version (newest last); earlier entries are never rewritten.
This is distinct from "Adaptation history" below, which is the ADOPTERS' log.

### v1 (2026-12-09) -- first publication: the Relay app (Gmail + Slack unified inbox, plain-English rules, voice-matched reply drafts) and its supervisord program

## Adaptation history

Each agent that adapts this template appends one dated entry below. Earlier
entries are never rewritten.
