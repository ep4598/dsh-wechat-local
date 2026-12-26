# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "pycryptodome>=3.20",
#     "zstandard>=0.22",
#     "pilk>=0.2",
#     "sherpa-onnx>=1.10",
#     "numpy>=1.24",
# ]
# ///
"""微信 MCP Server 的共享实现（MCP stdio 传输，JSON-RPC 2.0）。

**三份入口，一份公共层**：`lite/server.py`、`pro/server.py`、`pro-hook/server.py` 只负责
把同目录的 `edition.py` 与 `common/` 放到 `sys.path` 上，然后导入本模块。档位在入口层固定，
不做运行期切换。统一版包含全部能力：32 个工具（基础读写发送 + 记录导出 + 媒体解析 + 用户蒸馏 + 知识库 + 自动回复）。
发送模式由配置决定：foreground（默认，零注入窗口投递）/ background（优先走 hook，不可用时回退）。

工具（详见 TOOLS）：list_sessions / read_history / poll_new / search_messages /
preview_export / export_chat / list_unread /
check_env / locate_db / list_accounts / repair_env / send_text / send_file / send_batch / reply_to /
tag_plan / tag_start / tag_status / tag_cancel，以及 **pro/pro-hook 追加**的 read_image /
transcribe_voice / wechat_digest / wechat_distill_state / wechat_distill_clear /
wechat_profile_save / wechat_profile_get / kb_search / kb_save / kb_delete / autoreply_rules /
autoreply_drafts / autoreply_stats。
其中 read_image 返回的是 MCP 的 **image 内容块**（内联 base64 位图），其余工具返回 text。

发送前依次校验：环境 → 目标会话（数据库锚点）→ 输入落地 → 发送生效；任一不过即中止（fail-closed）。
只读部分不改动任何微信文件；pro/lite 的发送走「OCR 定位 + SendInput」（零注入），pro-hook 优先走 hook。

协议约定：
- 支持协议版本见 SUPPORTED_PROTOCOL_VERSIONS，`initialize` 时按客户端请求协商；
- stdout 只输出换行分隔的 JSON-RPC 消息；业务代码里的 print 一律被重定向到 stderr；
- 依赖缺失时仍能完成握手与 tools/list，调用相关工具时返回带安装命令的错误，`check_env` 报告依赖状态。
"""
import json
import sys
import os
import traceback

SERVER_NAME = "wechat-chat"
SERVER_VERSION = "0.12.0"
# 新 → 旧；客户端请求的版本在列表中则原样回应，否则回应最新版（由客户端决定是否断开）
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

# JSON-RPC 2.0 标准错误码
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# 档位：已合并为统一版（unified），不再有 lite/pro/pro-hook 分裂。
#
# 入口带一份 `edition.py`（`EDITION = "unified"`），用它定位技能包路径 `PROFILE_DIR`。
try:
    from edition import EDITION as _BUILT_EDITION, PROFILE_DIR
except ImportError:                       # 直接 `python common/app.py` 调试时按 unified 处理
    _BUILT_EDITION = "unified"
    PROFILE_DIR = os.path.join(os.path.dirname(HERE), "wechat-chat-mcp")

EDITION = _BUILT_EDITION
# initialize 里给人看的档位名。统一版之后只剩一个档位，不必再做映射表。
EDITION_LABEL = "统一版"

import wechat_core as core  # noqa: E402
import wechat_health  # noqa: E402
import exportcore as _export  # noqa: E402
import preview as _preview  # noqa: E402


def log(*a):
    print("[wechat-mcp]", *a, file=sys.stderr, flush=True)


def format_tool_error(exc):
    """工具异常收成一行非空的 `ERROR:` 文本。

    不能只写 `ERROR: {exc}`：`StopIteration` 的 `str()` 是空串，客户端只能看到 `ERROR:`，
    盯梢每拍都无法判断该等微信还是该修代码。类型名永远在，空文案再退回 `repr`。
    """
    name = type(exc).__name__
    detail = str(exc).strip()
    if not detail:
        detail = repr(exc)
    return f"ERROR: {name}: {detail}"


def force_utf8_stdio():
    """把三个标准流的编码钉成 UTF-8。

    为什么必须显式钉：Windows 上**重定向/管道时 Python 用 ANSI 代码页**（本机 cp936），
    于是带中文的 CLI 输出会变成 GBK 字节，
    任何按 UTF-8 读的下游（jq、Node、别的 MCP 客户端）都会解析失败。
    实测两个打包产物在 CLI 路径上都是这样——**与打包器无关**，是 `main()` 里那句 reconfigure
    只在 stdio 主循环路径上生效、而 `--xxx` 那几个诊断开关在它之前就打印了。
    """
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def _resolve(talker):
    if not talker:
        return None
    return core.resolve_talker(talker)


def _resolve_or_error(talker):
    """解析会话；失败时给出**近似候选 + 可选清单**（避免宽松匹配发错人）。返回 (talker|None, error|None)。

    为什么要截断可选清单：本机 287 个会话时，一次失败会把**全部会话**塞进错误文本
    （实测 39KB），Agent 的上下文直接被这一句占满。相似候选留 5 个、可选清单留 12 个，
    剩下的让 Agent 用 `list_sessions(query=…)` 自己查。
    """
    if not talker:
        return None, "talker 为空（需要会话显示名或 wxid/群号）；先用 list_sessions 拿确切名字"
    t = _resolve(talker)
    if t:
        return t, None
    try:
        near = core.suggest_talkers(talker)[:5]
    except Exception:
        near = []
    near_s = "；".join(f"{r['name']}({r['talker']})" for r in near) if near else ""
    try:
        opts_all = core.sessions()
    except Exception:
        opts_all = []
    opts = "；".join(f"{s['name']}({s['talker']})" for s in opts_all[:12])
    if len(opts_all) > 12:
        opts += f"；…另有 {len(opts_all) - 12} 个（用 list_sessions(query=…) 查）"
    if not opts:
        opts = "（会话列表读取失败）"
    head = (f"「{talker}」不能唯一确定（相似会话：{near_s}）——请从里面挑**确切的一个**"
            if near_s else f"未找到会话「{talker}」")
    return None, (f"{head}。本工具**严格匹配**（需与显示名或 wxid/群号完全一致），"
                  f"歧义或部分匹配一律拒绝以免发错人。可选会话：{opts}")


def _get_fix_suggestion(error_code):
    """根据错误码返回可操作的修复建议（P0-B 增强）。"""
    suggestions = {
        "env_not_ready": "环境没就绪：微信没运行、或主窗口不可见（收进托盘）。窗口**最小化**时工具已会"
                         "自己恢复一次（不动）；**收进托盘不强显**——那是用户自己收的，不去把它弹出来。"
                         "这条已经自动排队，发送门恢复后盯梢回路自己补发。"
                         "**锁屏不再拦 send_text / send_file / send_batch**（都走窗口消息投递，锁屏照发）；"
                         "只有 reply_to（引用回复）还走模拟键鼠，锁屏期间确实发不出去——"
                         "别自己去点、也别叫用户去点，解锁后发送门自己恢复、积压由盯梢回路自动补发。",
        "target_unconfirmed": "没能确认目标会话（发送层 fail-closed：**一个字都没输入**，不会发错、也不会重复）。"
                              "这条已经自动排队、盯梢回路会自己补发——不用改内容，也不用转人工。",
        "target_not_found": "未找到目标会话，请先用 list_sessions 确认会话名称或 talker ID。",
        "busy": "另一个微信操作正在进行（发送/读取有互斥锁）。等几秒后重试即可，不用做别的。",
        "user_busy": "用户正在用电脑（键鼠没停下来），发送会抢前台几秒，工具已排队等待但超时放弃——"
                     "**一个字都没输入、没有任何东西发出去**。过一会儿再发；别连着重试刷屏。",
        "input_not_landed": "输入框定位失败。建议：1) 确保微信窗口完全可见；2) 稍后重试；3) 检查微信版本（推荐 4.x）。",
        "send_unconfirmed": "回车/点发送后输入框仍有文字，消息没发出去。输入框已在下次尝试时清空，可直接重试。",
        "send_not_confirmed": "已按回车但读库没看到新消息——可能真发出去了、只是还没落库，也可能发到了别处。"
                              "**不要自动重发**：先 read_history 看一眼该会话，或请用户人工确认。",
        "quote_not_found": "未找到要引用的消息。建议：1) 确认引用文字准确；2) 该消息在聊天区可见；3) 使用消息原文而非摘要。",
        "verification_failed": "目标会话校验失败。建议：1) 确认微信已打开正确的会话；2) 会话中有足够的历史消息用于校验。",
        "attachment_not_landed": "附件没能进输入框（文件对话框没弹、或路径没写进去）。重试一次；仍失败则改用 send_text 告知用户手动发。",
        "attachment_missing": "本地文件不存在或不可读，请核对绝对路径后重试。",
        "clipboard_failed": "写剪贴板失败（偶发被其它程序占用）。等几秒重试即可。",
        "bad_args": "参数错误，请检查输入参数是否完整且格式正确。",
        "not_found": "没找到这条消息：核对 talker 与 local_id（要用 read_history/poll_new 返回的那个），"
                     "必要时把该消息的 ts 一并传入精确定位。",
        "not_image": "这条 local_id 指向的不是图片消息；图片消息要用 read_history 返回的 type=3 那条。",
        "image_key_missing": "图片 AES 密钥还没抓过：让用户先在微信里点开一张图（大图界面），"
                             "再跑一次 `wechat-mcp.exe --image-key`（抓一次即可，账号级）。",
        "image_missing": "图没落到本地（原图与中图都缺，微信清过的图永久缺失）。如实告诉用户取不到，别编内容。",
        "voice_unavailable": "这条语音的音频本地已经没有了（微信清理过），永久缺失；"
                             "如实告诉用户听不到，**不要编内容**。",
        "asr_unavailable": "本地语音转写没就绪：装依赖（pip install pilk sherpa-onnx numpy）"
                           "或用 `wechat-mcp.exe --download-asr-model` 下载模型。",
        "asr_failed": "转写过程出错，可重试一次；连续失败则检查模型文件是否完整。",
    }
    return suggestions.get(error_code, "请检查微信窗口状态并重试，或查看 detail 字段了解详情。")


