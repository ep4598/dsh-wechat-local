# wechat-imgkey.py — 抓取微信图片 AES/XOR 密钥并写入 ep wechat-local 缓存
#
# 背景：微信 4.2.1.x 图片 AES key 在内存里是「原始 16 字节」（不再是 ASCII hex），
# ep 自带的文本扫描扫不到；这里借用 wechatauto-replica 的内存扫描（本机实测约 13 秒）。
# 抓到后把 key 写成 ep wechat-local 的 image_key.json（hex + xor），
# 之后 wechat_read_image 就能完全后台解密图片（无需 UI、无需微信前台）。
#
# 运行：C:\Users\1\AppData\Local\Programs\Python\Python312\python.exe wechat-imgkey.py
# 依赖：wechatauto-replica（pip 已装）。微信需已登录且在运行。
# 时机：重新登录微信后图片 key 可能变；wechat_read_image 报 image_key_missing 时跑一次。
import sys
import json
import os
import time

EP_KEY_PATH = os.path.expanduser(r"~\.lumii\wechat-distill\image_key.json")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        from wechatauto import WeChatDB
        from wechatauto.media import MediaDownloader
    except Exception as e:
        print("FAIL: 依赖缺失（wechatauto-replica）：%s" % e, flush=True)
        return 2
    t0 = time.time()
    print("detect_image_key ...", flush=True)
    db = WeChatDB()
    md = MediaDownloader(db)
    res = md.detect_image_key(refresh=True)
    if not res:
        print("FAIL: 没扫到图片密钥（请确认微信已登录并运行）", flush=True)
        return 1
    aes, xor = res
    # wechatauto 的 aes 是 latin-1 编码的原始 16 字节文本；ep 要 hex
    raw = (aes.encode("latin-1") if isinstance(aes, str) else bytes(aes))[:16]
    hexkey = raw.hex()
    payload = {"aes_key": hexkey, "xor_key": int(xor), "at": int(time.time())}
    os.makedirs(os.path.dirname(EP_KEY_PATH), exist_ok=True)
    with open(EP_KEY_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    print("OK aes=%s xor=%s -> %s (%.1fs)" % (hexkey, xor, EP_KEY_PATH, time.time() - t0), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
