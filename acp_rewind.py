#!/usr/bin/env python3
"""Exercise Antigravity 1.5.25 conversation rewind over ACP v1."""

import argparse
import asyncio
import json
import re
import secrets
import shlex
import subprocess
import tempfile
import time
from collections import defaultdict
from pathlib import Path

MODEL = "gemini-4-hydrogen"
LEVEL = "low"


class RpcError(Exception):
    def __init__(self, method, error):
        self.code = error["code"]
        super().__init__(f"{method}: {json.dumps(error, ensure_ascii=False)}")


class ACP:
    def __init__(self, process, wire, tools):
        self.process = process
        self.wire = wire
        self.tools = tools
        self.serial = 0
        self.cursors = defaultdict(dict)
        self.config = defaultdict(dict)

    def log(self, file, phase, direction, msg):
        print(json.dumps({"time": time.time(), "phase": phase,
                          "direction": direction, "message": msg}, ensure_ascii=False), file=file)

    async def send(self, phase, msg):
        self.log(self.wire, phase, "send", msg)
        self.process.stdin.write((json.dumps({"jsonrpc": "2.0", **msg}) + "\n").encode())
        await self.process.stdin.drain()

    async def call(self, method, params, phase):
        self.serial += 1
        await self.send(phase, {"id": self.serial, "method": method, "params": params})
        events = defaultdict(list)
        deadline = time.monotonic() + 120
        while True:
            try:
                line = await asyncio.wait_for(self.process.stdout.readline(), deadline - time.monotonic())
            except TimeoutError as exc:
                raise RuntimeError(f"{phase}: ACP 响应超时") from exc
            if not line:
                raise RuntimeError(f"{phase}: ACP stdout 提前关闭")
            msg = json.loads(line)
            self.log(self.wire, phase, "receive", msg)
            if msg.get("method") == "session/update":
                sid, update = (msg["params"][key] for key in ("sessionId", "update"))
                events[sid].append(update)
                kind = update["sessionUpdate"]
                if kind == "cursor_update":
                    cursor = self.cursors[sid].setdefault(update["cursorId"], {})
                    if update.get("anchor") is not None:
                        cursor.setdefault("anchor", update["anchor"])
                    if "capabilities" in update:
                        cursor["capabilities"] = update["capabilities"]
                elif kind == "config_option_update":
                    self.set_config(sid, update)
                elif kind in {"tool_call", "tool_call_update"}:
                    self.log(self.tools, phase, "receive", msg)
                elif kind == "agent_message_chunk" and method == "session/prompt" and sid == params["sessionId"]:
                    print(update["content"].get("text", ""), end="", flush=True)
            elif "method" in msg and "id" in msg:
                if msg["method"] == "session/request_permission":
                    self.log(self.tools, phase, "receive", msg)
                    reply = {"result": {"outcome": {"outcome": "cancelled"}}}
                else:
                    reply = {"error": {"code": -32601, "message": "Method not supported"}}
                await self.send(phase, {"id": msg["id"], **reply})
            elif msg.get("id") == self.serial:
                if "error" in msg:
                    raise RpcError(method, msg["error"])
                return msg["result"], events

    def set_config(self, sid, result):
        if "configOptions" in result:
            self.config[sid] = {item["id"]: item["currentValue"] for item in result["configOptions"]}

    async def select_model(self, sid, result, phase):
        self.set_config(sid, result)
        for selector, value in (("model", MODEL), ("thought_level", LEVEL)):
            if self.config[sid].get(selector) != value:
                result, _ = await self.call("session/set_config_option", {
                    "sessionId": sid, "configId": selector, "value": value,
                }, phase)
                self.set_config(sid, result)
        return self.active_model(sid)

    def active_model(self, sid):
        cfg = self.config[sid]
        if (cfg.get("model"), cfg.get("thought_level")) != (MODEL, LEVEL):
            raise RuntimeError(f"ACP 未确认所选模型：{sid} {cfg}")
        return f"{MODEL}-{LEVEL}"

    async def load(self, sid, location, phase):
        self.cursors.pop(sid, None)
        _, events = await self.call("session/load", {**location, "sessionId": sid}, phase)
        return events[sid]


def user_messages(events):
    """Collapse streamed user chunks, including ACP v1 replay without IDs."""
    messages = []
    previous_user = False
    for index, update in enumerate(events):
        kind = update["sessionUpdate"]
        if kind == "user_message_chunk":
            mid = update.get("messageId")
            text = update["content"].get("text", "")
            if previous_user and messages[-1][0] == mid:
                messages[-1][1].append(text)
            else:
                messages.append((mid, [text], index))
            previous_user = True
        elif kind in {"agent_message_chunk", "agent_thought_chunk", "tool_call", "compaction"}:
            previous_user = False
    return [(mid, "".join(chunks), start) for mid, chunks, start in messages]