def _fail(error_code, message, **extra):
    """失败的**统一信封**——所有工具的任何失败出口都必须走这里。

    为什么要有它：以前十几处「参数校验不过就提前返回」各写各的，形状是
    `{"ok": False, "error_code": ..., "error": ...}`——字段叫 `error` 而不是 `detail`，
    而且**少了 `stage` 和 `suggestion`**。对照发送路径的失败返回（有 `detail`/`stage`/`suggestion`），
    Agent 拿到的形状随「错在哪一步」而变，同一份提示词没法覆盖，只能靠猜。

    现在统一成一条契约：任何失败都返回
    `{ok: false, detail, error_code, stage, suggestion}`（+ 调用方自己的字段）。
    """
    out = {"ok": False, "detail": message, "error_code": error_code,
           "stage": _stage_of(error_code), "suggestion": _get_fix_suggestion(error_code)}
    out.update(extra)
    return out


# 错误码 → 发送前状态机的**档位**：让 Agent 一眼看出卡在「环境/窗口/目标/输入/发送」哪一道。
# 与 `wechat_sender.preflight` 的 stage 一致（proc/window/restore/size/foreground 归到 env/window）。
_STAGE_BY_CODE = {
    "env_not_ready": "env",        # 进程未运行 / 窗口不可用 / 还原失败 / 前台切不到
    "target_unconfirmed": "target",
    "target_not_found": "target",
    "verification_failed": "target",
    "input_not_landed": "input",
    "send_unconfirmed": "input",
    "attachment_not_landed": "attachment",
    "attachment_missing": "attachment",
    "send_not_confirmed": "send",
    "ui_unresponsive": "send",     # UI 冻结（已自动恢复）
    "busy": "lock",
    "user_busy": "idle",           # 发送前的空闲闸（用户正在用电脑，排队超时后放弃）
    # 媒体读取（read_image / transcribe_voice）
    "not_found": "media",
    "not_image": "media",
    "image_key_missing": "media",
    "image_missing": "media",
    "voice_unavailable": "media",
    "asr_unavailable": "media",
    "asr_failed": "media",
}


def _stage_of(code):
    return _STAGE_BY_CODE.get(code or "", "unknown")


def tool_sessions(args):
    """列出会话；带 query 时按关键词过滤（让 Agent 在发送前就能拿到**确切名字/talker**）。

    过滤**大小写不敏感**：与 `core.resolve_talker` 同一口径——用户敲 `loop` 也得能
    查出 `Alice`，否则「先查再发」这条最自然的路会在第一步就断掉。
    """
    rows = core.sessions()
    q = str((args or {}).get("query") or "").strip().lower()
    if q:
        rows = [r for r in rows
                if q in r["name"].lower() or q in r["talker"].lower()
                or q in (r.get("last") or "").lower()]
    return rows


def tool_history(args):
    talker, err = _resolve_or_error(args.get("talker"))
    if err:
        return _fail("target_not_found", err)
    return core.history(talker, int(args.get("limit") or 10), int(args.get("before_ts") or 0))


# `read_image` 取不到图时**逐因给话**。原先四种情形压成一句「不是图片 / 图没落到本地 /
# 原始图与中图都缺」——而最常见的那个（**图片 AES key 还没抓过**）根本没在里面，调用方照着
# 那句话只会去查不存在的文件缺失。每句都要能落到「下一步做什么」。
_IMAGE_WHY = {
    "not_found": "这个会话里没有这条 local_id（会话选错了？local_id 要用 read_history/poll_new 返回的那个）",
    "not_image": "这条是图片消息才能取图，该 local_id 指向的不是图片",
    "no_key": ("取不到：**图片 AES 密钥还没抓过**（图片是加密落盘的，key 不在消息里、也不在配置文件里，"
               "只能从微信进程内存里扫出来）。跑一次 `wechat-mcp.exe --image-key` 即可——先在微信里"
               "点开一张图片（大图界面）再跑，抓一次之后所有图都能解"),
    "no_file": "图没落到本地：原图与中图都缺（微信清过的图，缺失是永久的）",
}
# 取图失败 → 稳定错误码（Agent 按码决策，不必读中文 detail）
_IMAGE_CODE = {"not_found": "not_found", "not_image": "not_image",
               "no_key": "image_key_missing", "no_file": "image_missing"}


def tool_image(args):
    """取一张图片消息的**内容**（解密后的位图，base64 内联返回）。

    为什么要它（2026-10-11）：`read_history` 只给 `image_path`（本地路径）。**同机** Agent
    能自己读文件，但**跨机 / 通用 MCP 客户端**读不到——而 MCP 本来就支持工具结果内联图片
    （`{"type":"image","data":<base64>,"mimeType"}`），这一步以前整个缺失。微信原图是加密
    `.dat`，但服务端解密早已完成、`image_path` 指向的就是明文位图，这里只是把它端上来。

    返回两个 content 块：[image（位图）, text（元信息：实际取到的是 原图还是缩略图、字节数）]。
    元信息块是必要的——`image_file` 会在原图没落盘时静默退到缩略图，不看这一块就分不清
    「图模糊」是模型的锅还是只拿到了 83×180 的缩略图。
    """
    import base64
    talker, err = _resolve_or_error(args.get("talker"))
    if err:
        return _fail("target_not_found", err)
    m, why = core.image_message(talker, args.get("local_id"), ts=int(args.get("ts") or 0))
    if not m:
        return _fail(_IMAGE_CODE.get(why, "image_missing"), _IMAGE_WHY.get(why, "取不到这张图"))
    p = m.get("image_path") or ""
    try:
        with open(p, "rb") as f:
            raw = f.read()
    except OSError as e:
        return _fail("image_missing", f"读取解密后的图片失败：{e}")
    mime = "image/png" if p.lower().endswith(".png") else "image/jpeg"
    meta = {"talker": talker, "local_id": m.get("local_id"), "ts": m.get("ts"),
            "path": p, "bytes": len(raw),
            "variant": "thumb" if os.path.basename(p).startswith("thumb_") else "hd"}
    return {"_mcp_content": [
        {"type": "image", "data": base64.b64encode(raw).decode(), "mimeType": mime},
        {"type": "text", "text": json.dumps(meta, ensure_ascii=False)},
    ]}


def tool_transcribe(args):
    """把一条语音消息转成文字（**本地 ASR，全本地、不外传**）。

    Agent 先在 read_history/poll_new 里看见语音消息的 `local_id`，再用它单独转写——
    不做成"自动内联转写"：模型加载与推理有成本，只转真正要看的那几条。
    """
    talker, err = _resolve_or_error(args.get("talker"))
    if err:
        return _fail("target_not_found", err)
    m = core.voice_message(talker, args.get("local_id"), ts=int(args.get("ts") or 0))
    if not m:
        return _fail("voice_unavailable",
                     "取不到这条语音的音频：不是语音消息 / 找不到该 local_id / "
                     "VoiceInfo 里没有音频（较老的语音数据会被微信清掉，缺失是永久的）")
    import wechat_asr
    ok, why = wechat_asr.available()
    if not ok:
        return _fail("asr_unavailable", why)
    import time as _t
    t0 = _t.perf_counter()
    try:
        text = wechat_asr.transcribe(m["voice_path"])
    except Exception as e:
        return _fail("asr_failed", f"转写失败：{type(e).__name__}: {e}")
    return {"ok": True, "talker": talker, "name": _display_name(talker),
            "local_id": m.get("local_id"), "time": m.get("time"), "text": text,
            "elapsed_ms": round((_t.perf_counter() - t0) * 1000),
            "model": "paraformer-zh-small（sherpa-onnx，本地）"}


def tool_poll(args):
    return core.poll(int(args.get("since_ts") or 0))


def _display_name(talker):
    try:
        return core.names().get(talker) or talker
    except Exception:
        return talker


def tool_search(args):
    talker = args.get("talker")
    if talker:
        talker, err = _resolve_or_error(talker)
        if err:
            return _fail("target_not_found", err)
    keyword = str(args.get("keyword") or "")
    since, until = int(args.get("since") or 0), int(args.get("until") or 0)
    limit = int(args.get("limit") or 50)
    offset = max(0, int(args.get("offset") or 0))
    if args.get("preview"):
        return _preview.preview_search(keyword, talker, since, until, limit)
    return core.search_messages(keyword, talker, since, until, limit, offset=offset)


def _export_args(args):
    """导出/预览共用的参数校验与默认值 → `(kwargs, error)`。"""
    bad = _export.bad_args(args)
    if bad:
        return None, _fail("bad_args", "参数不合法：" + "；".join(bad), invalid=bad)
    since, until = int(args.get("since") or 0), int(args.get("until") or 0)
    limit = int(args["limit"]) if args.get("limit") is not None else _export._SCAN_LIMIT
    return {"since": since, "until": until, "limit": limit,
            "format": args.get("format") or "md", "split": args.get("split") or "none"}, None


