# dsh-wechat-local

把 **PC 微信** 接进 DeepSeek Harness（DSH）：让 Agent 读你自己的本机微信（会话、聊天记录、图片、未读、检索、导出），也能以你本人身份发消息；附带一个完整的「微信 Live」面板。

> 基于 [lanxiake/dsh-vyra-plugins](https://github.com/lanxiake/dsh-vyra-plugins) 的 `dsh-vyra-wechat-local` 0.9.4（MIT）修改，重点修 **微信 4.2.1.x 图片解密**。原版权与许可保留在 `LICENSE` / `THIRD_PARTY_NOTICES.md`。
> 上游原版的完整说明（Live 面板、导出、备份、画像等细节）见 [docs/README-upstream.md](docs/README-upstream.md)。

## 安装

```sh
dsh plugin --profile web add dsh-wechat-local
```

前提：

- **Windows**；本机微信 4.x **已登录并在运行**（只读本机数据库，不注入、不改微信）
- Python 依赖 `pycryptodome`、`zstandard`
  - 默认用 `uv` 拉起（`uv run --with pycryptodome --with zstandard`）
  - 没有 uv：在 `cordis.patch.yml` 的 `config.pythonPath` 填一个装了这两个包的 `python.exe`
- DSH `0.3.0-rc.x`（也兼容 `0.2.2-rc.x`）

## 新手用法

装好后不用背命令：在 DSH 里开一个普通会话，直接用自然语言说要做什么，Agent 会去调下面的工具。第一次可以先说「检查一下微信插件环境」（`check_env`）；多开时先说「列一下微信账号」（`list_accounts`）。

- 上面安装命令里的 `--profile web` 只是示例，**换成你启动 DSH 用的 profile**（桌面版通常是 `desktop`）。
- 装完若看不到工具或面板，重启一次 DSH。左侧栏应出现 **微信 Live**；没有的话去 **设置 → 微信 Live → Live 设置**，打开「在左侧菜单显示「微信 Live」」。
- 插件只读本机**已登录、正在运行**的 PC 微信。报 `env_not_ready` 时先确认微信已登录，再让 Agent 调 `check_env` 看具体原因。

### 常见需求 → 直接这么说

| 想做什么 | 对 Agent 说 | 背后调用的工具 |
|---|---|---|
| 看有哪些会话 / 找某个人 | 「我最近和谁聊过？」「找一下阿明的会话」 | `list_sessions`（可带 `query`） |
| 读聊天记录 | 「读一下我和阿明最近 20 条聊天」 | `read_history`（`talker`、`limit`、`before_ts`） |
| 搜旧消息 | 「在微信里搜一下谁提过『报销』」 | `search_messages`（`keyword`，可带 `talker` / `since` / `until`） |
| 看图片 | 「看看阿明发的这张图」 | `wechat_read_image`（`talker` + `local_id` + `ts`） |
| 导出 | 「把和阿明的聊天导出成 Markdown 到 `D:\微信导出`」 | `export_chat`（`out_dir` 必填，可带 `format` / `split`） |
| 看未读 / 新消息 | 「我有哪些没回？」 | `list_unread`、`poll_new` |
| 直接浏览 | 左侧栏点 **微信 Live** | 聊天、用户画像、AI Agent、朋友圈、通讯录、资源浏览、聊天分析、导出、数据库备份 |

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

### 例 2：搜消息、读图、导出长这样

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

### 微信 Live 面板

左侧栏的 **微信 Live** 是独立面板（不是设置页）：顶部导航可切到聊天、用户画像、AI Agent、朋友圈、通讯录、资源浏览、聊天分析、导出、数据库备份，点开就能看，不需要先让 Agent 调工具。侧栏没有这一项时，去 **设置 → 微信 Live → Live 设置** 打开「在左侧菜单显示「微信 Live」」，或直接点那里的「打开微信 Live」。

### 用之前要知道

- **发送默认只校验**：`send_text` / `send_file` / `send_batch` / `reply_to` 默认 `dry_run=true`；要真发必须明确说，Agent 才会传 `dry_run=false`（以你本人身份发出，不可撤回）。
- **实时监听默认开着**（`watch: true`）：若在「回复策略」里配了名单并选「直接代回」，新消息会被自动回复。不想这样就把名单改成「起草确认 / 只提醒」或关掉监听。
- **多开必须带 `account`**：先用 `list_accounts` 查账号，再让 Agent 每次传对应的 `account`，否则可能读到另一个号。
- **隐私**：数据只在本机处理；导出文件、画像、Live 缓存留在本机，`%TEMP%\lumii-wechat-mcp` 里的明文镜像在 sidecar 退出/下次启动时清理（0.9.6 起）。
- 图片 / 语音取不到、发送不可用等限制见下面的「已知问题 / 限制」。

## 功能

| 类 | 工具 |
|---|---|
| 账号 | `list_accounts` |
| 读 | `list_sessions` `read_history` `search_messages` `poll_new` `list_unread` `wechat_read_image` |
| 发 | `send_text` `send_file` `send_batch` `reply_to`（默认 `dry_run=true`，真发以本人身份） |
| 导出 | `export_chat`（md / html / json / csv / pdf） |
| 画像蒸馏 | `wechat_digest` `wechat_profile_get` `wechat_profile_save` `wechat_distill_state` `wechat_distill_clear` |
| 诊断 | `check_env` |

- **微信 Live 面板**：聊天、用户画像、AI Agent、朋友圈、通讯录、资源浏览、聊天分析、导出、数据库备份（另有两个隐藏页：年度报告、我的足迹）
- **实时监听（watch，默认开启）**：按名单策略处理新消息 → 只提醒 / 起草确认 / 直接代回
- **图片后台解密**：`wechat_read_image` 直接返回图片（不需要打开微信窗口）

## 本版（0.9.6）改了什么

- **修复明文镜像泄漏（GC）**：`%TEMP%\lumii-wechat-mcp\mirror-<pid>` 以前每次 sidecar 重启都留一份（约 1GB，曾一天积到 6GB）。
  - 正常退出（`shutdown` / stdin 关闭）时用 `atexit` 删掉自己的 `mirror-<pid>`；
  - 启动时清扫主人已死的旧 `mirror-*`：每个进程在镜像目录里放 `owner.lock` 并长驻独占锁，锁能抢到就说明原进程已死；旧版没有锁的目录按名字里的 PID 探活兜底；
  - 宿主超时强杀（Windows `TerminateProcess`）不走 `atexit`，但操作系统会释放文件锁，下次启动即回收。
- **顺带清理其它临时缓存**：`WORK/image`、`WORK/voice` 超过 30 天或目录合计超过 256MB 时从最旧的删；强杀残留的 `lumii-pdf-*` 在启动时清理。
- **修复「微信没开」误判**：微信 4.x 的账号目录是 `<wxid>_<4位hex>`，wxid 不一定以 `wxid_` 开头（本机账号 `EP_945` 的目录是 `EP_945_6e25`）。旧检测只认 `wxid_*`，`instances()` 为空 → `running: false` → Live 顶栏显示「微信没开」，其实 `Weixin.exe` 正在运行；现在按通用目录规则解析。
- README 新增新手用法、常见场景、真实调用示例与 Live 面板说明；测试新增 `test/mirror-gc.test.js`。

## 0.9.5 改了什么

- **微信 4.2.1.x 图片解密修复**：容器页脚裁剪、XOR 兜底链、密钥离线派生（本机 4.2.1.57 实测）
- **图片密钥离线派生 + 自愈**：`aes_key = MD5(str(cfgDword) + wxid)[:16]`，`cfgDword` 从 kvcomm 的 `key_<code>_*.statistic` 文件名读，`xor = cfgDword & 0xFF`；缓存失效时插件自动重算，不用点图、不用扫内存
- `read_image` 与 DSH 内置 `read_image` 撞名 → 注册名改为 `wechat_read_image`
- `engines.dsh` 放宽到 0.3.x
- 新增兜底脚本：`scripts/wechat-imgkey.py`（密钥内存扫描重抓）、`scripts/wechat-extract-text.ps1`（微信「AI 处理 → 提取文字」OCR）
- 内部标识批量重命名（`vyra_*` → `ep_*`）
- 完整变更见 [CHANGELOG.md](CHANGELOG.md)

## 已知问题 / 限制

1. **只实测了微信 4.2.1.57（Windows）+ DSH 0.3.0-rc.5**。上游只验证过 4.1.15.x；其它版本可能有字段/图片不兼容（插件会打 `version_warning` 提醒）。
2. **图片有时只有缩略图**：原图/中图被微信清理过时，`wechat_read_image` 退回缩略图（`variant: thumb`，可能很小、文字看不清）。文字类图片（预约图、截图、表格）建议配合 `scripts/wechat-extract-text.ps1`，用微信自带「提取文字」OCR 兜底。
3. **图片密钥依赖 kvcomm 缓存**：若 `%APPDATA%\Tencent\xwechat\*\kvcomm` 里没有 `key_<code>_*.statistic`，离线派生会失败；可跑 `scripts/wechat-imgkey.py`（`pip install wechatauto-replica`，微信运行中，约 13 秒）内存扫描兜底。
4. **发送类功能缺依赖**：`send_config` 模块在开源 vendor 里没有（上游也缺）。`check_env` 会报 `send_config_error: ModuleNotFoundError`、`can_send: false` → `send_text` / `send_file` / `send_batch` / `reply_to` 很可能不可用。本仓库主要保证**只读**链路（读消息 / 读图 / 检索 / 导出）。
5. **实时监听默认开启（`watch: true`）**：若配了名单并选「直接代回」，新消息会**以你本人身份自动回复**。不想自动发，把名单改成「起草确认 / 只提醒」或设 `watch: false`。
6. **发送/部分 UI 操作会抢前台几秒**；用户正在用键鼠时会等空闲（`user_busy`）。
7. **语音转写**需要额外装 `pilk` + `sherpa-onnx`，模型约 80MB 首次下载；未装时只影响语音相关。
8. 上游已知小瑕疵：`index.js` 只把前 5 个 watch 配置传给 watcher（`voiceAutoDownload` / `maxImagesPerBatch` / `maxImageBytes` 在 cordis.patch.yml 里改不生效）。
9. **npm 首次发布过 staged publishing**：新包第一次 publish 会先放 `0.0.0-stage` 占位，真正的版本要维护者在 npmjs.com 批准后才上线。

## 目录结构

```
index.js / client.js   宿主入口 / 前端
lib/                   侧车、监听、Live 前端逻辑
src/                   前端源码
vendor/wechat/         Python 侧车（wechat_core.py / wechat_image.py / ep_*.py …）
scripts/               wechat-imgkey.py、wechat-extract-text.ps1 等脚本
test/                  测试
docs/                  上游原版详细说明
```

## 开发 / 测试

```sh
npm test   # node --test … + client 检查（需 devDependencies 的 esbuild）
node --test test/sidecar.test.js test/tools.test.js
```

## 许可与致谢

MIT。基于 [lanxiake](https://github.com/lanxiake) 的 `dsh-vyra-wechat-local`；`vendor/wechat/` 主要来自 [lumii](https://github.com/lumii)（MIT），`wxkey4.py` 改写自 sunhanaix/pc_wechat_exp。详见 `THIRD_PARTY_NOTICES.md`。
