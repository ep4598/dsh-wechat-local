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