def tool_preview_export(args):
    talker = args.get("talker")
    keyword = (args.get("keyword") or "").strip()
    if not talker and not keyword:
        return _fail("bad_args", "talker 或 keyword 至少给一个"
                                 "（keyword 不给 talker = 全库预览）")
    if talker:
        talker, err = _resolve_or_error(talker)
        if err:
            return _fail("target_not_found", err)
    kw, err = _export_args(args)
    if err:
        return err
    if talker:
        return _preview.preview_chat(talker, kw["since"], kw["until"], keyword, kw["limit"])
    return _preview.preview_many(keyword, kw["since"], kw["until"], kw["limit"],
                                 int(args.get("max_sessions") or _export._MAX_SESSIONS))


def tool_export_chat(args):
    talker = args.get("talker")
    keyword = (args.get("keyword") or "").strip()
    out_dir = args.get("out_dir")
    if not out_dir:
        return _fail("bad_args", "out_dir 必填（导出目标目录的绝对路径）")
    if not os.path.isabs(out_dir):
        return _fail("bad_args", f"out_dir 必须是绝对路径：{out_dir!r}")
    if not talker and not keyword:
        return _fail("bad_args", "talker 或 keyword 至少给一个"
                                 "（keyword 不给 talker = 全库导出）")
    if talker:
        talker, err = _resolve_or_error(talker)
        if err:
            return _fail("target_not_found", err)
    kw, err = _export_args(args)
    if err:
        return err
    if not talker:
        return _export.export_many(keyword=keyword, out_dir=out_dir, media="none",
                                   max_sessions=int(args.get("max_sessions")
                                                    or _export._MAX_SESSIONS), **kw)
    return _export.export_chat(talker=talker, keyword=keyword, out_dir=out_dir,
                               media="none", **kw)


def tool_unread(_args):
    return core.unread()


def tool_status(args):
    """环境自检（只读）：微信进程是否在跑、数据目录能否定位、图片密钥/语音转写是否就绪。"""
    running, pid = wechat_health.probe()
    st = {"ok": bool(running), "running": bool(running), "pid": pid}
    if not running:
        st["reason"] = "微信未运行：打开并登录微信后重试"
    # 数据目录探测（来源可归因）：换机/自定义目录时，这一栏是排查的第一落点
    try:
        root, src = core.db_root_info()
        st["db_root"], st["db_source"], st["db_ok"] = root, src, True
    except Exception as e:
        st["db_root"], st["db_source"], st["db_ok"], st["db_hint"] = None, None, False, str(e)
    # 语音转写：模型缺了要在这里就看得出来，别等调用时才炸
    try:
        import wechat_asr
        _ok, _why = wechat_asr.available()
        st["asr"] = {**wechat_asr.deps(), "model_dir": wechat_asr.model_dir(),
                     "ready": _ok, "hint": _why}
    except Exception as e:
        st["asr"] = {"ok": False, "ready": False, "hint": f"{type(e).__name__}: {e}"}
    # 图片解密：前置是**账号级的图片 AES key**，抓一次落盘。
    try:
        import wechat_image
        _k = wechat_image.cached_aes_key()
        st["image_key"] = {"cached": bool(_k), "hint": "" if _k else
                           "还没抓过图片密钥：先在微信里点开一张图（大图界面），"
                           "再跑一次 `wechat-chat-mcp.exe --image-key`"}
    except Exception as e:
        st["image_key"] = {"cached": False, "hint": f"图片模块不可用：{type(e).__name__}: {e}"}
    # 微信版本：这套代码只在少数版本上真机验过，未知版本要**明确报出来**而不是装作没事
    try:
        st["wechat_version"] = core.wechat_version()
    except Exception as e:
        st["wechat_version"] = {"version": "", "verified": False, "hint": f"版本探测失败：{e}"}
    st["hint"] = ("微信可读" if st["ok"] else
                  "微信未运行：打开并登录微信后重试")
    return st


def tool_locate_db(_args):
    """定位本机微信 4.x 数据目录（只读诊断）。

    探测源见 `wechat_core.detect_xwechat_dirs()`：env → ini（4.x 自定义目录的权威来源）
    → 注册表 → 默认路径 → 固定盘有界扫描。返回命中的 root 与来源，以及所有候选账号，
    方便换机后一眼看出「数据目录在哪、是从哪找到的」。
    """
    try:
        root, src = core.db_root_info()
        err = None
    except Exception as e:
        root, src, err = None, None, str(e)
    try:
        import wxinstances
        accts = wxinstances.accounts_detailed()
        instances = wxinstances.instances()
    except Exception:
        accts, instances = core.list_accounts(), []
    out = {
        "found": bool(root),
        "root": root,
        "source": src,
        "accounts": [{"wxid": a["wxid"], "dir": a["dir"], "root": a["root"],
                      "source": a.get("source"), "running": a.get("running", False),
                      "pid": a.get("pid"), "hwnd": a.get("hwnd")}
                     for a in accts],
        "instances": instances,
    }
    try:
        out["wechat"] = core.wechat_version()
    except Exception as e:
        out["wechat"] = {"version": "", "verified": False, "hint": f"版本探测失败：{e}"}
    if err:
        out["error"] = err
        out["hint"] = ("未自动找到微信数据目录。可在微信「设置 → 文件管理」查看当前数据目录；"
                       "仍找不到时设置环境变量 "
                       "LUMII_WECHAT_DB=<数据目录>\\xwechat_files\\<账号>_<4位>\\db_storage，再重连本 MCP。")
    elif root:
        out["wxid"] = core.self_wxid(root)
    return out


def tool_accounts(_args):
    """多开账号清单：每个账号是否在跑、对应哪个 PID/窗口。"""
    import wxinstances
    try:
        active = core.self_wxid()
    except Exception:
        active = None
    return {
        "active": active,
        "accounts": wxinstances.accounts_detailed(),
        "instances": wxinstances.instances(),
    }


# 只读版：DSH 宿主不读 INSTRUCTIONS（只读 tools/version），这里覆盖成简洁的只读说明，
# 不再拼接上面那套「发送/标签/蒸馏/知识库/自动回复/背景发送」的旧指令（旧段落保留为死代码）。
INSTRUCTIONS = """
本服务让 Agent 以【用户本人】身份**只读**本机微信：
- list_accounts 看账号；list_sessions 列会话；read_history 读历史；search_messages 检索；list_unread 看未读。
- poll_new(since_ts) 增量盯新消息（返回 next_since_ts 供下一轮）。
- 图片：read_history/poll_new 的图片消息带 local_id，用 read_image(talker, local_id, ts) 取图（variant=hd/thumb）。
- 语音：transcribe_voice(talker, local_id, ts) 本地转写文字。
- 导出：先 preview_export 看规模，再 export_chat(out_dir=绝对路径, format=md/json/csv/html/pdf) 落盘。
- check_env 自检；locate_db 定位数据目录。多开时读写都传 account=<wxid>。
全部只读、本地处理、不改微信、不外传。
"""

