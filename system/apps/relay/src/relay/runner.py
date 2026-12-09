"""Keyboard-first unified inbox for email, Slack and texts.

Services run from /home/user/workspace (the repo root). Conventions:

- Persistent state (anything written and read across runs -- cursors,
  caches, snapshots, user records): read and write it under ``DATA_DIR``
  (defined below), never a hardcoded ``data/.apps/relay/`` at the
  call site. ``DATA_DIR`` defaults to ``data/.apps/relay/`` but
  honors the ``RELAY_DATA_DIR`` env var, so an editing agent can point a
  throwaway instance at a *copy* of the data instead of the live store
  (see the update-app skill). Do NOT use ``Path(__file__)``-based
  paths for state -- the bug to avoid is one process writing to
  ``/home/user/workspace/data/.apps/...`` while another reads from
  ``/home/user/workspace/system/apps/<pkg>/data/...``.
- Static assets shipped alongside this file (templates, default
  configs, bundled JSON): ``Path(__file__).parent / "assets/..."`` is
  fine and is the right pattern.
- Listen port: bind ``PORT`` (defined below), which defaults to this
  app's assigned port but honors the ``RELAY_PORT`` env var, so
  an editing agent can boot a throwaway instance on a *spare* port
  alongside the live one (see the update-app skill). Never hardcode
  the port at the ``run_simple`` call.

This is a synchronous Flask app served by the threaded Werkzeug server.
The app owns its own browser origin (the forwarder routes
``http://relay.<workspace-host>/`` straight to this port), so it serves
at ``/`` and root-absolute URLs, cookies, and service workers all work
unmodified -- nothing rewrites anything. Use ``flask_sock`` if you need
WebSockets.
"""

import json
import os
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_file
from werkzeug.serving import run_simple

# Persistent state for this app lives under DATA_DIR. It defaults to
# ``data/.apps/relay/`` but is overridable via the ``RELAY_DATA_DIR`` env var
# so a throwaway instance can run against a *copy* of the data while editing --
# see the update-app skill. Always read/write state through DATA_DIR;
# never hardcode ``data/.apps/relay/`` at a call site, or the override is
# bypassed. A writing call site should ``DATA_DIR.mkdir(parents=True,
# exist_ok=True)`` before writing.
DATA_DIR = Path(os.environ.get("RELAY_DATA_DIR", "data/.apps/relay"))

# Listen port. Defaults to this app's assigned port but is overridable via
# the ``RELAY_PORT`` env var so an editing agent can boot a throwaway
# instance on a spare port next to the live one (see the update-app skill).
# Never hardcode the port at the ``run_simple`` call, or the override is bypassed.
PORT = int(os.environ.get("RELAY_PORT", "8086"))

# The browser-side modules the workspace shell builds and every app serves from
# its own origin: the app contract (how a page talks to the shell framing it) and
# the element context menu (the right-click menu whose last rows hand the
# clicked element to a chat). A module import is a fetch without cookies, which
# the forwarder refuses across origins, so they are served here rather than from
# the shell. Relative to the repo root the service runs from, like DATA_DIR.
SHELL_STATIC_MODULES_DIR = Path("system/apps/system_interface/imbue/system_interface/static/_static")
SHELL_STATIC_MODULE_NAMES = ('app_contract.js', 'context_menu.js')

# The script every page serves (keep it on every page): it connects the page to
# the shell, reports where the page is on the handshake so the shell can reopen
# this app's window at the same place, and installs the element context menu.
# A page visited outside the shell runs it harmlessly: nothing arrives, and the
# menu's Explain and Modify rows grey out.
SHELL_PAGE_SCRIPT = """<script type="module">
  import { connectToShell } from "/_static/app_contract.js";
  import { installElementContextMenu } from "/_static/context_menu.js";
  let handshake = null;
  const connection = connectToShell({
    onHandshake: (received) => {
      handshake = received;
      connection.location(location.pathname + location.search, document.title);
    },
  });
  installElementContextMenu({ connection, handshake: () => handshake });
</script>"""

app = Flask("relay", static_folder=None)

# The AI helper runs the `claude` command; a supervisord service's PATH may not include where it lives.
_LOCAL_BIN = str(Path.home() / ".local" / "bin")
if _LOCAL_BIN not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = _LOCAL_BIN + os.pathsep + os.environ.get("PATH", "")

from .rules import _clean, RulesStore, compile_rules  # noqa: E402

RULES = RulesStore(DATA_DIR)

import threading  # noqa: E402

from .slack import SlackError, SlackSync  # noqa: E402

SLACK = SlackSync(DATA_DIR)


from .gmail import GmailError, GmailSync  # noqa: E402

GMAIL = GmailSync(DATA_DIR)


@app.route("/api/gmail/messages", methods=["GET"])
def gmail_messages() -> Response:
    return jsonify(GMAIL.load())


