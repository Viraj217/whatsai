# WhatsApp for Codex

Search your linked WhatsApp account from Codex, send or quote text messages, and get desktop reminders. This installation uses wacli 0.26.1 and the local MCP server named `whatsapp-local`.

## How it works

A Linux user service keeps a linked-device archive in SQLite through wacli. The Python MCP server exposes search, attachment viewing, and messaging tools to Codex. A separate watcher manages rules and a delivery worker handles scheduled sends and desktop notifications. Local search and scheduled delivery work without a model call. Background classification defaults to zero calls per day.

## Install on Linux

The bundled systemd user units expect the checkout at `~/Projects/whatsapp-codex`. Install Python 3.11 or later with venv support, Codex CLI, Poppler (`pdftotext` and `pdftocairo`), and `notify-send`. Sign in to Codex for interactive use or background classification.

Download the wacli **v0.26.1** Linux archive for your CPU, verify it against the release checksums, and place the executable at `.tools/wacli` inside the checkout. [wacli releases](https://github.com/openclaw/wacli/releases/tag/v0.26.1)

```sh
cd ~/Projects/whatsapp-codex
chmod +x .tools/wacli
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v test_workflow
codex mcp add whatsapp-local -- "$PWD/.venv/bin/python" "$PWD/server.py"
systemctl --user link "$PWD"/units/*.service "$PWD"/units/*.timer
systemctl --user daemon-reload
systemctl --user enable whatsapp-codex-sync.service whatsapp-codex-watch.timer whatsapp-codex-deliver.timer
```

The workflow tests use temporary synthetic chats. They can run before phone pairing.

## Pair the phone

Run the following in a private terminal on this machine.

```sh
cd ~/Projects/whatsapp-codex
./pair
```

Open WhatsApp on the phone, select **Linked devices → Link a device**, and scan the QR code. Leave the command running until the initial sync finishes. The script then starts continuous sync and the user timers. Start a fresh Codex session to pick up the MCP registration.

Try “Check WhatsApp sync status”, “Find the latest venue in my chat with Rohan and quote the message”, or “Draft a reply saying I can make it”. To actually send, ask “Send Rohan the text ‘I can make it’”. An unresolved name requires choosing a chat. For a scheduled message, specify a recipient, exact text, and time. Weekly repeat uses the same weekday and time in IST.

## Reminders

Ask “Watch my college group for confirmed assignment deadlines and remind me the previous evening at 7 PM”. Each watch starts with newly indexed messages. Paused watches catch up when resumed. The watcher checks selected chats about once per minute, passes new text and nearby context to a background Codex run, and saves the message ID with its decision. Each chat scan processes up to 24 new rows and combines applicable rules into one candidate batch. Corrections sent as follow-up messages can update or cancel an outstanding reminder. Pending sourced reminders are checked for changes or removal and can be held for review. Voice-note content is outside the watcher’s current coverage.

Ask Codex to list or pause watches, list jobs, or cancel/reschedule a pending reminder or send. Removing a rule leaves previously scheduled reminders available for individual cancellation. Notifications may arrive after wake. A scheduled send more than 90 seconds late is marked overdue for manual rescheduling. A weekly send that goes overdue also waits for rescheduling. A failed or interrupted outgoing send is held for review (`uncertain` or `dispatching`). Check the destination chat before requesting a replacement.

## Storage and operation

The linked session and local archive are in `~/.local/state/whatsapp-codex/whatsapp/`. The private jobs and rules database is alongside that directory. Protect this directory like a logged-in messaging device. WhatsApp search results enter your Codex session. Watches send the selected message batches to Codex and use your Codex allowance. No watch or recipient is preconfigured. Older message availability depends on WhatsApp's history sync. The user services need an active user session for desktop alerts. This version delivers reminders on this machine.

```sh
systemctl --user status whatsapp-codex-sync
systemctl --user list-timers 'whatsapp-codex-*'
journalctl --user -u whatsapp-codex-watch.service -n 30
.venv/bin/python -m unittest -v test_workflow
```

To disable background activity, stop and disable the timers and sync service. To remove Codex access, run `codex mcp remove whatsapp-local`. You can revoke the linked session from the phone's Linked devices screen. Local archives persist until you remove them yourself.

[Upstream wacli](https://github.com/openclaw/wacli) · [Codex MCP](https://developers.openai.com/codex/mcp)

## Local retrieval and background usage

Use `find_evidence` for compact topic searches. Supply a filename fragment and a
page search term to include locally extracted PDF lines. Image-only pages still use
`view_pdf`. Text extraction is keyed by SHA-256 and keeps up to 32 documents.
Source timestamps are Unix seconds. Search metrics cover local processing only.

Background classification defaults to **zero runs per day**. Set a limit explicitly
with `background_budget`. Each model attempt reserves one daily call before launch,
with additional serialized-input bounds of 24 KiB per request and 96 KiB per IST
day (prompt and data only; framework overhead is excluded). Budgets concern the
local watcher, not interactive Codex sessions. Failed batches and over-budget
candidates are saved for local review and are not automatically sent again.
`local_brief` lists upcoming jobs and the most recent 25 review items.

For a zero-model desktop/terminal lookup run `./local brief` or
`./local search "WP Practical" --attachment "Oral Pract Exam TT Dec 26" --page-term WP`.
Use `remember_alias` for confirmed names or a batch. A watch with the exact
instruction `Schedule my explicitly timestamped reminders` handles your own
messages of the form `remind me 2027-01-09 18:30 Bring my journal` locally (IST).