TOOLS = [
    {"name": "list_sessions",
     "description": "【何时用】用户要看你**本机微信**有哪些会话、或找某个好友/群（拿到它的 talker/name）时。【别用】别人通过 Bot 找这个助手时；——那是渠道(`weixin`)的 Bot 收件箱，与本工具无关。列出**用户本人微信**的会话（显示名 + talker 标识 + 最新消息预览），先用它确定目标会话。",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "可选：按名字/talker/最新消息关键词过滤，用来快速定位目标会话"}},
         "required": []}},
    {"name": "read_history",
     "description": ("【何时用】要读**用户本人微信**里某个好友/群的聊天记录、或据此起草回复时。【别用】想读渠道(Bot)会话时；——那是渠道(`weixin`)的 Bot 收件箱，与本工具无关。读取**用户本人微信**指定会话的历史消息（按时间正序）。"
                     "talker 可传 list_sessions 返回的 name 或 wxid/群号/filehelper。"
                     "消息多时可**翻页**：返回带 `cursor`（本页最老一条 ts）与 `has_more`；要读更早的一页再调一次并传 `before_ts=cursor`（翻页不丢消息：那一页会把边界那一秒补齐，所以可能比 limit 略多几条）。"),
     "inputSchema": {"type": "object", "properties": {
         "talker": {"type": "string", "description": "会话显示名或 wxid/群号/filehelper"},
         "limit": {"type": "integer", "description": "条数，默认 10"},
         "before_ts": {"type": "integer", "description": "可选：只返回该 Unix 秒**之前**的消息（翻页用，传上一页返回的 cursor）"}},
         "required": ["talker"]}},
    {"name": "read_image",
     "description": ("【何时用】要看**用户本人微信**里某张图片的**内容**时——read_history/poll_new 返回的图片消息带 `local_id`，用它取。"
                     "【别用】文本消息（read_history 已给全文）；也别拿它当 read_history 的替代。"
                     "返回 MCP 的 **image 内容块**（base64 位图），**不是路径**——客户端可直接送进多模态模型，跨机也不用碰文件系统。"
                     "图是**服务端已解密的明文位图**（微信原图是加密 `.dat`，解密这步早已完成，别以为拿到的是密文）。"
                     "⚠️ 原图没落盘时会自动退到中图/缩略图（可能只有 83×180，截图里的字看不清）——"
                     "随图返回的 text 块里有 `variant`（hd/thumb）和 `bytes`，据此判断看到的是不是高清图。"
                     "体积：原图 base64 后可到数 MB，只取真要看的那些张。"),
     "inputSchema": {"type": "object", "properties": {
         "talker": {"type": "string", "description": "会话显示名或 wxid/群号/filehelper"},
         "local_id": {"type": "integer", "description": "read_history/poll_new 返回的该条图片消息的 local_id"},
         "ts": {"type": "integer", "description": "可选：该条消息的 ts（read_history 返回）。local_id 跨时间分片会撞号，给了 ts 才能精确锁定"}},
         "required": ["talker", "local_id"]}},
    {"name": "transcribe_voice",
     "description": ("【何时用】要**听懂一条语音**时——read_history/poll_new 里语音消息带 `local_id`，用它取文字。"
                     "【别用】文本消息（已给全文）；也别拿它当 read_history 的替代。"
                     "**全本地转写**（本地 ASR 模型，音频不外传）；运行前会确认模型就位，"
                     "没有则返回 `asr_unavailable` 并说明怎么装（`wechat-mcp.exe --download-asr-model`）。"
                     "没有自动内联：只在真正要看这条语音时才调它。"
                     "⚠️ 较老的语音**音频可能已被微信清掉**（本机 47 条里 36 条还在），"
                     "这时返回 `voice_unavailable`——**不要据此编内容**，如实告诉用户听不到。"),
     "inputSchema": {"type": "object", "properties": {
         "talker": {"type": "string", "description": "会话显示名或 wxid/群号/filehelper"},
         "local_id": {"type": "integer", "description": "read_history/poll_new 返回的该条语音消息的 local_id"},
         "ts": {"type": "integer", "description": "可选：该条消息的 ts（read_history 返回）。local_id 跨时间分片会撞号，给了 ts 才能精确锁定"}},
         "required": ["talker", "local_id"]}},
    {"name": "poll_new",
     "description": ("【何时用】要**实时/增量**盯用户本人微信的新消息时（定时轮询、收到回复后等下文）。"
                     "【别用】渠道(Bot)收件——那是渠道的事；也别用它读历史（用 read_history）。"
                     "返回 `create_time > since_ts` 的消息（正序），每条带 `from_me`/`sender`："
                     "**自己发的也会返回**——用户可能自己在手机上回过了，据此判断还要不要回。"
                     "群消息若 @ 了用户本人，该条带 `at_me: true`（按被 @ 的 wxid 判定，不看昵称）；"
                     "其余消息没有这个字段。"
                     "返回值里的 `next_since_ts` 就是下次该传的 `since_ts`（**不要传墙上时钟的 now**："
                     "同一秒内的消息会被跳过）；首轮起点取 read_history 最后一条的 `ts`。"
                     "本工具是增量快路径（只解密新增的 WAL 帧、只扫有变化的会话表），可以高频调用。"),
     "inputSchema": {"type": "object", "properties": {
         "since_ts": {"type": "integer", "description": "Unix 秒；返回 create_time 严格大于它的消息"}},
         "required": ["since_ts"]}},
    {"name": "check_env",
     "description": ("【何时用】要诊断本机微信是否**可读**时：自检微信进程是否在跑、数据目录能否定位（db_root/db_source）、"
                     "图片密钥是否已缓存、语音转写是否就绪、微信版本是否在验证范围内。【别用】与渠道无关。"
                     "返回 ok=false 时把 hint 转告用户。"),
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "locate_db",
     "description": ("【何时用】换机部署后微信数据读不到、或想确认本机微信数据目录在哪时。只读定位微信 4.x 数据目录："
                     "探测源 = 环境变量 LUMII_WECHAT_DB → 配置 %APPDATA%/Tencent/xwechat/config/*.ini（4.x 自定义目录的权威来源）"
                     "→ 注册表 → 默认路径 → **固定盘有界扫描**（数据目录可能在别的盘）。"
                     "返回 root / source（从哪找到的）/ accounts（所有候选账号）。【别用】发送消息。"),
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "repair_env",
     "description": ("【何时用】check_env / locate_db 报环境异常（窗口最小化收进托盘 / 尺寸漂移 / 前台切不到 / "
                     "数据目录找不到）后，试试一键修复。只做可逆操作：还原微信窗口、把窗口规范化到预设可操作尺寸 "
                     "（1280×820）、重探数据目录。【别用】发送消息（用 send_text）。返回修复前后对比便于判断是否奏效。"),
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "send_text",
     "description": ("【何时用】用户说「给我微信里的某人/某群发条消息」时（**以用户本人身份**，不可撤回）。【别用】回渠道(Bot)消息；那走渠道回执。"
                     "**不要求用户先把微信切前台**（工具自己摆窗口），但发送那几秒会**抢前台**再还回去；不移动光标、不动剪贴板。"
                     "用户正在用键盘/鼠标时工具会**先排队等空闲**（最多 120 秒），等不到返回 error_code=user_busy（一个字都没发）。"
                     "**默认 dry_run=true 只校验不发送**；仅当用户明确要求真发时才传 dry_run=false。"
                     "发送前依次校验：环境 → 目标会话（数据库锚点匹配）→ 输入落地 → 发送生效；"
                     "任一不通过即中止，绝不盲发。失败时 detail 会说明卡在哪一步。"
                     "**text 里不要塞换行**：微信输入框收不下 CR/LF，会被压成一个空格（detail 会如实说明）"
                     "——要发多段就分多次调用，每段一次。"),
     "inputSchema": {"type": "object", "properties": {
         "talker": {"type": "string", "description": "会话显示名或 wxid/群号/filehelper"},
         "text": {"type": "string", "description": "要发送的文本（不含换行；多段请分多次调用）"},
         "dry_run": {"type": "boolean", "description": "默认 true（只校验不发送）；真发传 false"}},
         "required": ["talker", "text"]}},
    {"name": "send_file",
     "description": ("【何时用】用户说「把这个文件/图片发给微信里的某人/某群」时（**以用户本人身份**，不可撤回）。【别用】渠道附件。"
                     "path 传本地文件**绝对路径**。**不按扩展名分流**：一律走微信的「发送文件」入口"
                     "（驱动文件对话框），图片/视频也照此投递——最终渲染成图片气泡还是文件卡片由微信自己决定。"
                     "**默认 dry_run=true 只校验不发送**；仅当用户明确要求真发时才传 dry_run=false。"
                     "注意：微信「语音消息」是按住录音、无法自动化——音频只能**当文件**发。"
                     "**不要求微信已在前台**（工具自己摆窗口），发送那几秒会抢前台再还回去；不碰剪贴板/光标/窗口位置；"
                     "用户正在用键鼠时会先排队等空闲，等不到返回 error_code=user_busy（什么都没发）；"
                     "失败时 detail 会说明卡在哪一步。"),
     "inputSchema": {"type": "object", "properties": {
         "talker": {"type": "string", "description": "会话显示名或 wxid/群号/filehelper"},
         "path": {"type": "string", "description": "本地文件的绝对路径"},
         "dry_run": {"type": "boolean", "description": "默认 true（只校验不发送）；真发传 false"}},
         "required": ["talker", "path"]}},
    {"name": "send_batch",
     "description": ("【何时用】用户要**把消息发给多个好友/群**（群发、通知、逐个转发同一条）时（**以用户本人身份**，不可撤回）。"
                     "【别用】只发一个目标时——直接用 send_text 更清晰。**默认 dry_run=true 只校验不发送**；"
                     "仅当用户明确要求真发时才传 dry_run=false。对**每个目标独立**走完整校验（环境 → 目标会话 → 输入落地 → 读库确认），"
                     "一个目标失败**不拖累**其余；逐个返回结果与 error_code，便于你向用户汇报哪些成功、哪些没发。"
                     "每条 text **不要塞换行**（微信输入框收不下 CR/LF，会被压成空格）：多段就拆成多条 item。"),
     "inputSchema": {"type": "object", "properties": {
         "messages": {"type": "array", "description": "要逐条发送的项，每项 {talker, text}",
                      "items": {"type": "object", "properties": {
                          "talker": {"type": "string", "description": "会话显示名或 wxid/群号/filehelper"},
                          "text": {"type": "string", "description": "不含换行（微信输入框收不下 CR/LF）；多段拆成多条"}}, "required": ["talker", "text"]}},
         "dry_run": {"type": "boolean", "description": "默认 true（只校验不发送）；真发传 false"}},
         "required": ["messages"]}},
    {"name": "reply_to",
     "description": ("【何时用】用户说「**引用/回复某条消息**」（带引用的回复）时（**以用户本人身份**，不可撤回）。"
                     "【别用】普通发一条新消息——用 send_text。"
                     "quote 传**要引用那条消息的文字**（在聊天区定位它）；text 是要发的正文。"
                     "**默认 dry_run=true 只校验不发送**；仅当用户明确要求真发时才传 dry_run=false。"
                     "流程：定位该消息 → 右键 → 菜单「引用」→ 输入正文 → 发送；失败会说明卡在哪一步。"),
     "inputSchema": {"type": "object", "properties": {
         "talker": {"type": "string", "description": "会话显示名或 wxid/群号/filehelper"},
         "quote": {"type": "string", "description": "要引用那条消息的文字（用于在聊天区定位它）"},
         "text": {"type": "string", "description": "要发送的正文"},
         "dry_run": {"type": "boolean", "description": "默认 true（只校验不发送）；真发传 false"}},
         "required": ["talker", "quote", "text"]}},
    {"name": "search_messages",
     "description": ("【何时用】要在**用户本人微信**里按**关键词/时间**找旧消息时（「上周谁提过 X」「张三说过什么」）。"
                     "【别用】渠道(Bot)会话。跨会话检索；给 talker 则只搜该会话。"
                     "`keyword` 可留空 = 返回范围内**全部**消息（配合 `since/until` 翻历史）。"
                     "每个会话只扫最近 `scanned_per_talker` 条；结果里的 `truncated=true` 表示**有会话被这个上限截断、"
                     "更老的还没扫**——那时别把 0 命中当成「没有」，缩小 `since/until` 再搜一次。"
                     "`count` 是命中总数，`messages` 只是当前页；要下一页传 `offset`。"
                     "**`preview=true`** 只回命中数与前几条 `samples`（正文截到 120 字），不返回完整消息列表。"),
     "inputSchema": {"type": "object", "properties": {
         "keyword": {"type": "string", "description": "可选：留空 = 匹配范围内全部消息"},
         "talker": {"type": "string", "description": "可选：限定会话"},
         "since": {"type": "integer", "description": "可选：Unix 秒下界（严格大于）"}, "until": {"type": "integer",
                                                                                    "description": "可选：Unix 秒上界（严格小于）"},
         "limit": {"type": "integer", "description": "每页条数（默认 50）"},
         "offset": {"type": "integer", "description": "跳过前 N 条（分页用，默认 0）"},
         "preview": {"type": "boolean", "description": "true = 只回命中数 + 前几条摘要（默认 false，返回完整列表）"}}}},
    {"name": "preview_export",
     "description": ("【何时用】真正导出前**先看规模**：会有多少条、预估体积、哪些会话命中——**不写任何文件**。"
                     "【范围】`talker` 给了就预览该会话；不给就按 `keyword` 全库预览。"
                     "【返回】单会话：`matched`/`size_estimate`/`truncated`/类型分布；"
                     "全库：`sessions_matched`/`total_matched`/各会话明细。"),
     "inputSchema": {"type": "object", "properties": {
         "talker": {"type": "string", "description": "会话显示名或 wxid/群号；与 keyword 二选一"},
         "keyword": {"type": "string", "description": "关键词；不给 talker 时 = 全库预览"},
         "since": {"type": "integer", "description": "起始时间（Unix 秒，严格大于）"},
         "until": {"type": "integer", "description": "结束时间（Unix 秒，严格小于）"},
         "limit": {"type": "integer", "description": "按关键词时每个会话最多算多少条（默认 500，0=不限）"},
         "max_sessions": {"type": "integer", "description": "全库预览最多列多少个会话（默认 20）"}},
         "required": []}},
    {"name": "export_chat",
     "description": ("【何时用】把**用户本人微信**的聊天记录导出成文件（md/html/json/csv/pdf）。"
                     "整段导给 `talker`；**只导命中**给 `keyword`（连 `talker` 一起省掉 = 全库搜）。只读，不改微信。"
                     "【落点】`<out_dir>/<会话名>/chat.<格式>`；按关键词导出多一层 `q-<关键词>/`；"
                     "`split=month` 按月分段。多会话导出另出 `index.md` 清单。"
                     "【先预览】不确定规模时先调 `preview_export`。"
                     "【返回】`messages`/`bytes`/`files_written`/`stats`；`truncated=true` 表示命中被 limit 切过。"),
     "inputSchema": {"type": "object", "properties": {
         "talker": {"type": "string", "description": "会话显示名或 wxid/群号；给了 keyword 时可省（= 全库）"},
         "out_dir": {"type": "string", "description": "导出目标目录（绝对路径）"},
         "format": {"type": "string", "enum": list(_export._FORMATS),
                    "description": "默认 md；分析用 json；打印用 pdf；Excel 用 csv"},
         "keyword": {"type": "string", "description": "只导出正文/附件名含此关键词的消息"},
         "limit": {"type": "integer", "description": "按关键词时每个会话最多导多少条（默认 500，0=不限）"},
         "since": {"type": "integer", "description": "起始时间（Unix 秒，严格大于）"},
         "until": {"type": "integer", "description": "结束时间（Unix 秒，严格小于）"},
         "split": {"type": "string", "enum": list(_export._SPLIT), "description": "none(默认) / month 按月分段"},
         "max_sessions": {"type": "integer", "description": "全库导出最多导出多少个会话（默认 20）"}},
         "required": ["out_dir"]}},
    {"name": "list_unread",
     "description": "【何时用】用户问「有哪些没回/没看」、要**批量处理未读**时（返回未读会话 + 最近一条预览）。【别用】渠道(Bot)。",
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "wechat_digest",
     "description": ("【何时用】要**蒸馏用户/好友的画像与行为**时（「我平常怎么说话」「我和谁联系最多」「这个群/这个人大概是谁」「什么时段我活跃」）："
                     "返回**本地确定性统计**（消息量、我发的/对方发的、消息类型分布、活跃时段、最常联系的人、高频词、"
                     "**`self.style` 打字风格实测值**、**`exchange_pairs` 真实对子**、按长度分层的原文）"
                     "＋**代表性样本**，你再据此提炼画像。"
                     "【别用】只想读几条消息（用 read_history）。"
                     "**全本地、只读、不外传**；覆盖微信**所有时间分片**。talker 可选（限定某会话），不给则全局。"
                     "⚠️ 写「口吻/沟通风格」那一栏**优先用 `exchange_pairs`**："
                     "它是**真实对子**（`{them, me}`＝对方说了什么 → 我回了什么），和代聊每轮面对的题面是同一道，"
                     "自带长度匹配/标点习惯/要不要发表情；已按「我回话的长度」分层、两侧都过滤过粘贴内容。"
                     "**必须用 `self.style` 里的实测数字**（`punct_rate_by_len` 尤其要紧），"
                     "**不许拿几条样本目测**——样本以短句居多，目测会得出「几乎不加标点」这种错结论"
                     "（2026-10-10 实测：短句 7% 带标点、13 字以上 71–88% 带，完全不是一回事）。"
                     "`delim_long` 是**断句方式**——长句里**用空格代顿号**的不算标点（本机实测 9%），别归进「无标点」。"
                     "**还要看 `self.style_samples`**——它按长度分层给了原文，26+ 那档就是长句的真实写法。"
                     "写**联系人**画像时同理：`talker` 给了就有 `self.style_from_them` / "
                     "`style_samples_from_them`（**对方**的风格实测），别再目测那几条 `sample_from_them`。"),
     "inputSchema": {"type": "object", "properties": {
         "talker": {"type": "string", "description": "可选：限定某个会话（name 或 wxid/群号）"},
         "limit": {"type": "integer", "description": "每个会话最多扫描条数；默认 0 = **全量**（推荐）。**设了就变有损**：超过它的会话在返回里的 capped_talkers 里列出来，别拿被截断的统计当真值"},
         "since": {"type": "integer", "description": "可选：只统计该 Unix 秒之后的消息（增量蒸馏用）"}},
         "required": []}},
    {"name": "wechat_distill_state",
     "description": ("【何时用】做**增量蒸馏**时：蒸馏完把水位（处理到的最新 ts）用 `action=set` 记下；"
                     "下次先默认读回水位，再用 `wechat_digest(since=水位)` 只处理新消息。【别用】一次全量蒸馏（不需要水位）。"
                     "`scope`：self(默认) / all / 会话名。"),
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "description": "get（默认）读取 | set 写入"},
         "scope": {"type": "string", "description": "水位键：self（默认）/ all / 会话名"},
         "ts": {"type": "integer", "description": "action=set 时的水位（Unix 秒）"}}, "required": []}},
    {"name": "wechat_distill_clear",
     "description": ("【何时用】用户要**删除蒸馏产物**（隐私 / 一键清除）时：给 `scope`（self 或会话名）删该画像（含备份与水位）；"
                     "**清空全部须显式 `everything=true`**（防误清）。【别用】清无关文件——它**只动** `~/.lumii/wechat-distill/`，不碰微信库。"),
     "inputSchema": {"type": "object", "properties": {
         "scope": {"type": "string", "description": "要删的画像：self 或会话名/wxid（不给则须 everything=true）"},
         "everything": {"type": "boolean", "description": "清空整个产出目录（须显式传 true）"}}, "required": []}},
    {"name": "wechat_profile_save",
     "description": ("【何时用】**把你从 wechat_digest + read_history 提炼出的画像存下来**，供以后复用（「我平常怎么说话」「某人/某群是谁」）。"
                     "content 传 **Markdown 画像正文**（结构建议：身份/关系 · 常聊话题 · 沟通风格 · 关键事实（尽量带时间））。"
                     "scope 留空=**用户本人画像**；给出会话名/wxid 则是**该好友/群的画像**。"
                     "**全本地**写入 `~/.lumii/wechat-distill/`（白盒、可编辑、可删）。【别用】存原始聊天记录。"),
     "inputSchema": {"type": "object", "properties": {
         "scope": {"type": "string", "description": "留空=用户本人；或会话名/wxid/群号（对该会话画像）"},
         "content": {"type": "string", "description": "Markdown 画像正文"}},
         "required": ["content"]}},
    {"name": "wechat_profile_get",
     "description": ("【何时用】要**读回已蒸馏的画像**（「我是谁」「某个好友是谁」）时。"
                     "`scope=\"self\"`（或 me/我/本人）读**用户本人**那份；给会话名/wxid 读该好友/群那份。"
                     "【别用】还没有画像时——应先 wechat_digest + 提炼，再 wechat_profile_save。"
                     "**完全不给 scope** 才只**列出**已产出的画像文件（清单，没有正文）。"),
     "inputSchema": {"type": "object", "properties": {
         "scope": {"type": "string", "description": "self=用户本人；或会话名/wxid/群号；留空=只列出有哪些画像"}}, "required": []}},
    {
        "name": "kb_search",
        "description": (
            "【何时用】起草回复、回答业务问题、处理客户咨询前，先查**本地知识库**"
            "（话术/业务事实/联系人偏好/禁忌/群规则）。"
            "`query` 是子串匹配；`talker` 会同时命中 global、self 和该会话的条目；"
            "不给 query 就是按更新时间列出。**只读、全本地**。"
        ),
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string", "description": "关键词（中文子串即可）"},
            "scope": {"type": "string", "description": "精确限定：global / self / 会话名"},
            "talker": {"type": "string", "description": "按会话取上下文：命中 global+self+该会话"},
            "include_disabled": {"type": "boolean", "description": "默认 false，只看启用的条目"},
            "limit": {"type": "integer", "description": "默认 50；0=全部"}},
            "required": []},
    },
    {
        "name": "kb_save",
        "description": (
            "【何时用】把可复用的知识写进本地知识库：从聊天/蒸馏里提炼的话术、业务事实、"
            "联系人偏好、禁忌、群规则。**不是存原始聊天记录**。"
            "`scope`：global（所有会话）/ self（用户本人）/ 会话名（只对该联系人/群）。"
            "`id` 留空=新建；给了就是整条覆盖更新。**全本地白盒存储**。"
        ),
        "inputSchema": {"type": "object", "properties": {
            "id": {"type": "string", "description": "更新已有条目时给；新建留空"},
            "scope": {"type": "string", "description": "global / self / 会话名；默认 global"},
            "kind": {"type": "string",
                     "description": "style=话术口吻 / fact=业务事实 / faq=常见问题 / rule=规则禁忌 / contact=联系人偏好 / other"},
            "title": {"type": "string", "description": "条目标题；留空则取正文前 24 字"},
            "content": {"type": "string", "description": "知识正文（Markdown 可）"},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "检索标签"},
            "source": {"type": "string", "description": "来源标记：manual / export / distill"},
            "enabled": {"type": "boolean", "description": "默认 true；false 时 Agent 检索不到"},
        }, "required": ["content"]},
    },
    {
        "name": "kb_delete",
        "description": (
            "【会删本地数据】删知识库条目：给 `id` 删一条；**清空必须显式 `everything=true`**。"
            "只动 `~/.lumii/wechat-kb/`，不碰微信库。"
        ),
        "inputSchema": {"type": "object", "properties": {
            "id": {"type": "string", "description": "要删的条目 id"},
            "everything": {"type": "boolean", "description": "清空全部（须显式 true）"}},
            "required": []},
    },
    {
        "name": "autoreply_rules",
        "description": (
            "【何时用】自动回复前先 `action=check` 问一次闸门（返回 `allowed` 与 `send_allowed`）；"
            "用户要改规则用 `action=set`。模式 `draft`=只出草稿，`auto`=允许自动发送。"
            "名单（peers）每个对象一档：ignore=不处理 / notify=只提醒 / draft / auto，"
            "可配 trigger（all、mention、keyword、mention_or_keyword）、keywords、"
            "kb_titles（该对象最多 10 条知识库标题）与 cooldown_seconds（默认 60）；"
            "名单外看 default_mode。全局 `kb_enabled` + `kb_titles`（最多 10 条）控制回复时"
            "是否参考知识库；对象行的 kb_titles 可单独覆盖。"
            "**规则存在本地，不会自己发消息**——发送仍要 `send_text(dry_run=false)`。"
        ),
        "inputSchema": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["get", "set", "check"], "description": "默认 get"},
            "enabled": {"type": "boolean"},
            "mode": {"type": "string", "enum": ["draft", "auto"]},
            "private": {"type": "boolean", "description": "是否处理私聊"},
            "groups": {"type": "string", "enum": ["off", "at_me", "all"], "description": "群聊范围"},
            "whitelist": {"type": "array", "items": {"type": "string"}},
            "blacklist": {"type": "array", "items": {"type": "string"}},
            "default_mode": {"type": "string", "enum": ["ignore", "notify"],
                             "description": "名单外的人：ignore=不处理，notify=只提醒"},
            "peers": {"type": "array", "description":
                      "每个对象一档：{id,label,mode(ignore/notify/draft/auto),"
                      "trigger(all/mention/keyword/mention_or_keyword),keywords,"
                      "kb_titles(最多10条),cooldown_seconds}",
                      "items": {"type": "object"}},
            "kb_enabled": {"type": "boolean", "description": "回复时是否参考知识库"},
            "kb_titles": {"type": "array", "description": "全局最多 10 条知识库（按标题）",
                          "items": {"type": "string"}},
            "quiet_hours": {"type": "object", "description": "{enabled,start,end}，HH:MM（已弃用）"},
            "max_per_hour": {"type": "integer"}, "max_per_day": {"type": "integer"},
            "talker": {"type": "string", "description": "check 时的目标"},
            "text": {"type": "string", "description": "check 时可选：对方消息正文，keyword 触发要用"},
            "is_group": {"type": "boolean", "description": "check 时可选；省略按 @chatroom 后缀判断"},
            "at_me": {"type": "boolean", "description": "check 时群消息是否 @ 我"}},
            "required": []},
    },
    {
        "name": "autoreply_drafts",
        "description": (
            "【何时用】自动回复草稿的审查队列。`add`=把起草结果入队（pending；已经发掉的用 "
            "status=sent 记账）；`list`=看待审/历史；`review`=改状态 approved/rejected/sent/failed；"
            "`clear`=清空（须 confirm=true）。**add/review 只写本地审计，不发消息**。"
            "`draft` 模式必须由用户审查后发送；`auto` 模式发送后也要用 add(status=sent) 记账。"
        ),
        "inputSchema": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["add", "list", "get", "review", "clear"],
                       "description": "默认 list"},
            "id": {"type": "string"}, "talker": {"type": "string"},
            "draft": {"type": "string"}, "source_text": {"type": "string"},
            "source_ts": {"type": "integer"}, "account": {"type": "string"},
            "model": {"type": "string", "description": "起草者：Agent 名称或模型名"},
            "status": {"type": "string",
                       "description": "add 时 pending/sent/failed；review 时 approved/rejected/sent/failed"},
            "text": {"type": "string", "description": "review 时人工修改后的正文"},
            "error": {"type": "string"}, "limit": {"type": "integer"},
            "confirm": {"type": "boolean", "description": "clear 时必须 true"}},
            "required": []},
    },
    {
        "name": "autoreply_stats",
        "description": "【只读】自动回复统计：待审、已发、今日发送、按天/按联系人、失败原因、最近审计。",
        "inputSchema": {"type": "object", "properties": {
            "days": {"type": "integer", "description": "统计窗口，默认 7 天"}},
            "required": []},
    },
    {
        "name": "tag_plan",
        "description": (
            "【只读】按 Excel 分组或 assignments 生成**打标签计划**：不碰微信界面、不写标签。"
            "返回每个标签的 `to_add` / `already` / `not_taggable` / `not_found` / `ambiguous`，"
            "以及前 30 条不能处理的明细和 `report_path`（CSV）。"
            "【输入】`excel`（.xlsx/.csv，列名自动识别：分组/组别/group/标签/tag + "
            "username/wxid/微信号/显示名/备注/昵称）或 `assignments`"
            "（`[{tag, username?|name?|alias?}]`），二选一。"
            "【重要】只有**通讯录好友**（local_type=1）能被微信「添加成员」搜到；"
            "群成员/未加好友会进 `not_taggable`，先加好友再打标签。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "excel": {"type": "string", "description": "Excel/CSV 路径"},
                "sheet": {"type": "string", "description": "工作表名（默认活动表）"},
                "assignments": {
                    "type": "array",
                    "description": "直接给分配；每项 {tag, username?|name?|alias?}",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tag": {"type": "string", "description": "标签名（不存在会新建）"},
                            "username": {"type": "string", "description": "wxid（最可靠）"},
                            "alias": {"type": "string", "description": "微信号"},
                            "name": {"type": "string", "description": "微信显示名/备注"},
                        },
                        "required": ["tag"],
                    },
                },
            },
        },
    },
    {
        "name": "tag_start",
        "description": (
            "【会改微信｜异步】按计划给好友打标签。走微信官方界面：通讯录管理 → 标签 → "
            "添加成员 → 搜索 → 勾选 → 完成；不写数据库、不注入 DLL。"
            "【必须先确认】`confirm=true` 才真正执行；否则只返回计划（dry_run）。"
            "默认 `limit=20` 先试一批；**`limit=0` 才是全部**（749 个好友约 30–60 分钟）。"
            "【返回】立刻返回 `job_id`，真正的进度用 `tag_status` 轮询。"
            "【断点】按 `username+标签` 记录，失败/中断后重跑会跳过已完成的；"
            "只有「完成」成功且读库核对到才记 done。"
            "【限制】只给通讯录好友打标签；同名且没有微信号的会标 `ambiguous`，不猜。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "excel": {"type": "string", "description": "Excel/CSV 路径"},
                "sheet": {"type": "string", "description": "工作表名（默认活动表）"},
                "assignments": {
                    "type": "array",
                    "description": "直接给分配；每项 {tag, username?|name?|alias?}",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tag": {"type": "string"},
                            "username": {"type": "string"},
                            "alias": {"type": "string"},
                            "name": {"type": "string"},
                        },
                        "required": ["tag"],
                    },
                },
                "limit": {"type": "integer",
                          "description": "本次最多处理多少个；默认 20，0=全部"},
                "confirm": {"type": "boolean",
                            "description": "必须为 true 才真正写微信；缺省只出计划"},
                "state": {"type": "string",
                          "description": "断点状态文件路径（默认 Excel 旁的 .state.json）"},
                "fresh": {"type": "boolean", "description": "丢弃旧断点（默认 false）"},
            },
        },
    },
    {
        "name": "tag_status",
        "description": (
            "【只读】查打标签任务进度：`state`（starting/running/done/cancelled/failed/"
            "interrupted）、`processed/total`、`added/failed`、当前标签与联系人、最后 80 行日志。"
            "`job_id` 省略时返回最近一个任务。任务在后台子进程里跑，客户端断开也会继续；"
            "重连后用本工具看结果。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string", "description": "任务 id（可省略）"}},
        },
    },
    {
        "name": "tag_cancel",
        "description": (
            "【会停任务】请求取消打标签任务：会在当前联系人处理完后停下，"
            "**未点「完成」的那一批不会提交**。已经提交的标签不会回滚。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string", "description": "任务 id（可省略）"}},
        },
    },
]


