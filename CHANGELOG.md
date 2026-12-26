# 变更记录 / Changelog

## 1.0.0 — 2026-12-26

### 重构：精简为只读工具插件

- **移除**前端与「复刻微信」层：`client.js`、`src/`（Live 面板 + 设置页）、`lib/live/*`、`lib/watch.js`、`lib/batch.js`、`locale/`，以及 `/api/wechat-live/*`、媒体/头像/朋友圈路由。
- **移除**后台能力：watch 实时监听/代聊、AI Agent 桥、画像蒸馏（wechat_digest / wechat_profile_* / wechat_distill_*）、知识库（kb_*）、标签（tag_*）、自动回复（autoreply_*）、发送族（send_text / send_file / send_batch / reply_to / repair_env）。
- **Python 侧车**：`ep_sidecar.py` 去掉 ep_live / ep_sns / ep_avatar / ep_image / ep_voice 注入；`app.py` 的 TOOLS / DISPATCH 收敛到 12 个只读工具，`check_env` 改为只读自检（不再依赖 wechat_sender）；删除 `wechat_sender.py` / `wechat_tags.py` / `autoreply.py` / `knowledge.py` / `localstore.py` 及窗口自动化脚本。
- **清死代码**：`app.py` 再删掉 33 个已从 DISPATCH 摘除的函数（`tool_send` / `tool_reply` / `tool_tag_*` / `tool_kb_*` / `tool_ar_*` / `tool_digest` / `tool_distill_*` / `tool_profile_*` / `tool_repair_env` / `_hook_send` / `_send_with_retry` / `_code_of` 等）、旧的 `_CORE/_MEDIA/_WATCH/_TAGS/_DISTILL/_KB_AR/_HOOK` 指令常量，以及 `main()` 里的 `--tag-worker` 分支。
- **保留**：`list_accounts` / `list_sessions` / `read_history` / `search_messages` / `list_unread` / `poll_new` / `read_image`（注册名 `wechat_read_image`）/ `transcribe_voice` / `preview_export` / `export_chat` / `check_env` / `locate_db`。
- 宿主 `index.js` 精简为「spawn 侧车 + 注册工具 + 最小管理 RPC（status/restart/diagnose/accounts）」；`package.json` 移除 client 构建与 esbuild 依赖，版本升 1.0.0。
- 测试面收敛：删除覆盖已移除功能的测试，保留 `sidecar` / `tools` / `sidecar-epipe` / `mirror-gc` / `wxinstances`。

### 文档

- `README.md` / `README.en.md` 重写为只读插件的说明（保留新手用法与调用样例，去掉 Live / 发送 / 监听 / 画像）。

## 0.9.6 — 2026-12-26

### 修复

- **修复 `%TEMP%\lumii-wechat-mcp\mirror-<pid>` 明文镜像泄漏**（每次 sidecar 重启约留 1GB，曾一天累计 6GB）：
  - 每个进程在镜像目录里放 `owner.lock` 并长驻独占锁；正常退出（`atexit`）删掉自己的目录；
  - 启动时清扫 `WORK` 下主人已死的 `mirror-*`：能抢到 `owner.lock` 说明原进程已死；被宿主超时强杀（Windows `TerminateProcess`，不走 `atexit`）时锁由操作系统释放，下次启动回收；
  - 0.9.6 之前没有锁的旧目录按名字里的 PID 探活兜底（Windows 用 `OpenProcess` 查询，不用会杀进程的 `os.kill(pid, 0)`）；
  - 刚创建 10 秒内的目录不扫，避免和正在启动的进程抢。
- **其它临时缓存清理**：`WORK/image`、`WORK/voice` 超过 30 天或目录合计超过 256MB 时从最旧删起；强杀残留的 `lumii-pdf-*`（>24h）在启动时清理。
- **修正「微信没开」误判**：`wxinstances` 认账号目录的正则只认 `wxid_*` 开头。本机账号 `EP_945` 的目录是 `EP_945_6e25`，`Weixin.exe` 明明在跑（5 个进程）却 `instances()` 为空 → `accounts_detailed()` 全 `running:false` → Live 顶栏显示「微信没开」。现在按 `<wxid>_<4位hex>` 通用解析（与 `wechat_core._accounts_under` 同一口径），实测返回 `EP_945`（pid 8552）。

### 文档

- `README.md` / `README.en.md`：新增「新手用法」——常见场景表、`list_sessions` / `read_history` / `search_messages` / `wechat_read_image` / `export_chat` 的调用与返回样例、微信 Live 面板入口、注意事项。
- 版本号升到 0.9.6；`package-lock.json` 的版本字段同步。

### 测试

- 新增 `test/mirror-gc.test.js`：隔离 TEMP 下验证启动清扫、正常退出清理、活锁保护、强杀后回收、旧版 PID 兜底与缓存清理；已加入 `npm test`。
- 新增 `test/live/wxinstances.test.js`：非 `wxid_` 前缀的账号目录（`EP_945_6e25`）也能解析出 wxid，`all_users` 等路径不会误命中。

## 0.9.5 — 2026-12-26

基于上游 `dsh-vyra-wechat-local` 0.9.4（[lanxiake/dsh-vyra-plugins](https://github.com/lanxiake/dsh-vyra-plugins)，MIT）的修复版。

### 修复

- **微信 4.2.1.x 图片解密**（`vendor/wechat/wechat_image.py`）：
  - 容器在图片结束标记后带页脚（≤32 字节）时，先裁掉页脚再验完整图；
  - XOR 兜底链：文件尾反推 → 传入 `xor_key` → 缓存 `xor_key` → `0xFE`；
  - 缓存 key 失效时不再误报「本地缺图」。
- `wechat_read_image` 注册名与 DSH 内置 `read_image` 撞名的问题（改名注册）。

### 新增

- **图片密钥离线派生**：`aes_key = MD5(str(cfgDword) + wxid)[:16]`（16 个 ASCII 字符 = 原始 16 字节），
  `xor = cfgDword & 0xFF`；`cfgDword` 取自 kvcomm 缓存文件名 `key_<code>_*.statistic`。
  `image_aes_key()` 的顺序改为：缓存 → 离线派生（毫秒级，纯磁盘）→ 内存扫描。
- `wechat_core.image_message()` 取图失败时自动走 `image_aes_key()` 离线派生自愈并重试。
- `scripts/wechat-imgkey.py`：密钥内存扫描兜底重抓（约 13 秒，依赖 `wechatauto-replica`）。
- `scripts/wechat-extract-text.ps1`：用微信自带「AI 处理 → 提取文字」做 OCR 兜底。
- `engines.dsh` 放宽：`>=0.2.2-rc.1 <0.3.0 || >=0.3.0-rc.1 <0.4.0`。

### 兼容性

- 实测：微信 4.2.1.57（Windows）、DSH 0.3.0-rc.5。
- 上游已验证的 4.1.15.x 行为未改动。

### 上游

- 上游：<https://github.com/lanxiake/dsh-vyra-plugins>（`plugins/vyra-wechat-local`，0.9.4，MIT）
- 本仓库：<https://github.com/ep4598/dsh-wechat-local>
