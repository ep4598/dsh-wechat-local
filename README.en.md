# dsh-wechat-local

Bring **PC WeChat** into DeepSeek Harness (DSH): let an agent **read** your own local WeChat — sessions, chat history, images, unread, search, export — plus voice transcription. It is a **pure tool plugin**: no front-end panel, no sending, watching, profiles, or moments.

> A fork of `dsh-vyra-wechat-local` 0.9.4 from [lanxiake/dsh-vyra-plugins](https://github.com/lanxiake/dsh-vyra-plugins) (MIT), focused on fixing **WeChat 4.2.1.x image decryption**, and slimmed down from the upstream "WeChat Live panel + send/watch/profiles" into a **read-only** plugin (1.0.0). Original copyright and license texts are kept in `LICENSE` / `THIRD_PARTY_NOTICES.md`.
> Full upstream documentation: [docs/README-upstream.en.md](docs/README-upstream.en.md).

## Install

```sh
dsh plugin --profile web add dsh-wechat-local
```

Requirements:

- **Windows**; local WeChat 4.x **logged in and running** (read-only against the local DB; no injection, no changes to WeChat)
- Python deps `pycryptodome`, `zstandard` (read / image decrypt); `pilk` + `sherpa-onnx` (voice, ~80MB model on first use)
  - by default launched through `uv` (`uv run --with pycryptodome --with zstandard --with pilk --with sherpa-onnx`)
  - no uv? set `config.pythonPath` in `cordis.patch.yml` to a `python.exe` that has those packages
- DSH `0.3.0-rc.x` (also `0.2.2-rc.x`)

## Getting started

Once installed, open a normal DSH conversation and say what you want in plain language; the agent picks the tool. A good first message is "check the WeChat plugin environment" (`check_env`); with several accounts, start with "list my WeChat accounts" (`list_accounts`).

- `--profile web` in the install command is only an example — **use the profile you actually launch DSH with** (the desktop app usually uses `desktop`).
- Restart DSH once if the tools don't show up.
- The plugin reads the PC WeChat that is **logged in and running**. On `env_not_ready`, confirm WeChat is logged in, then ask the agent to run `check_env`.

### What you want → what to say

| Goal | Say to the agent | Tool behind it |
|---|---|---|
| List chats / find a person | “Who did I chat with recently?” “Find the chat with Ming” | `list_sessions` (optional `query`) |
| Read chat history | “Read my last 20 messages with Ming” | `read_history` (`talker`, `limit`, `before_ts`) |
| Search old messages | “Search WeChat for who mentioned ‘reimbursement’” | `search_messages` (`keyword`, optional `talker` / `since` / `until`) |
| Look at an image | “Show me the picture Ming sent” | `wechat_read_image` (`talker` + `local_id` + `ts`) |
| Understand a voice note | “What does Ming's voice message say?” | `transcribe_voice` (`talker` + `local_id` + `ts`) |
| Export | “Export my chat with Ming as Markdown to `D:\wechat-export`” | `export_chat` (`out_dir` required; optional `format` / `split`) |
| Unread / new messages | “What haven't I replied to?” | `list_unread`, `poll_new` |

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

### Example 2: search, image, voice, export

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
{"talker": "Ming", "local_id": 1030, "ts": 1798161300}
```

`transcribe_voice` (voice messages carry a `local_id`) transcribes locally:

```json
{
  "ok": true,
  "talker": "wxid_demo_aming",
  "name": "Ming",
  "local_id": 1030,
  "time": "2026-12-25 09:15:00",
  "text": "The meeting tomorrow moved to 10",
  "elapsed_ms": 1200,
  "model": "paraformer-zh-small (sherpa-onnx, local)"
}
```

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

### Before you start

- **Read-only**: the plugin never changes WeChat data and has no sending/watching/auto-reply — it will never send anything as you.
- **Multiple accounts need `account`**: run `list_accounts` first and have the agent pass the matching `account` on every call, or it may read another account.
- **Privacy**: data stays on this machine; exports land in the directory you choose, and the plaintext mirror under `%TEMP%\lumii-wechat-mcp` is cleaned up when the sidecar exits and on the next start.
- See "Known issues / limitations" below for missing images/voice, etc.

## Features

| Area | Tools |
|---|---|
| Account | `list_accounts` |
| Read | `list_sessions` `read_history` `search_messages` `poll_new` `list_unread` |
| Image / voice | `wechat_read_image` (image) `transcribe_voice` (voice) |
| Export | `preview_export` `export_chat` (md / html / json / csv / pdf) |
| Diagnostics | `check_env` `locate_db` |

## Versions

- **1.0.0**: slimmed down from the upstream "WeChat Live panel + send/watch/profiles/moments/analytics" into a **read-only tool plugin**. Removed the front-end (`client.js` / `src/`), watch/auto-reply, AI Agent, profile distillation, knowledge base, tagging, auto-reply and sending, plus their `lib/live`, `ep_live` / `ep_sns` / `ep_avatar` / `wechat_sender` / `wechat_tags` modules; the tool whitelist is now the 12 tools above.
- 0.9.x history (image decrypt fix, mirror-leak reclamation, running-state misdetection fix, etc.) is in [CHANGELOG.md](CHANGELOG.md).

## Known issues / limitations

1. Only tested on WeChat 4.2.1.57 (Windows) + DSH 0.3.0-rc.5. Upstream only verified 4.1.15.x; other versions may break (plugin shows `version_warning`).
2. **Images may only be thumbnails**: when original/mid files were cleaned by WeChat, `wechat_read_image` falls back to `variant: thumb` (small, text unreadable). For text-bearing images use `scripts/wechat-extract-text.ps1` (WeChat's own OCR).
3. **Image key relies on kvcomm cache**: if no `key_<code>_*.statistic` in `%APPDATA%\Tencent\xwechat\*\kvcomm`, offline derivation fails; run `scripts/wechat-imgkey.py` (needs `pip install wechatauto-replica`, WeChat running, ~13s) as fallback.
4. Voice transcription needs `pilk` + `sherpa-onnx` (~80MB model download); older voice audio may already be cleaned by WeChat (`voice_unavailable`).

## Directory layout

```
index.js                host entry (spawns the sidecar + registers tools)
lib/sidecar.js          sidecar protocol client (line-delimited JSON)
lib/runtime.js          interpreter resolution (uv / pythonPath)
lib/tools.js            tool whitelist + registration
vendor/wechat/          Python sidecar (wechat_core / wechat_image / wechat_asr / exportcore …)
scripts/                wechat-imgkey.py, wechat-extract-text.ps1 fallbacks
test/                   tests
docs/                   full upstream documentation
```

## Development / tests

```sh
npm test   # node --test test/sidecar.test.js test/tools.test.js test/sidecar-epipe.test.js test/mirror-gc.test.js test/live/wxinstances.test.js
```

## License

MIT — see `LICENSE` and `THIRD_PARTY_NOTICES.md`.