def anchored_forks(cursors, reply, user, original_b):
    before_b = next((mid for mid, text, _ in user_messages(user) if text == original_b), None)
    timeline = {"user_message_chunk", "agent_message_chunk", "agent_thought_chunk",
                "tool_call", "tool_call_update", "compaction"}
    last = next((event for event in reversed(reply) if event["sessionUpdate"] in timeline), {})
    after_a = last.get("messageId") if last.get("sessionUpdate") == "agent_message_chunk" else None
    for kind, mid, position in (("user_message", before_b, "before"), ("agent_message", after_a, "after")):
        if mid is not None:
            for cursor_id, cursor in cursors.items():
                anchor = cursor.get("anchor", {})
                if (anchor.get("type"), anchor.get("messageId"), anchor.get("position")) == (kind, mid, position):
                    if isinstance((cursor.get("capabilities") or {}).get("fork"), dict):
                        yield cursor_id


async def exercise(client, location, logs, editor, summary):
    keep, drop, new = (secrets.token_hex(16) for _ in range(3))
    values = {"KEEP": keep, "DROP": drop, "NEW": new}
    a = f"Remember KEEP={keep} for this chat only. Use no tools. Reply OK."
    b = f"Remember DROP={drop} for this chat only. Use no tools. Reply OK."
    c = "List the exact values of all labels I gave you in this chat. Use no tools."
    replacement = f"Remember NEW={new}. List the exact values of all labels I gave you in this chat. Use no tools."
    summary.update(values=values, turns={}, forks=[])

    init, _ = await client.call("initialize", {"protocolVersion": 1,
        "clientCapabilities": {"session": {"cursors": {}}}}, "initialize")
    caps = init["agentCapabilities"]
    session_caps = caps.get("sessionCapabilities", {})
    can_fork = "fork" in session_caps and session_caps["fork"] is not None
    can_load = caps.get("loadSession") is True
    summary.update(version=init["agentInfo"]["version"], protocol=init["protocolVersion"],
                   sessionCapabilities=session_caps, wholeSessionFork=can_fork, loadSession=can_load)
    if summary["protocol"] != 1 or summary["version"] != "1.5.25":
        raise RuntimeError("需要 Antigravity 1.5.25 / ACP v1")

    original, _ = await client.call("session/new", location, "new")
    sid = original["sessionId"]
    summary.update(original=sid, tier=original.get("_meta", {}).get("antigravity", {}).get("tier"))
    summary["activeModel"] = await client.select_model(sid, original, "select-model")
    print(f"模型：{summary['activeModel']}；会话能力：{json.dumps(session_caps)}", flush=True)

    async def turn(session, phase, text):
        active = client.active_model(session)
        print(f"\n[{phase}] ", end="", flush=True)
        result, updates = await client.call("session/prompt", {
            "sessionId": session, "prompt": [{"type": "text", "text": text}],
        }, phase)
        print(flush=True)
        events = updates[session]
        chunks = [event["content"].get("text", "") for event in events
                  if event["sessionUpdate"] == "agent_message_chunk"]
        answer = "".join(chunks)
        labels = {key: value for key, value in values.items()
                  if re.search(rf"(?<![0-9a-f]){value}(?![0-9a-f])", answer)}
        summary["turns"][phase] = dict(sessionId=session, model=active, chunks=len(chunks),
                                      answer=answer, labels=labels, stopReason=result["stopReason"])
        client.active_model(session)
        if result["stopReason"] != "end_turn" or not answer or any(
            event["sessionUpdate"] in {"tool_call", "tool_call_update"} for event in events
        ):
            raise RuntimeError(f"{phase}: 未完成一个无工具调用、有文本回答的回合")
        return events, labels, answer

    fork_errors = []

    async def fork(source, phase, cursor=None):
        params = {**location, "sessionId": source}
        if cursor is not None:
            params["cursorId"] = cursor
        record = {"operation": phase, "source": source, "cursorId": cursor}
        summary["forks"].append(record)
        start = time.monotonic()
        try:
            result, _ = await client.call("session/fork", params, phase)
        except RpcError as exc:
            fork_errors.append(exc)
            record["error"] = str(exc)
            return None
        finally:
            record["ms"] = round((time.monotonic() - start) * 1000, 1)
        record["sessionId"] = result["sessionId"]
        if record["sessionId"] == source:
            raise RuntimeError("fork 未返回独立的会话")
        return result

    a_events, _, _ = await turn(sid, "A", a)
    checkpoint = await fork(sid, "checkpoint") if can_fork else None
    saved = {"B": b}
    b_events, _, _ = await turn(sid, "B", saved["B"])
    _, control, _ = await turn(sid, "C", c)
    if not {"KEEP", "DROP"} <= control.keys():
        return "INCONCLUSIVE", "对照 C 未同时返回 KEEP 和 DROP"

    draft = logs / "draft.txt"
    draft.write_text(saved["B"], encoding="utf-8")
    print(f"已将 B 恢复到草稿：{draft}", flush=True)
    if editor:
        print(f"请将草稿全文替换为：\n{replacement}", flush=True)
        subprocess.run([*shlex.split(editor), str(draft)], check=True)
    else:
        draft.write_text(replacement, encoding="utf-8")
    edited = draft.read_text(encoding="utf-8").removesuffix("\n")
    if edited != replacement:
        raise RuntimeError("草稿未被完整替换；未提交 B′")

    async def check_branch(branch, route, phase):
        branch_sid = branch["sessionId"]
        await client.select_model(branch_sid, branch, f"{phase}-model")
        _, labels, answer = await turn(branch_sid, phase, edited)
        answer_ok = {"KEEP", "NEW"} <= labels.keys() and drop not in answer.lower()
        row = summary["turns"][phase]
        row.update(route=route, answerMatches=answer_ok, replayMatches=None)
        if can_load:
            try:
                events = await client.load(branch_sid, location, f"{phase}-replay")
            except RpcError as exc:
                row["replayError"] = str(exc)
            else:
                row["replayedUserMessages"] = [text for _, text, _ in user_messages(events)]
                row["replayMatches"] = row["replayedUserMessages"] == [a, edited]
        if answer_ok and row["replayMatches"] is not False:
            summary["route"] = route
            return True
        return False

    attempted = False
    tried = set()

    async def try_positions(reply, user):
        nonlocal attempted
        while True:
            cursor = next((candidate for candidate in anchored_forks(client.cursors[sid], reply, user, b)
                           if candidate not in tried), None)
            if cursor is None:
                return False
            tried.add(cursor)
            branch = await fork(sid, f"position-{len(tried)}", cursor)
            if branch is not None:
                attempted = True
                if await check_branch(branch, "position fork", f"B′-position-{len(tried)}"):
                    return True

    summary["liveCursorCount"] = len(client.cursors[sid])
    if can_fork and await try_positions(a_events, b_events):
        return "PASS", "游标分支的回答符合预期"
    if can_fork and can_load:
        try:
            replay = await client.load(sid, location, "original-replay")
        except RpcError as exc:
            summary["originalReplayError"] = str(exc)
        else:
            summary["replayCursorCount"] = len(client.cursors[sid])
            messages = user_messages(replay)
            if [text for _, text, _ in messages[:2]] == [a, b]:
                b_start = messages[1][2]
                if await try_positions(replay[:b_start], replay[b_start:]):
                    return "PASS", "回放后获得的游标分支的回答符合预期"
    if checkpoint is not None:
        branch = await fork(checkpoint["sessionId"], "checkpoint-branch")
        if branch is not None:
            attempted = True
            if await check_branch(branch, "checkpoint fork", "B′-checkpoint"):
                return "PASS", "预先快照可恢复到回合边界"
    if any(exc.code not in {-32601, -32602} for exc in fork_errors):
        return "INCONCLUSIVE", "fork 返回运行时错误；详见 forks 日志"
    return "FAIL", "分支回答或回放不符合预期" if attempted else "两条 ACP 路线均不可用"