@app.route("/api/gmail/sync", methods=["POST"])
def gmail_sync() -> Response:
    if GMAIL.running:
        return jsonify({"started": False, "syncing": True})

    def run() -> None:
        try:
            GMAIL.sync()
        except GmailError:
            pass  # kept in GMAIL.last_error for the page to show

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"started": True, "syncing": True})


def _gmail_meta(thread_id: str) -> dict | None:
    # Reply addresses come from the kept copy of the thread, not from the page.
    for m in GMAIL.load().get("messages", []):
        if m.get("gmail", {}).get("threadId") == thread_id:
            return m
    return None


from .gmail import email_html, email_image  # noqa: E402


@app.route("/api/gmail/html/<thread_id>/<msg_id>")
def gmail_html(thread_id: str, msg_id: str) -> Response:
    m = _gmail_meta(thread_id)
    if m is None:
        abort(404)
    page = email_html(GMAIL, thread_id, msg_id, m["gmail"].get("account", ""))
    if page is None:
        abort(404)
    resp = Response(page, mimetype="text/html")
    # No scripts, forms or plugins; images may load from anywhere (like Gmail shows them). No frame-ancestors limit:
    # Relay itself sits inside the workspace window, and that limit applies to every window around it, so it blanked every email.
    resp.headers["Content-Security-Policy"] = "default-src 'none'; img-src * data: blob:; style-src 'unsafe-inline' *; font-src * data:"
    return resp


@app.route("/api/gmail/image/<msg_id>/<path:attachment_id>")
def gmail_image(msg_id: str, attachment_id: str) -> Response:
    try:
        data = email_image(GMAIL, msg_id, attachment_id, request.args.get("account", ""))
    except GmailError:
        abort(502)
    if not data:
        abort(404)
    resp = Response(data, mimetype=request.args.get("mime") if (request.args.get("mime") or "").startswith("image/") else "application/octet-stream")
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


@app.route("/api/gmail/archive", methods=["POST"])
def gmail_archive() -> Response:
    body = request.get_json(force=True, silent=True) or {}
    thread_id = str(body.get("threadId") or "")
    if not thread_id or _gmail_meta(thread_id) is None:
        abort(404)
    try:
        if body.get("archived", True):
            GMAIL.modify(thread_id, remove=["INBOX"], account=_gmail_meta(thread_id)["gmail"].get("account", ""))
        else:
            GMAIL.modify(thread_id, add=["INBOX"], account=_gmail_meta(thread_id)["gmail"].get("account", ""))
    except GmailError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502
    return jsonify({"ok": True})


@app.route("/api/gmail/reply", methods=["POST"])
def gmail_reply() -> Response:
    body = request.get_json(force=True, silent=True) or {}
    m = _gmail_meta(str(body.get("threadId") or ""))
    text = str(body.get("text") or "").strip()
    if m is None or not text:
        abort(400)
    try:
        GMAIL.reply(m["gmail"], m["subject"], text)
    except GmailError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502
    return jsonify({"ok": True})


@app.route("/api/slack/messages", methods=["GET"])
def slack_messages() -> Response:
    return jsonify(SLACK.load())


# How you know each person, in your own words. One small file under DATA_DIR, keyed by person.
PEOPLE_NOTES = DATA_DIR / "people" / "notes.json"
_people_lock = threading.Lock()


@app.route("/api/people/notes", methods=["GET"])
def people_notes() -> Response:
    return jsonify(json.loads(PEOPLE_NOTES.read_text(encoding="utf-8")) if PEOPLE_NOTES.exists() else {})


@app.route("/api/people/notes", methods=["PUT"])
def put_people_note() -> Response:
    body = request.get_json(force=True, silent=True) or {}
    key, text = str(body.get("key") or "").strip(), str(body.get("text") or "")
    if not key or len(key) > 300 or len(text) > 5000:
        abort(400)
    with _people_lock:
        notes = json.loads(PEOPLE_NOTES.read_text(encoding="utf-8")) if PEOPLE_NOTES.exists() else {}
        if text.strip():
            notes[key] = {"text": text.strip(), "updated": __import__("time").time()}
        else:
            notes.pop(key, None)
        PEOPLE_NOTES.parent.mkdir(parents=True, exist_ok=True)
        PEOPLE_NOTES.write_text(json.dumps(notes, indent=2), encoding="utf-8")
    return jsonify({"ok": True})


from .drafting import Drafting  # noqa: E402

DRAFTING = Drafting(DATA_DIR)


@app.route("/api/voice", methods=["GET"])
def get_voice() -> Response:
    return jsonify({"markdown": DRAFTING.voice()})


