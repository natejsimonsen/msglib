# msglib

A private, searchable library of your Google Messages history, with a local AI agent that answers questions about it, with citations. It runs on a Mac mini. Every model runs locally through Ollama, and no message text is sent to a cloud service.

```
SMS Backup & Restore (phone) ─▶ backup host (Beelink) ─▶ msglib sync ─▶ library.db
                                                          import → translate → embed
phone / Mac browser ─▶ web page :8765 ─▶ agent (tool calls) ─▶ hybrid search ─▶ library.db
```

## How it fits on a 16 GB Mac

- **One large model, shared.** `gemma4:12b` does both the Ukrainian→English translation and the question answering. The [live translator](https://github.com/natejsimonsen/live-translator) keeps it loaded permanently, and two 8–9 GB models don't fit in the GPU memory macOS allows, so loading a second one would evict it.
- **Calls are queued, not parallel.** msglib sends chat calls through the translator server's `/api/chat` proxy. There they wait in its priority queue: your live replies go first, then incoming messages, then questions to the agent, then bulk translation. That replaces a "never run the agent and the translator at once" rule.
- **Same context size everywhere.** All callers use an 8192-token context, so Ollama never reloads the model.
- **Embeddings run beside it.** `bge-m3` (~0.7 GB loaded) fits alongside gemma4 and goes straight to Ollama.

Model names live in `config.toml`. To call Ollama directly without the queue, leave `[gpu] url` empty.

## Setup (fresh Mac to first question)

1. Install Ollama and pull the models:
   ```sh
   brew install ollama uv && brew services start ollama
   ollama pull gemma4:12b && ollama pull bge-m3
   ```
   Ollama must listen only on `127.0.0.1:11434`, which is Homebrew's default.
2. Install and configure msglib:
   ```sh
   git clone https://github.com/natejsimonsen/msglib && cd msglib && uv sync
   mkdir -p ~/MessageLibrary
   cp config.example.toml ~/MessageLibrary/config.toml
   chmod 600 ~/MessageLibrary/config.toml
   ```
   In the config, set `[gpu] token` to the live translator's token. Set `[backup] host` once the backup host accepts SSH keys (next section).
3. Check everything:
   ```sh
   uv run msglib doctor
   ```
4. Import, then ask:
   ```sh
   uv run msglib sync --max-minutes 0
   uv run msglib ask "What did Olena say about her visa appointment?"
   ```
5. Run it in the background:
   ```sh
   launchd/install.sh
   ```
   This installs two launchd agents. `com.msglib.sync` runs every 30 minutes. `com.msglib.web` serves http://127.0.0.1:8765 and `http://<mac tailscale ip>:8765`.

## Getting backups in

msglib reads XML files from [SMS Backup & Restore](https://www.synctech.com.au/sms-backup-restore/), because Google Messages has no export of its own.

1. On the phone, schedule a daily backup of messages (no call logs) to a local folder.
2. Get those `sms-*.xml` files onto the backup host, in `~/msglib/inbox/`. Syncthing between the phone and the backup host keeps them off cloud storage.
3. `msglib sync` lists that folder over SSH and copies over only files it hasn't imported. The originals stay on the backup host as the archive. Once a day it also pushes a consistent copy of `library.db` to `~/msglib/snapshots/` there, keeping 14 copies.

You can also drop files into `~/MessageLibrary/inbox/`, or run `msglib import FILE`.

Importing is idempotent: each message has a fingerprint, so overlapping daily backups add only what's new. Files are streamed, so a 300 MB backup imports in about 2 s using about 32 MB of memory.

**Group chats are opt-in.** Backups don't store group names, so a group's title is its members' names, for example "Mark Example, Olena Test". A group is imported only when an entry in `[import] group_chats` is part of that title, or lists the same names in any order (case-insensitive).
- `msglib groups` lists the groups that were skipped, so you can copy a title.
- Skipped groups keep only their title and a message count. Their text is never stored.
- After opting a group in, re-import the backup file that contains it.

**Known gaps, which the agent reports:**
- A Google Messages bug can leave your sent RCS messages out of the phone's message store, so a backup may hold only the other person's side. When a month has at least 5 received messages but none sent, search results carry a note and the agent says the library may be incomplete.
- End-to-end encrypted RCS messages are only backed up while SMS Backup & Restore is temporarily set as the default SMS app.
- Pictures, voice notes and stickers are recorded as attachments, not stored.

## Commands

| Command | What it does |
| --- | --- |
| `msglib sync [--max-minutes N]` | Pull, import, translate, embed, snapshot. A large backlog continues on the next run. |
| `msglib ask "…"` | Ask the agent; the answer streams, followed by the cited messages. |
| `msglib search "…" [--contact --from --to --direction --keyword]` | Hybrid search. |
| `msglib stats` / `msglib groups` | Library counts, and the group chats that were skipped. |
| `msglib doctor` | Checks Ollama, models, database, backup host and network exposure. |
| `msglib web` | The web interface. launchd runs it for you. |

## How search and answers work

- **Language:** each message is detected as `en`, `uk` or `ru`. Letters unique to one alphabet settle it, and lingua decides the rest.
- **Translation:** non-English messages get an English translation, with the previous 5 messages of the chat as context. The job is resumable.
- **Embeddings:** each vector covers a message plus its neighbours within 10 minutes, up to about 400 words, in both languages. On its own, "суперово" means little.
- **Search:** FTS5 BM25 runs over the original and the English, using stem-prefix matching for Ukrainian inflections. It is merged with sqlite-vec cosine search by reciprocal rank fusion (k = 60). Filters run in SQL before ranking.
- **Agent tools:** `search_messages`, `get_context`, `get_conversation`, `list_contacts` and `stats`. It may make at most 6 tool calls per question.
- **Agent rules:** it answers only from what it retrieved and links every claim to `/message/ID`. Relative dates come from ranges computed in code. Small models get years wrong.

## Privacy

- **Network:** services bind only to `127.0.0.1` and the Mac's Tailscale address. `msglib doctor` fails if Ollama, msglib or the translator listens on all interfaces.
- **Storage:** the library lives in `~/MessageLibrary` (doctor checks that it isn't in iCloud or another synced folder). Copies go only to your own backup host, over SSH on Tailscale.
- **Repo:** it never contains real messages. `.gitignore` excludes configs, databases and XML, except the synthetic test fixture.

## Tests

```sh
uv run pytest            # tests that need Ollama are skipped when it isn't running
```

The fixture `tests/fixtures/sample-backup.xml` is synthetic: invented people with 555 numbers. Regenerate it with `scripts/make_fixture.py`. `scripts/make_fixture.py --big 300 big.xml` writes a large file for the memory test.
