<p align="center">
  <img alt="Relay" src="template.svg" width="480">
</p>

# Relay

<p align="center">
  <a href="https://studio.imbue.com/open?git_url=https://github.com/roseshannon/relay"><img alt="Open in Imbue Studio" height="64" src="https://img.shields.io/badge/Open%20in%20Imbue%20Studio-D8D1C0?style=for-the-badge"></a>
</p>

Didn't work? Create a Studio workspace and paste this to your agent:
` /use-template https://github.com/roseshannon/relay`

## Why you care

Keyboard-first unified inbox for Gmail and Slack, with plain-English sorting rules and AI-drafted replies in your own voice.

Email and Slack each want their own tab, their own unread count and their own triage habit, and the important things get lost between them. Relay puts both in one list you clear from the keyboard, sorts it with rules you write in plain English, and drafts the replies in your own voice so answering is an edit, not a blank page.

## How to use it

Open **Relay** from your desktop. Until Gmail or Slack is connected it shows a sample inbox so you can try the keys; connect your accounts when prompted and your real messages replace it.

- **Triage from the keyboard.** `J` / `K` move through the list, `E` archives (in Gmail too), `H` snoozes, `C` moves to another category, `Z` undoes. `Tab` cycles categories, `B` jumps to Urgent, `G` then `R` to Needs reply, `/` searches, `Ctrl/Cmd+K` opens the command list. Every shortcut can be rebound in Settings.
- **Four piles.** Everything lands in **Urgent**, **Needs reply**, **Inbox** or **Archived** (plus **Snoozed** until it comes back). Your own moves always win over the automatic sorting.
- **Rules in plain English.** In Settings, write things like *"Anything from my manager is urgent"* or *"Receipts and newsletters go to archive"*. Claude turns them into matching rules; you can drop any rule it got wrong.
- **Replies in your voice.** Press `R` on a conversation and Relay drafts a reply using your "my voice" note, what you've noted about that person, and messages you've actually sent. Where it needs a fact only you know, it leaves a `[bracketed gap]` instead of guessing. Edit, then `Ctrl/Cmd+Enter` to send through Gmail or Slack.
- **Back to the source.** Emails render as the original HTML, and every conversation links back to Gmail or Slack.

Relay reaches Gmail and Slack through your connected accounts (no tokens are stored in the app) and Claude through your workspace's own Claude account.

## Ideas for making it yours

- Add a connector for a third source -- Linear, GitHub notifications or text messages already have a placeholder slot in the sidebar.
- Teach it your week: rules like *"anything about the launch is urgent until Friday"* or *"recruiter emails go to archive"*.
- Switch reply drafting to a larger Claude model (set `RELAY_DRAFT_MODEL`) for longer, more careful emails.
- Add a morning digest that summarizes what is still in Urgent and Needs reply.
- Rebind the shortcuts to match the mail client your fingers already know.

## What this is

This repository is a published **Imbue Studio template**: a clean, bootable
snapshot of what an agent built, ready to adapt into your own. It is NOT the
generic workspace template -- it is this specific project.

[`template.md`](template.md) is the full manifest -- what it is, how it
works, what it needs to run, and what to adapt -- with the
machine-readable half (recipe, requirements, and the environment it needs
installed) in [`template.toml`](template.toml).