@app.route("/api/voice", methods=["PUT"])
def put_voice() -> Response:
    body = request.get_json(force=True, silent=True) or {}
    text = str(body.get("markdown") or "")
    if len(text) > 50_000:
        abort(413)
    DRAFTING.save_voice(text)
    return jsonify({"ok": True})


@app.route("/api/draft", methods=["POST"])
def make_draft() -> Response:
    body = request.get_json(force=True, silent=True) or {}
    convo = body.get("convo") or {}
    if not isinstance(convo, dict) or not convo.get("thread"):
        abort(400)
    fut = DRAFTING.start(convo, str(body.get("personNote") or "")[:2000], [str(e) for e in (body.get("examples") or [])][:6])
    if body.get("prefetch"):
        return jsonify({"ok": True, "started": True})   # drafting early, while you read
    try:
        out = fut.result(timeout=120)
    except Exception as exc:  # noqa: BLE001 -- the page shows the reason
        return jsonify({"ok": False, "error": f"Couldn’t draft just now ({type(exc).__name__})"}), 502
    return jsonify({"ok": True, **out})


@app.route("/api/slack/people", methods=["GET"])
def slack_people() -> Response:
    return jsonify(SLACK.people())


@app.route("/api/slack/sync", methods=["POST"])
def slack_sync() -> Response:
    # Runs in the background; the page polls /api/slack/messages until it finishes.
    body = request.get_json(force=True, silent=True) or {}
    channels = [str(c) for c in body.get("channels") or []][:50]
    if SLACK.running:
        return jsonify({"started": False, "syncing": True})

    def run() -> None:
        try:
            SLACK.sync(channels)
        except SlackError:
            pass  # kept in SLACK.last_error for the page to show

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"started": True, "syncing": True})


@app.route("/api/slack/reply", methods=["POST"])
def slack_reply() -> Response:
    body = request.get_json(force=True, silent=True) or {}
    channel, text = str(body.get("channel") or ""), str(body.get("text") or "").strip()
    if not channel or not text:
        abort(400)
    try:
        SLACK.reply(channel, text, body.get("thread_ts") or None)
    except SlackError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502
    return jsonify({"ok": True})


@app.route("/api/rules", methods=["GET"])
def get_rules() -> Response:
    return jsonify(RULES.load())


@app.route("/api/rules", methods=["PUT"])
def put_rules() -> Response:
    # Save the notes, then turn them into rules (AI when it can, the built-in reader otherwise).
    body = request.get_json(force=True, silent=True) or {}
    markdown = str(body.get("markdown") or "")
    if len(markdown) > 200_000:
        abort(413)
    compiled, raw = compile_rules(markdown, body.get("known"))
    compiled["rules"] = RULES.drop_dismissed(compiled["rules"])
    return jsonify(RULES.save(markdown, compiled, raw))


@app.route("/api/rules/edit", methods=["POST"])
def edit_rules() -> Response:
    # Delete a rule (or undo that): the page sends the notes and rules as they should now be.
    body = request.get_json(force=True, silent=True) or {}
    markdown = str(body.get("markdown") or "")
    if len(markdown) > 200_000:
        abort(413)
    return jsonify(RULES.edit(markdown, _clean(body.get("rules")), _clean(body.get("dismissed"))))


# Relay's own files, as imported: the page, its Gmail connector and its settings.
ASSETS_DIR = Path(__file__).parent / "assets"
ASSET_NAMES = ("config.js", "gmail.js", "slack.js")


def _no_store(response: Response) -> Response:
    # Edits to the files show up on the next reload, as with Relay's own dev server.
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/")
def index() -> Response:
    page = (ASSETS_DIR / "index.html").read_text(encoding="utf-8")
    page = page.replace("</body>", SHELL_PAGE_SCRIPT + "\n</body>", 1)
    return _no_store(Response(page, mimetype="text/html"))


@app.route("/<name>")
def asset(name: str) -> Response:
    if name not in ASSET_NAMES:
        abort(404)
    return _no_store(send_file(ASSETS_DIR / name, mimetype="text/javascript"))


@app.route("/_static/<basename>")
def shell_module(basename: str) -> Response:
    # The two shell-built modules and nothing else: a name that is not one of
    # them is a 404, so this route can never read outside that directory.
    if basename not in SHELL_STATIC_MODULE_NAMES:
        abort(404)
    module_path = SHELL_STATIC_MODULES_DIR / basename
    if not module_path.is_file():
        abort(404)
    # Flask resolves a relative path against the app's own directory, not the cwd.
    return send_file(module_path.absolute(), mimetype="text/javascript")


@app.route("/health")
def health() -> Response:
    return Response('{"status": "ok"}', mimetype="application/json")


def main() -> None:
    run_simple(
        "127.0.0.1", PORT, app, threaded=True, use_reloader=False, use_debugger=False
    )


if __name__ == "__main__":
    main()