# 多开：这些工具都接受 `account`（wxid）。省略时沿用进程级选中的账号。
_ACCOUNT_PROP = {
    "type": "string",
    "description": "可选：多开时指定账号 wxid（先用 list_accounts 查）。省略则用当前选中的账号。",
}
_ACCOUNT_TOOLS = {
    "list_sessions", "read_history", "read_image", "transcribe_voice", "poll_new",
    "search_messages", "preview_export", "export_chat", "list_unread", "wechat_digest", "wechat_profile_save",
    "wechat_profile_get", "wechat_distill_state", "wechat_distill_clear",
    "send_text", "send_file", "send_batch", "reply_to", "check_env", "locate_db",
    "tag_plan", "tag_start", "tag_status", "tag_cancel",
    "autoreply_rules", "autoreply_drafts", "autoreply_stats",
}
for _tool in TOOLS:
    if _tool["name"] in _ACCOUNT_TOOLS:
        _props = _tool.setdefault("inputSchema", {}).setdefault("properties", {})
        _props["account"] = _ACCOUNT_PROP
    if _tool["name"] == "send_batch":
        _tool["inputSchema"]["properties"]["messages"]["items"]["properties"]["account"] = _ACCOUNT_PROP
    if _tool["name"] == "check_env":
        _tool["inputSchema"]["properties"]["pid"] = {
            "type": "integer", "description": "可选：直接指定微信主进程 PID（多开时用它精确锁定实例）",
        }

