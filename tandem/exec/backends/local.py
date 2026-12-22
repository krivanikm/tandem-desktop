import asyncio
import json
import os
import re
import sys
import time
import urllib.request

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tandem import state
from tandem.exec import common

NUDGE = "Odpovedz výhradne posledným riadkom JSON podľa formátu zo zadania."
TIMEOUT_MSG = "Vypršal časový limit"
SKIPPED_MSG = "Preskočené: predchádzajúci krok vrátil PAUSED"
MAX_NUDGES = 3
MAX_PAUSES = 2
TERMINAL = ("NEEDS_APPROVAL", "DENIED", "STOPPED")
APPROVAL_RE = re.compile(r"NEEDS_APPROVAL id=(\S+) category=(\S*):\s*(.*)", re.S)


def chat(lc: dict, messages: list[dict], tools: list[dict], timeout_s: float) -> dict:
    body = json.dumps({"model": lc["model"], "messages": messages, "tools": tools, "tool_choice": "auto"})
    req = urllib.request.Request(
        lc["base_url"].rstrip("/") + "/chat/completions",
        data=body.encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read())


def openai_tools(tools: list) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description or "",
                "parameters": tool.inputSchema or {"type": "object", "properties": {}},
            },
        }
        for tool in tools
    ]


def picture(content) -> dict:
    return {"type": "image_url", "image_url": {"url": f"data:{content.mimeType};base64,{content.data}"}}


def tool_message(call_id: str, text: str) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": text}


def verdict(text: str, cfg: dict) -> dict | None:
    head = text.lstrip()
    marker = next((m for m in TERMINAL if head.startswith(m)), None)
    if marker is None:
        return None
    if marker == "STOPPED":
        return common.outcome("stopped", state.load(cfg).reason or head[:300])
    if marker == "DENIED":
        return common.outcome("stuck", head[:300])
    found = APPROVAL_RE.search(head)
    approval = None
    if found:
        approval = common.approval_of({"approval": {"id": found[1], "category": found[2], "reason": found[3]}})
    if approval is None:
        return common.outcome("error", f"NEEDS_APPROVAL bez id: {head[:200]}")
    return common.outcome("needs_approval", approval["reason"] or "Čaká sa na súhlas", approval)


async def loop(task: str, cfg: dict, tools: list, call, deadline: float) -> dict:
    limit = int(cfg["exec"]["max_actions"])
    max_failures = int(cfg["exec"]["max_failures"])
    schemas = openai_tools(tools)
    messages = [{"role": "user", "content": task}]
    actions = nudges = failures = pauses = 0
    try:
        while True:
            st = state.load(cfg)
            if st.mode == "stop":
                return common.outcome("stopped", st.reason)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return common.outcome("error", TIMEOUT_MSG)
            reply = await asyncio.to_thread(chat, cfg["exec"]["local"], messages, schemas, remaining)
            message = reply["choices"][0]["message"]
            messages.append(message)
            calls = message.get("tool_calls") or []
            if not calls:
                res = common.parse_result(message.get("content") or "")
                if res is not None:
                    return res
                nudges += 1
                if nudges > MAX_NUDGES:
                    return common.outcome("error", "Model neodpovedal vo formáte výsledku")
                messages.append({"role": "user", "content": NUDGE})
                continue
            pictures = []
            halted = False
            for item in calls:
                st = state.load(cfg)
                if st.mode == "stop":
                    return common.outcome("stopped", st.reason)
                if halted:
                    messages.append(tool_message(item["id"], SKIPPED_MSG))
                    continue
                if st.mode == "pause":
                    text, images, failed = f"PAUSED: {st.reason}", [], False
                else:
                    if actions >= limit:
                        return common.outcome("stuck", "Dosiahnutý limit krokov")
                    actions += 1
                    fn = item["function"]
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except ValueError:
                        text, images, failed = "Neplatné argumenty nástroja (nie je JSON)", [], True
                    else:
                        text, images, failed = await asyncio.wait_for(call(fn["name"], args), deadline - time.monotonic())
                messages.append(tool_message(item["id"], text))
                final = verdict(text, cfg)
                if final is not None:
                    return final
                failures = failures + 1 if failed else 0
                if failures >= max_failures:
                    return common.outcome("stuck", f"{failures} po sebe idúcich zlyhaní: {text[:200]}")
                pauses = pauses + 1 if text.startswith("PAUSED") else 0
                if pauses >= MAX_PAUSES:
                    return common.outcome("stuck", text[:300])
                halted = pauses > 0
                pictures.extend(images)
            if pictures:
                messages.append({"role": "user", "content": [{"type": "text", "text": "Obrázky z nástrojov:"}, *pictures]})
    except TimeoutError:
        return common.outcome("error", TIMEOUT_MSG)


async def session(task: str, cfg: dict, env: dict, deadline: float) -> dict:
    params = StdioServerParameters(command="tandem", args=["gw"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as mcp:
            await mcp.initialize()
            tools = (await mcp.list_tools()).tools

            async def call(name: str, args: dict) -> tuple[str, list[dict], bool]:
                reply = await mcp.call_tool(name, arguments=args)
                text = "\n".join(c.text for c in reply.content if c.type == "text")
                return text, [picture(c) for c in reply.content if c.type == "image"], bool(reply.isError)

            return await loop(task, cfg, tools, call, deadline)


def available(cfg: dict) -> bool:
    try:
        with urllib.request.urlopen(cfg["exec"]["local"]["base_url"].rstrip("/") + "/models", timeout=1):
            return True
    except OSError:
        return False


def run(task: str, cfg: dict, env: dict, timeout_s: int) -> dict:
    job = json.dumps({"task": task, "cfg": cfg, "timeout_s": timeout_s}, ensure_ascii=False)
    rc, out, err = common.run_process([sys.executable, "-m", __name__], cfg, env, timeout_s, stdin=job)
    return common.finish(out, rc, err)


def main(argv: list[str]) -> int:
    job = json.load(sys.stdin)
    deadline = time.monotonic() + job["timeout_s"]
    try:
        res = asyncio.run(session(job["task"], job["cfg"], dict(os.environ), deadline))
    except Exception as exc:
        res = common.outcome("error", str(exc)[:300])
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
