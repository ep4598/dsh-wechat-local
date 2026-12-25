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

## 本版（0.9.5）改了什么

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