TOOLS.append({
    "name": "list_accounts",
    "description": ("【何时用】多开/多账号时，先看本机有哪些微信账号、哪些正在运行、对应哪个进程与窗口。"
                    "【别用】只想读会话（用 list_sessions，可带 account）。"
                    "返回每个账号的 wxid / 数据目录 / 是否 running / pid / hwnd，以及当前默认选中的账号。"),
    "inputSchema": {"type": "object", "properties": {}, "required": []},
})

DISPATCH = {
    "list_sessions": tool_sessions,
    "read_history": tool_history,
    "list_accounts": tool_accounts,
    "read_image": tool_image,
    "transcribe_voice": tool_transcribe,
    "poll_new": tool_poll,
    "check_env": tool_status,
    "locate_db": tool_locate_db,
    "search_messages": tool_search,
    "list_unread": tool_unread,
    "preview_export": tool_preview_export,
    "export_chat": tool_export_chat,
}

# 只读版：TOOLS 里仍保留上游全部工具的 schema（历史），这里只收窄到 12 个只读工具。
_READ_ONLY_KEEP = {"list_sessions", "read_history", "read_image", "transcribe_voice",
                   "poll_new", "check_env", "locate_db", "search_messages",
                   "preview_export", "export_chat", "list_unread", "list_accounts"}
