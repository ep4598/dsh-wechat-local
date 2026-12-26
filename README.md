# dsh-wechat-local

把 **PC 微信** 接进 DeepSeek Harness（DSH）：让 Agent **只读**你本机微信的会话、聊天记录、图片、未读、检索、导出，并支持语音转写。这是一个**纯工具插件**——没有前端面板，不做发送、监听、画像、朋友圈等。

> 基于 [lanxiake/dsh-vyra-plugins](https://github.com/lanxiake/dsh-vyra-plugins) 的 `dsh-vyra-wechat-local` 0.9.4（MIT）修改，重点修 **微信 4.2.1.x 图片解密**，并从上游的「微信 Live 面板 + 发送/监听/画像」精简为**只读主线**（1.0.0）。原版权与许可保留在 `LICENSE` / `THIRD_PARTY_NOTICES.md`。
> 上游原版的完整说明见 [docs/README-upstream.md](docs/README-upstream.md)。

## 安装

```sh
dsh plugin --profile web add dsh-wechat-local
```

前提：

- **Windows**；本机微信 4.x **已登录并在运行**（只读本机数据库，不注入、不改微信）
- Python 依赖 `pycryptodome`、`zstandard`（读/解图）；`pilk` + `sherpa-onnx`（语音转写，首次约 80MB 模型）
  - 默认用 `uv` 拉起（`uv run --with pycryptodome --with zstandard --with pilk --with sherpa-onnx`）
  - 没有 uv：在 `cordis.patch.yml` 的 `config.pythonPath` 填一个装了这些包的 `python.exe`
- DSH `0.3.0-rc.x`（也兼容 `0.2.2-rc.x`）

## 新手用法

装好后不用背命令：在 DSH 里开一个普通会话，直接用自然语言说要做什么，Agent 会去调下面的工具。第一次可以先说「检查一下微信插件环境」（`check_env`）；多开时先说「列一下微信账号」（`list_accounts`）。

- 上面安装命令里的 `--profile web` 只是示例，**换成你启动 DSH 用的 profile**（桌面版通常是 `desktop`）。
- 装完若看不到工具，重启一次 DSH。
- 插件只读本机**已登录、正在运行**的 PC 微信。报 `env_not_ready` 时先确认微信已登录，再让 Agent 调 `check_env` 看具体原因。

### 常见需求 → 直接这么说

| 想做什么 | 对 Agent 说 | 背后调用的工具 |
|---|---|---|
| 看有哪些会话 / 找某个人 | 「我最近和谁聊过？」「找一下阿明的会话」 | `list_sessions`（可带 `query`） |
| 读聊天记录 | 「读一下我和阿明最近 20 条聊天」 | `read_history`（`talker`、`limit`、`before_ts`） |
| 搜旧消息 | 「在微信里搜一下谁提过『报销』」 | `search_messages`（`keyword`，可带 `talker` / `since` / `until`） |
| 看图片 | 「看看阿明发的这张图」 | `wechat_read_image`（`talker` + `local_id` + `ts`） |
| 听语音 | 「阿明发的这条语音说了什么」 | `transcribe_voice`（`talker` + `local_id` + `ts`） |
| 导出 | 「把和阿明的聊天导出成 Markdown 到 `D:\微信导出`」 | `export_chat`（`out_dir` 必填，可带 `format` / `split`） |
| 看未读 / 新消息 | 「我有哪些没回？」 | `list_unread`、`poll_new` |

### 例 1：找会话 → 读历史

> 你说：「找一下阿明的微信会话，看看最近两条聊了什么」

Agent 先调 `list_sessions`，参数与返回（返回是 JSON 文本块；下面**示例数据已脱敏**，名字 / wxid / 时间都是编的）：

```json
{"query": "阿明"}
```

```json
[
  {
    "talker": "wxid_demo_aming",
    "name": "阿明",
    "last": "明天的会改到十点",
    "unread": 1,
    "ts": 1798161200
  }
]
```

再拿返回的 `name`（或 `talker`）调 `read_history`：

```json
{"talker": "阿明", "limit": 2}
```

```json
{
  "talker": "wxid_demo_aming",
  "name": "阿明",
  "count": 2,
  "messages": [
    {
      "time": "2026-12-25 09:12:03",
      "ts": 1798161123,
      "type": 1,
      "text": "明天的会改到十点",
      "account": "wxid_demo_me",
      "local_id": 1024,
      "talker": "wxid_demo_aming",
      "name": "阿明",
      "from_me": false,
      "sender": "阿明",
      "sender_id": "wxid_demo_aming"
    },
    {
      "time": "2026-12-25 09:13:20",
      "ts": 1798161200,
      "type": 1,
      "text": "收到",
      "account": "wxid_demo_me",
      "local_id": 1025,
      "talker": "wxid_demo_aming",
      "name": "阿明",
      "from_me": true,
      "sender": "我",
      "sender_id": "wxid_demo_me"
    }
  ],
  "cursor": 1798161123,
  "has_more": true
}
```

要点：`messages` 按时间正序；`cursor` 是本页最老一条的 `ts`，要看更早的就说「再往前翻一页」——Agent 会带上 `before_ts: cursor` 再调一次。单条文本超过 400 字时还会带 `text_len` / `text_more`（`text` 只是前 400 字）。

### 例 2：搜消息、读图、听语音、导出长这样

```json
{"keyword": "报销", "since": 1796054400, "limit": 20}
```

`search_messages` 的 `keyword` 可以留空，配合 `since` / `until` 翻时间范围；返回 `{keyword, count, offset, limit, scanned_per_talker, truncated, messages}`。`truncated: true` 表示有会话撞到扫描上限，应缩小时间范围再搜。

```json
{"talker": "阿明", "local_id": 1024, "ts": 1798161123}
```

`wechat_read_image`（**不是** DSH 内置的 `read_image`）会返回一个真正的图片内容块，外加一份元信息文本块：

```json
{
  "talker": "wxid_demo_aming",
  "local_id": 1024,
  "ts": 1798161123,
  "path": "C:\\Users\\<你>\\AppData\\Local\\Temp\\lumii-wechat-mcp\\image\\hd_demo.jpg",
  "bytes": 182304,
  "variant": "hd"
}
```

`local_id` 用 `read_history` 返回的那条，`ts` 用来避免跨年份撞号；`variant: "thumb"` 表示原图/中图已被微信清掉，只剩缩略图。

```json
{"talker": "阿明", "local_id": 1030, "ts": 1798161300}
```

`transcribe_voice`（语音消息带 `local_id`）本地转写：

```json
{
  "ok": true,
  "talker": "wxid_demo_aming",
  "name": "阿明",
  "local_id": 1030,
  "time": "2026-12-25 09:15:00",
  "text": "明天的会改到十点",
  "elapsed_ms": 1200,
  "model": "paraformer-zh-small（sherpa-onnx，本地）"
}
```

```json
{"talker": "阿明", "out_dir": "D:\\微信导出", "format": "md"}
```

`export_chat` 会在 `D:\微信导出\阿明\` 下写 `chat.md`（`format` 可换 `html` / `json` / `csv` / `pdf`；`split: "month"` 按月分段）：

```json
{
  "out_dir": "D:\\微信导出",
  "dir": "D:\\微信导出\\阿明",
  "session": "阿明",
  "format": "md",
  "split": "none",
  "messages": 123,
  "files_written": ["阿明\\chat.md"],
  "bytes": 18234,
  "truncated": false,
  "media_report": {"image_exported": 0, "image_missing": 0, "…": "字段有删节"},
  "stats": {"…": "字段有删节"}
}
```

> 不确定规模时先让 Agent 用 `preview_export` 预览；导出的文件含你的私人聊天，别随手分享。

### 用之前要知道

- **只读**：插件不改微信数据，也没有发送/监听/自动回复——不会以你身份发出任何消息。
- **多开必须带 `account`**：先用 `list_accounts` 查账号，再让 Agent 每次传对应的 `account`，否则可能读到另一个号。
- **隐私**：数据只在本机处理；导出文件留在你指定的目录，`%TEMP%\lumii-wechat-mcp` 里的明文镜像在 sidecar 退出/下次启动时自动清理。
- 图片 / 语音取不到等限制见下面的「已知问题 / 限制」。

## 功能

| 类 | 工具 |
|---|---|
| 账号 | `list_accounts` |
| 读 | `list_sessions` `read_history` `search_messages` `poll_new` `list_unread` |
| 图片 / 语音 | `wechat_read_image`（图片） `transcribe_voice`（语音转写） |
| 导出 | `preview_export` `export_chat`（md / html / json / csv / pdf） |
| 诊断 | `check_env` `locate_db` |

## 版本

- **1.0.0**：从上游的「微信 Live 面板 + 发送/监听/画像/朋友圈/分析」精简为**只读工具插件**。移除前端（`client.js` / `src/`）、watch/代聊、AI Agent、画像蒸馏、知识库、标签、自动回复、发送，以及对应的 `lib/live`、`ep_live` / `ep_sns` / `ep_avatar` / `wechat_sender` / `wechat_tags` 等模块；工具白名单收敛到上表 12 个。
- 0.9.x 的历史改动（图片解密、镜像泄漏回收、账号运行态误判修复等）见 [CHANGELOG.md](CHANGELOG.md)。

## 已知问题 / 限制

1. **只实测了微信 4.2.1.57（Windows）+ DSH 0.3.0-rc.5**。上游只验证过 4.1.15.x；其它版本可能有字段/图片不兼容（插件会打 `version_warning` 提醒）。
2. **图片有时只有缩略图**：原图/中图被微信清理过时，`wechat_read_image` 退回缩略图（`variant: thumb`，可能很小、文字看不清）。文字类图片建议配合 `scripts/wechat-extract-text.ps1`，用微信自带「提取文字」OCR 兜底。
3. **图片密钥依赖 kvcomm 缓存**：若 `%APPDATA%\Tencent\xwechat\*\kvcomm` 里没有 `key_<code>_*.statistic`，离线派生会失败；可跑 `scripts/wechat-imgkey.py`（`pip install wechatauto-replica`，微信运行中，约 13 秒）内存扫描兜底。
4. **语音转写**需要 `pilk` + `sherpa-onnx`，模型约 80MB 首次下载；较老的语音音频可能已被微信清掉（`voice_unavailable`）。

## 目录结构

```
index.js                宿主入口（spawn 侧车 + 注册工具）
lib/sidecar.js          侧车协议客户端（按行 JSON）
lib/runtime.js          解释器定位（uv / pythonPath）
lib/tools.js            工具白名单 + 注册
vendor/wechat/          Python 侧车（wechat_core / wechat_image / wechat_asr / exportcore …）
scripts/                wechat-imgkey.py、wechat-extract-text.ps1 兜底脚本
test/                   测试
docs/                   上游原版详细说明
```

## 开发 / 测试

```sh
npm test   # node --test test/sidecar.test.js test/tools.test.js test/sidecar-epipe.test.js test/mirror-gc.test.js test/live/wxinstances.test.js
```

## 许可与致谢

MIT。基于 [lanxiake](https://github.com/lanxiake) 的 `dsh-vyra-wechat-local`；`vendor/wechat/` 主要来自 [lumii](https://github.com/lumii)（MIT），`wxkey4.py` 改写自 sunhanaix/pc_wechat_exp。详见 `THIRD_PARTY_NOTICES.md`。