async def run(args, logs, summary):
    with tempfile.TemporaryDirectory(prefix="shunter-workspace-") as cwd, \
            (logs / "rpc.jsonl").open("w", encoding="utf-8", buffering=1) as wire, \
            (logs / "tools.jsonl").open("w", encoding="utf-8", buffering=1) as tools, \
            (logs / "stderr.log").open("wb") as stderr:
        location = {"cwd": str(Path(cwd).resolve()), "mcpServers": []}
        process = await asyncio.create_subprocess_exec(
            "agy", "acp", "--log-file", str(logs / "agy.log"), cwd=cwd,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=stderr,
            limit=1 << 20,
        )
        try:
            return await exercise(ACP(process, wire, tools), location, logs, args.editor, summary)
        finally:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 3)
            except TimeoutError:
                process.kill()
                await process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--editor", help="打开已恢复的 B 草稿，例如 --editor vim；默认自动全文替换")
    args = parser.parse_args()
    logs = Path(tempfile.mkdtemp(prefix="shunter-acp-"))
    summary = {}
    print(f"日志：{logs}", flush=True)
    try:
        result, reason = asyncio.run(run(args, logs, summary))
    except (OSError, RuntimeError, RpcError, subprocess.CalledProcessError, ValueError, KeyError) as exc:
        result, reason = "INCONCLUSIVE", str(exc)
    summary.update(result=result, reason=reason)
    (logs / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n{result} — {reason}\n结果：{logs / 'summary.json'}", flush=True)
    return {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2}[result]


if __name__ == "__main__":
    raise SystemExit(main())
