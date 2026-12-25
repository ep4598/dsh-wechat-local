# dsh-wechat-local

Bring **PC WeChat** into DeepSeek Harness (DSH): let an agent read your own local WeChat (sessions, chat history, images, unread, search, export) and send as you; ships a full "WeChat Live" panel.

> A modified fork of `dsh-vyra-wechat-local` 0.9.4 from [lanxiake/dsh-vyra-plugins](https://github.com/lanxiake/dsh-vyra-plugins) (MIT), focused on fixing **WeChat 4.2.1.x image decryption**. Original copyright and license texts are kept in `LICENSE` / `THIRD_PARTY_NOTICES.md`.
> Full upstream documentation: [docs/README-upstream.en.md](docs/README-upstream.en.md).

## Install

```sh
dsh plugin --profile web add dsh-wechat-local
```

Requirements:

- **Windows**; local WeChat 4.x **logged in and running** (read-only against the local DB; no injection, no changes to WeChat)
- Python deps `pycryptodome`, `zstandard`
  - by default launched through `uv` (`uv run --with pycryptodome --with zstandard`)
  - no uv? set `config.pythonPath` in `cordis.patch.yml` to a `python.exe` that has both packages
- DSH `0.3.0-rc.x` (also `0.2.2-rc.x`)

## Getting started

Once installed you don't need to memorise commands: open a normal DSH conversation and say what you want in plain language; the agent picks the tool. A good first message is "check the WeChat plugin environment" (`check_env`); with several accounts, start with "list my WeChat accounts" (`list_accounts`).

- `--profile web` in the install command is only an example — **use the profile you actually launch DSH with** (the desktop app usually uses `desktop`).
- Restart DSH once if the tools or the panel don't show up. The left sidebar should show **微信 Live** (WeChat Live). If it doesn't, go to **Settings → 微信 Live → Live 设置** and turn on “在左侧菜单显示「微信 Live」”.
- The plugin reads the PC WeChat that is **logged in and running** on this machine. On `env_not_ready`, check WeChat is logged in, then ask the agent to run `check_env`.

### What you want → what to say

| Goal | Say to the agent | Tool behind it |
|---|---|---|
| List chats / find a person | “Who did I chat with recently?” “Find the chat with Ming” | `list_sessions` (optional `query`) |
| Read chat history | “Read my last 20 messages with Ming” | `read_history` (`talker`, `limit`, `before_ts`) |
| Search old messages | “Search WeChat for who mentioned ‘reimbursement’” | `search_messages` (`keyword`, optional `talker` / `since` / `until`) |
| Look at an image | “Show me the picture Ming sent” | `wechat_read_image` (`talker` + `local_id` + `ts`) |
| Export | “Export my chat with Ming as Markdown to `D:\wechat-export`” | `export_chat` (`out_dir` required; optional `format` / `split`) |
| Unread / new messages | “What haven't I replied to?” | `list_unread`, `poll_new` |
| Browse directly | Click **微信 Live** in the left sidebar | chat, profiles, AI Agent, moments, contacts, media browser, analytics, export, DB backup |

### Example 1: find a chat → read history

> You say: “Find my WeChat chat with Ming and read the last two messages.”

The agent calls `list_sessions`; arguments and result (the result is a JSON text block; **all names / wxids / timestamps below are made-up, anonymised sample data**):

```json
{"query": "Ming"}
```

```json
[
  {
    "talker": "wxid_demo_aming",
    "name": "Ming",
    "last": "The meeting tomorrow moved to 10",
    "unread": 1,
    "ts": 1798161200
  }
]
```

Then it uses the returned `name` (or `talker`) with `read_history`:

```json
{"talker": "Ming", "limit": 2}
```

```json
{
  "talker": "wxid_demo_aming",
  "name": "Ming",
  "count": 2,
  "messages": [
    {
      "time": "2026-12-25 09:12:03",
      "ts": 1798161123,
      "type": 1,
      "text": "The meeting tomorrow moved to 10",
      "account": "wxid_demo_me",
      "local_id": 1024,
      "talker": "wxid_demo_aming",
      "name": "Ming",
      "from_me": false,
      "sender": "Ming",
      "sender_id": "wxid_demo_aming"
    },
    {
      "time": "2026-12-25 09:13:20",
      "ts": 1798161200,
      "type": 1,
      "text": "Got it",
      "account": "wxid_demo_me",
      "local_id": 1025,
      "talker": "wxid_demo_aming",
      "name": "Ming",
      "from_me": true,
      "sender": "我",
      "sender_id": "wxid_demo_me"
    }
  ],
  "cursor": 1798161123,
  "has_more": true
}
```

Notes: `messages` is in chronological order; `cursor` is the `ts` of the oldest message on this page — say “go back one page” and the agent calls again with `before_ts: cursor`. A message longer than 400 characters also carries `text_len` / `text_more` (`text` is only the first 400 characters).

### Example 2: search, image, export

```json
{"keyword": "reimbursement", "since": 1796054400, "limit": 20}
```

`keyword` in `search_messages` may be empty when combined with `since` / `until`; the result is `{keyword, count, offset, limit, scanned_per_talker, truncated, messages}`. `truncated: true` means some chats hit the scan cap — narrow the time range and search again.

```json
{"talker": "Ming", "local_id": 1024, "ts": 1798161123}
```

`wechat_read_image` (**not** DSH's built-in `read_image`) returns a real image content block plus a metadata text block:

```json
{
  "talker": "wxid_demo_aming",
  "local_id": 1024,
  "ts": 1798161123,
  "path": "C:\\Users\\<you>\\AppData\\Local\\Temp\\lumii-wechat-mcp\\image\\hd_demo.jpg",
  "bytes": 182304,
  "variant": "hd"
}
```

Take `local_id` from `read_history`; pass `ts` to avoid the same id in another year. `variant: "thumb"` means the original/mid-size image was cleaned by WeChat and only a thumbnail is left.

```json
{"talker": "Ming", "out_dir": "D:\\wechat-export", "format": "md"}
```

`export_chat` writes `D:\wechat-export\Ming\chat.md` (`format` can be `html` / `json` / `csv` / `pdf`; `split: "month"` splits by month):

```json
{
  "out_dir": "D:\\wechat-export",
  "dir": "D:\\wechat-export\\Ming",
  "session": "Ming",
  "format": "md",
  "split": "none",
  "messages": 123,
  "files_written": ["Ming\\chat.md"],
  "bytes": 18234,
  "truncated": false,
  "media_report": {"image_exported": 0, "image_missing": 0, "…": "fields omitted"},
  "stats": {"…": "fields omitted"}
}
```

> When unsure about the size, ask the agent to run `preview_export` first. Exports contain your private chats — don't share them casually.

### The WeChat Live panel

**微信 Live** in the left sidebar is a standalone panel (not a settings page): its top navigation leads to chat, profiles, AI Agent, moments, contacts, media browser, analytics, export and DB backup. It works without calling a tool first. If the sidebar entry is missing, go to **Settings → 微信 Live → Live 设置**, turn on “在左侧菜单显示「微信 Live」”, or click “打开微信 Live” there.

### Before you start

- **Sending only validates by default**: `send_text` / `send_file` / `send_batch` / `reply_to` default to `dry_run=true`; a real send (as you, irreversible) only happens when you clearly ask for it and the agent passes `dry_run=false`.
- **Watch is on by default** (`watch: true`): if a reply-policy entry is set to “auto-reply”, new messages can be answered for you. Switch entries to draft/notify or turn watching off if you don't want that.
- **Multiple accounts need `account`**: run `list_accounts` first and have the agent pass the matching `account` on every call, or it may read another account.
- **Privacy**: data stays on this machine; exports, profiles and the Live cache stay here too, while the plaintext mirror under `%TEMP%\lumii-wechat-mcp` is cleaned up when the sidecar exits and on the next start (since 0.9.6).
- See “Known issues / limitations” below for missing images/voice and unavailable sending, etc.

## Features

| Area | Tools |
|---|---|
| Account | `list_accounts` |
| Read | `list_sessions` `read_history` `search_messages` `poll_new` `list_unread` `wechat_read_image` |
| Send | `send_text` `send_file` `send_batch` `reply_to` (`dry_run=true` by default) |
| Export | `export_chat` (md / html / json / csv / pdf) |
| Profiles | `wechat_digest` `wechat_profile_get` `wechat_profile_save` `wechat_distill_state` `wechat_distill_clear` |
| Diagnostics | `check_env` |

- **WeChat Live panel**: chat, profiles, AI Agent, moments, contacts, media browser, analytics, export, DB backup (+ 2 hidden pages)
- **Watch** (default on): per-contact policy → notify / draft / auto-reply
- **Background image decryption**: `wechat_read_image` returns the image without opening the WeChat window

## What changed in 0.9.6

- **Fixed the plaintext mirror leak (GC)**: `%TEMP%\lumii-wechat-mcp\mirror-<pid>` used to stay behind after every sidecar restart (~1GB each, once 6GB in a day).
  - On a normal exit (`shutdown` / stdin closed) `atexit` deletes this process's own `mirror-<pid>`;
  - On startup, old `mirror-*` directories whose owner is dead are swept: each process keeps an exclusive `owner.lock` inside its mirror dir, so being able to take that lock means the previous owner is gone; pre-0.9.6 dirs without a lock fall back to a PID liveness check;
  - A host timeout kill (Windows `TerminateProcess`) skips `atexit`, but the OS releases the file lock, so the next start cleans it up.
- **Other temp caches are bounded too**: `WORK/image` and `WORK/voice` files older than 30 days, or oldest-first once the directory exceeds 256MB, are pruned; leftover `lumii-pdf-*` print profiles from a hard kill are swept at startup.
- **Fixed a false "WeChat is not running"**: WeChat 4.x account folders are `<wxid>_<4 hex>`, and the wxid need not start with `wxid_` (this machine's account `EP_945` uses `EP_945_6e25`). The old detector only matched `wxid_*`, so `instances()` was empty → `running: false` → the Live header said 微信没开 even though `Weixin.exe` was running; the folder is now parsed with the same general rule as `wechat_core._accounts_under`.
- README now has a beginner guide, scenario table, real call examples and Live-panel notes; new `test/mirror-gc.test.js`.

## What changed in 0.9.5

- WeChat 4.2.1.x image decryption fixed (container footer strip, XOR fallback, offline key derivation — tested on 4.2.1.57)
- Offline image-key derivation + self-heal: `aes_key = MD5(str(cfgDword) + wxid)[:16]`, `cfgDword` from kvcomm `key_<code>_*.statistic` filename, `xor = cfgDword & 0xFF`
- `read_image` renamed to `wechat_read_image` (name clash with DSH built-in `read_image`)
- `engines.dsh` relaxed to support 0.3.x
- New fallback scripts: `scripts/wechat-imgkey.py`, `scripts/wechat-extract-text.ps1`
- Internal identifiers renamed (`vyra_*` → `ep_*`); see [CHANGELOG.md](CHANGELOG.md)

## Known issues / limitations

1. Only tested on WeChat 4.2.1.57 (Windows) + DSH 0.3.0-rc.5. Upstream only verified 4.1.15.x; other versions may break (plugin shows `version_warning`).
2. **Images may only be thumbnails**: when original/mid files were cleaned by WeChat, `wechat_read_image` falls back to `variant: thumb` (small, text unreadable). For text-bearing images use `scripts/wechat-extract-text.ps1` (WeChat's own OCR).
3. **Image key relies on kvcomm cache**: if no `key_<code>_*.statistic` in `%APPDATA%\Tencent\xwechat\*\kvcomm`, offline derivation fails; run `scripts/wechat-imgkey.py` (needs `pip install wechatauto-replica`, WeChat running, ~13s) as fallback.
4. **Send features lack a dependency**: `send_config` is missing from the open-source vendor (upstream also lacks it) → `check_env` reports `send_config_error: ModuleNotFoundError`, `can_send: false`; `send_text` / `send_file` / `send_batch` / `reply_to` likely unavailable. The read path (read/search/images/export) is the supported part here.
5. **Watch defaults to on (`watch: true`)**: with an auto-reply list configured, new messages are answered as you. Set draft/notify or `watch: false` if you don't want that.
6. Sending / some UI actions take foreground for a few seconds (`user_busy` if you're using keyboard/mouse).
7. Voice transcription needs `pilk` + `sherpa-onnx` (~80MB model download).
8. Upstream quirk: `index.js` only passes the first 5 watch config keys to the watcher.
9. npm first publish used staged publishing (a `0.0.0-stage` placeholder appears until a maintainer approves).

## License

MIT — see `LICENSE` and `THIRD_PARTY_NOTICES.md`.