TOOLS = [t for t in TOOLS if t["name"] in _READ_ONLY_KEEP]

# 工具行为提示（MCP tool annotations）：客户端据此决定是否需要用户确认
_READ_ONLY_TOOLS = {"list_sessions", "read_history", "read_image", "poll_new", "check_env", "locate_db",
                    "search_messages", "preview_export", "list_unread", "wechat_digest", "wechat_profile_get",
                    "kb_search", "autoreply_stats",
                    "tag_plan", "tag_status"}
# 以用户本人身份对外发出、不可撤回，或删除本地画像/知识库/审计、改微信标签
_DESTRUCTIVE_TOOLS = {"send_text", "send_file", "send_batch", "reply_to", "wechat_distill_clear",
                      "kb_delete", "autoreply_drafts",
                      "tag_start", "tag_cancel"}
_OPEN_WORLD_TOOLS = {"send_text", "send_file", "send_batch", "reply_to"}


def _annotate_tools(tools):
    """给每个工具补上 annotations（readOnly / destructive / idempotent / openWorld 提示）。"""
    for t in tools:
        name = t["name"]
        read_only = name in _READ_ONLY_TOOLS
        t["annotations"] = {
            "readOnlyHint": read_only,
            "destructiveHint": name in _DESTRUCTIVE_TOOLS,
            "idempotentHint": read_only or name in ("wechat_profile_save", "wechat_distill_state", "repair_env"),
            "openWorldHint": name in _OPEN_WORLD_TOOLS,
        }
    return tools


_annotate_tools(TOOLS)

# 协议输出通道：启动时锁定真实 stdout，随后把 sys.stdout 指向 stderr，
# 防止业务代码或第三方库的 print 混进 JSON-RPC 流导致客户端解析失败
_PROTOCOL_OUT = sys.stdout


def _send(message):
    """向客户端写一条 JSON-RPC 消息（单行 UTF-8 JSON）。"""
    _PROTOCOL_OUT.write(json.dumps(message, ensure_ascii=False) + "\n")
    _PROTOCOL_OUT.flush()


def reply(mid, result):
    """回应成功结果。"""
    _send({"jsonrpc": "2.0", "id": mid, "result": result})


def reply_error(mid, code, message):
    """回应 JSON-RPC 协议级错误（工具执行失败不走这里，而是 isError=true 的结果）。"""
    _send({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}})


def negotiate_protocol_version(requested):
    """协议版本协商：支持则原样回应，否则回应本服务支持的最新版本。"""
    if requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return SUPPORTED_PROTOCOL_VERSIONS[0]


def handle_initialize(params):
    """处理 initialize：协商版本，声明 tools 能力与服务信息。"""
    return {
        "protocolVersion": negotiate_protocol_version(params.get("protocolVersion")),
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "title": f"本机微信（{EDITION_LABEL}）",
                       "version": SERVER_VERSION, "edition": EDITION},
        "instructions": INSTRUCTIONS,
    }


def _emit_progress(token, message, progress, total=None):
    """向客户端发一条 `notifications/progress`（MCP 规范：progress 单调递增、带原始 token）。

    只在客户端**主动带了** `progressToken` 时调用——不带 token 的上报是无主的，规范也不允许。
    """
    params = {"progressToken": token, "progress": progress, "message": message}
    if total is not None:
        params["total"] = total
    _send({"jsonrpc": "2.0", "method": "notifications/progress", "params": params})


# 只读版没有发送工具，进度槽不再需要（也就不会去 import wechat_sender）。
_PROGRESS_TOOLS = set()


