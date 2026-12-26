# -*- coding: utf-8 -*-
"""Local additions (not part of the Lumii snapshot): re-add ``transcribe_voice`` to the
model tool list and bind the read tools to the per-call account.

The snapshot's ``sidecar.py`` is kept byte-for-byte; this wrapper imports it and adds
dispatch entries before entering its unchanged main loop.
"""
import functools

import app
import sidecar
import wechat_core as core

# sidecar.py strips transcribe_voice because the vendored MCP doesn't bundle its deps.
# Our uv runtime installs pilk + sherpa-onnx, and voice is part of the read-only scope.
_transcribe = next((t for t in app.TOOLS if t["name"] == "transcribe_voice"), None)
if _transcribe is not None:
    sidecar.TOOLS.append(_transcribe)
sidecar.DISPATCH["transcribe_voice"] = app.tool_transcribe

# Read tools that read the process-wide account (poll_new is just core.poll(since_ts)).
# With two WeChat instances logged in, each call must name which account it means.
_ACCOUNT_SCOPED = {
    "list_sessions", "read_history", "search_messages", "poll_new", "list_unread",
    "read_image", "transcribe_voice", "export_chat", "preview_export",
}


def _bind_account(fn):
    @functools.wraps(fn)
    def wrapped(args):
        account = (args or {}).get("account") if isinstance(args, dict) else None
        account = str(account or "").strip()
        if account:
            core.set_account(account)
        return fn(args)
    return wrapped


for _name in _ACCOUNT_SCOPED:
    if _name in sidecar.DISPATCH:
        sidecar.DISPATCH[_name] = _bind_account(sidecar.DISPATCH[_name])


if __name__ == "__main__":
    raise SystemExit(sidecar.main())
