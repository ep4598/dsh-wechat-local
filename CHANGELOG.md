# 变更记录 / Changelog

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
- 本仓库：<https://github.com/yingchaoqi/dsh-wechat-local>