def handle_tools_call(mid, params):
    """处理 tools/call：未知工具/参数非法属协议错误；工具内部异常以 isError 结果返回给模型。"""
    name = params.get("name")
    args = params.get("arguments")
    if args is None:
        args = {}
    handler = DISPATCH.get(name)
    if handler is None:
        reply_error(mid, INVALID_PARAMS, f"Unknown tool: {name}")
        return
    if not isinstance(args, dict):
        reply_error(mid, INVALID_PARAMS, "arguments 必须是对象")
        return
    # 微信没启动时不刷调用日志：客户端可能在空跑轮询。自检线程在状态切换时留一条，
    # 工具本身仍照常返回错误信封。微信在运行时保持原有日志。
    if wechat_health.running():
        log("call", name)
    import time as _t
    _t0 = _t.perf_counter()
    # 进度：客户端带了 `_meta.progressToken` 时，把发送层的阶段/重试上报出去（界面据此显示实时状态）
    meta = params.get("_meta")
    token = meta.get("progressToken") if isinstance(meta, dict) else None
    progress_installed = False
    m_sender = None
    if token is not None and name in _PROGRESS_TOOLS:
        import wechat_sender as m_sender
        m_sender.set_progress(
            lambda message, progress, total=None: _emit_progress(token, message, progress, total))
        progress_installed = True
    try:
        # 多开：每次工具调用先切到目标账号（缺省=自动挑最新），读/发就都落在同一个号上。
        account = args.get("account")
        core.set_account(account if isinstance(account, str) else None)
        data = handler(args)
        _dt = (_t.perf_counter() - _t0) * 1000
        if _dt > 1000:
            # 观测用：读取侧正常几十毫秒。客户端报「请求超时」时，比对这一行就能分清
            # 是**工具本身慢**（这里也慢）还是**子进程被饿着/主进程卡住**（这里很快、那边很慢）
            log(f"slow: {name} 用了 {_dt:.0f}ms")
        # 绝大多数工具返回 dict → 序列化成一条 text 块。`read_image` 例外：它要内联位图，
        # 用 `_mcp_content` 直接交出 content 列表（MCP 规范里 image 块就该这么返回，
        # 客户端可原样送进多模态模型，无需碰文件系统）。
        blocks = data.pop("_mcp_content", None) if isinstance(data, dict) else None
        # 版本门落点（**唯一**一处，见 §9.9）：不在真机验证范围内的微信版本，把这句告警跟着
        # 每个结果出去——只写进 check_env 等于没有，Agent 不会每次先调它，而"静默给错数据"
        # 是这套代码最坏的失败形态（内存偏移/窗口类名/AutomationId 都是硬绑版本的假设）。
        _vw = core.version_warning()
        if _vw and isinstance(data, dict):
            data["version_warning"] = _vw
        reply(mid, {"content": blocks if blocks is not None
                    else [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                    "isError": False})
    except core.EnvError as e:
        # 环境的锅：微信没启动时由自检线程负责留痕，别每拍一段堆栈。
        if wechat_health.running():
            log("env_not_ready", name, getattr(e, "message", str(e)))
        reply(mid, {"content": [{"type": "text", "text": format_tool_error(e)}], "isError": True})
    except Exception as e:
        # 栈写进 stderr（客户端握手后仍保留尾部），返回值里带类型名，避免空的 `ERROR:`
        log("error", name, traceback.format_exc())
        reply(mid, {"content": [{"type": "text", "text": format_tool_error(e)}], "isError": True})
    finally:
        # 装了就必须还原（哪怕原来没有回调）——否则进度槽会泄漏到下一次调用，
        # 把上一条请求的 token 带出去。
        if progress_installed and m_sender is not None:
            m_sender.set_progress(None)


def handle_message(msg):
    """分发单条 JSON-RPC 消息；通知（无 id）不回应，未知请求回 Method not found。"""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        reply_error(msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST, "Invalid Request")
        return
    method = msg.get("method")
    if not isinstance(method, str):
        # 客户端发来的响应（本服务不发请求）或畸形消息：有 id 才回错误
        if "id" in msg and "result" not in msg and "error" not in msg:
            reply_error(msg.get("id"), INVALID_REQUEST, "Invalid Request")
        return
    is_notification = "id" not in msg
    mid = msg.get("id")
    params = msg.get("params")
    if not isinstance(params, dict):
        params = {}

    if is_notification:
        # notifications/initialized、notifications/cancelled 等：按规范不回应
        return
    if method == "initialize":
        reply(mid, handle_initialize(params))
    elif method == "ping":
        reply(mid, {})
    elif method == "tools/list":
        reply(mid, {"tools": TOOLS})
    elif method == "tools/call":
        handle_tools_call(mid, params)
    else:
        reply_error(mid, METHOD_NOT_FOUND, f"Method not found: {method}")


# 一键安装的规格（`--install` / `--uninstall` / `--install-status`，实现见共享层 mcp_install.py）。
# `product` 是**两档各自的标识**（台账目录名 / 技能包在 exe 里的目录名）——**两档必须不同**：
# pro 与 lite 是两份独立分发，同名会互相覆盖。它**不再**等于"部署目录名"：装的时候不拷贝 exe，
# 注册进客户端的就是用户手上这份 exe 的当前位置（`mcp_install.own_exe()`）。
# `version`：四件套走 `mcp_stdio.serve()`，那边会自己把版本填进 spec；**主产品没走那条路**，
# 所以曾经漏了这个键——后果是"重装时看不到 v 旧 → v 新"、状态里也读不出装的是哪版。填上。
# `skill` 是源码模式下的技能包源；冻结后技能包**打进 exe**（构建脚本把 `skills/wechat-mcp-<档位>`
# 映射成 `skills/<product>`），由 mcp_install.skill_source 从 `sys._MEIPASS` 取。
INSTALL_SPEC = {
    "name": SERVER_NAME,
    "product": "wechat-chat-mcp",
    "version": SERVER_VERSION,
    "skill": os.path.join(PROFILE_DIR, "skills"),
    "label": "本机微信",
}


def _exit_with_parent():
    """打成单文件 exe 后随父进程退出。

    PyInstaller onefile 是「引导进程 → Python 子进程」两层，MCP 客户端停服务只杀得到引导进程；
    子进程若正卡在一次长发送里，就会残留下来占着 exe 文件（部署更新换不掉）和微信 UI 操作锁。
    实测：杀掉引导进程后子进程照常存活。这里起一个守护线程等父进程句柄，父进程一没就立即退出。
    """
    if not getattr(sys, "frozen", False) or os.name != "nt":
        return
    import ctypes
    import threading
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    handle = k32.OpenProcess(0x00100000, False, os.getppid())  # SYNCHRONIZE
    if not handle:
        return

    def wait_parent():
        k32.WaitForSingleObject(handle, 0xFFFFFFFF)
        os._exit(0)

    threading.Thread(target=wait_parent, name="parent-watch", daemon=True).start()


def main():
    """stdio 主循环：逐行读取 JSON-RPC 消息，直到 stdin 关闭。"""
    global _PROTOCOL_OUT
    _exit_with_parent()
    force_utf8_stdio()
    _PROTOCOL_OUT = sys.stdout
    sys.stdout = sys.stderr
    log(f"started v{SERVER_VERSION} (python {sys.version.split()[0]})")
    # 每分钟自检一次微信进程；只在「运行 ↔ 未运行」切换时写日志。
    wechat_health.start_watcher(log)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            reply_error(None, PARSE_ERROR, "Parse error")
            continue
        try:
            handle_message(msg)
        except Exception as e:  # 兜底：单条消息出错不能拖垮整个服务
            log("internal error", repr(e))
            if isinstance(msg, dict) and "id" in msg and msg.get("method"):
                reply_error(msg.get("id"), -32603, f"Internal error: {e}")


def cmd_image_key(args):
    """`--image-key`：抓一次图片 AES key 并落盘。返回进程退出码（0 成功 / 1 没扫到）。

    图片 AES key 的**唯一用户入口**（对照 `--download-asr-model`：都是一次性的慢准备）。
    为什么非得给 exe 一个开关：`read_image` 是 pro 的招牌工具，而 key 不在消息里、也不在
    任何配置文件里，只能扫微信进程内存（只读、不注入）。没有这个开关时，**装好的 exe
    永远读不出图**——devcli 只在源码树里，宿主 App 也没有这个界面。
    慢（本机约 50 秒）且必须在**微信里点开过一张图**之后跑，所以只做显式触发、绝不自动。
    """
    import wechat_image
    refresh = "--refresh" in args
    k = wechat_image.image_aes_key(refresh=refresh)
    if not k:
        print(json.dumps({"ok": False, "hint": "扫不到：先在微信里点开一张图片（大图界面），再跑一次"},
                         ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, "path": wechat_image._key_path(), "refreshed": refresh,
                      "hint": "已抓取并落盘，之后 read_image 不用再抓（key 是账号级的）"},
                     ensure_ascii=False))
    return 0


def cli():
    """命令行入口：诊断开关 → 安装向导 → MCP stdio 主循环。

    三份入口都调它（`<档位>/server.py`）；不能直接调 `main()`，否则 `--version` /
    `--edition` / `--install` 这些开关会被当成"没有参数"而掉进 MCP 循环挂住。
    """
    # 诊断开关在 main() 之前就打印，编码得先钉住——否则中文输出是控制台代码页（见函数注释）
    force_utf8_stdio()
    if "--hook-server" in sys.argv[1:]:
        # 内置 hook 服务端（background 模式的本机发送后端）。它是独立进程，
        # 与 MCP stdio 无关；必须在这之前拦下，否则会掉进 MCP 循环。
        import hook_server
        sys.exit(hook_server.main(sys.argv[1:]))
    if "--version" in sys.argv[1:]:
        print(SERVER_VERSION)
        sys.exit(0)
    if "--edition" in sys.argv[1:]:
        # 构建冒烟用：这份 exe 是哪一档。现在运行期档位 == 构建档位（授权降级已移除），
        # 但**照旧报构建档位**：冒烟的判据该是"打的是什么"，不该被构建机上任何状态影响。
        print(_BUILT_EDITION)
        sys.exit(0)
    if "--image-key" in sys.argv[1:]:
        sys.exit(cmd_image_key(sys.argv[1:]))
    if "--key-check" in sys.argv[1:]:
        # 换机后排障用：把密钥扫描的每个判据摆出来（实现见 wechat_core.print_key_report）
        sys.exit(core.print_key_report())
    if "--download-asr-model" in sys.argv[1:]:
        # 显式下载，不做成"首次调用自动下"：78MB 悄悄下会让人以为卡死，离线环境还会白等
        import wechat_asr
        wechat_asr.download_model()
        sys.exit(0)
    if "--console" in sys.argv[1:]:
        # 显式开窗口：不依赖 stdin 是不是终端（脚本 / 快捷方式 / 计划任务里也能用）
        import panel
        sys.argv = [a for a in sys.argv if a != "--console"]
        sys.exit(panel.main())
    if "--ui-check" in sys.argv[1:]:
        # 构建冒烟用：控制台资源真的打进去了没有（import panel 同时验证前端依赖齐全）
        import panel
        p = panel._ui_index()
        ok = os.path.isfile(p)
        print(json.dumps({"ui_index": ok, "path": p}, ensure_ascii=False))
        sys.exit(0 if ok else 1)
    if "--self-check" in sys.argv[1:] or "--debug" in sys.argv[1:]:
        # 这两个是控制台开关，交给 panel 的 argparse；否则从终端/管道路过时会掉进 MCP 循环。
        import panel
        sys.exit(panel.main())
    # 一键安装（`--install` / `--uninstall` / `--install-status`，实现见共享层 mcp_install.py）。
    # **必须在这之前拦下**，否则它们会被当成"没有参数"而进 MCP 循环，然后挂在那儿等 stdin。
    import mcp_install
    _rc = mcp_install.consume_flags(sys.argv[1:], INSTALL_SPEC)
    if _rc is not None:
        sys.exit(_rc)
    # windowed 双击：没有控制台、`sys.stdin` 是 `None`。`is_interactive()` 只认 GetConsoleMode，
    # 对这种进程判 False，会误进 MCP 循环挂住（窗口永远不出来）；这里直接开窗口。
    # MCP 客户端拉起时 stdin 是**管道**（不是 None），不会走到这一支。
    if sys.stdin is None and "--wizard" not in sys.argv[1:]:
        import panel
        sys.exit(panel.main())
    # 没给任何开关，而 stdin 是**终端** ⇒ 用户是双击（或在终端里直接敲）来的，
    # 面对的是一个人，不是 MCP 客户端。开控制台窗口（里面带 MCP 安装引导）；
    # `--wizard` 保留纯终端向导，给没有桌面的环境用。
    if mcp_install.is_interactive():
        if "--wizard" in sys.argv[1:]:
            sys.exit(mcp_install.interactive(INSTALL_SPEC))
        import panel
        sys.exit(panel.main())
    main()


if __name__ == "__main__":
    cli()
