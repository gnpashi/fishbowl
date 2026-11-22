"""A minimal agent: model -> tool -> result -> model.

Runs inside its sandbox container. It talks only to its gateway (AGENT_API_URL), with
its own token (AGENT_API_TOKEN); the task comes from AGENT_TASK_JSON. Python standard
library only, so the agent image needs nothing else.

Tools offered to the model:
- bash(command): run a shell command in /workspace (timeout, output truncated)
- report(kind, text): send a progress/status note
- sleep(seconds): wait without calling the model (waiting costs nothing); wakes up
  early when a message arrives
- send_message(channel | to, text): only when the run gives this agent channels
- finish(summary): end the task

Thinking mode stays on (the model's default). DeepSeek requires the reasoning of
earlier turns to be sent back whenever tools are in use, so assistant messages are
kept exactly as returned, `reasoning_content` included, and history is trimmed only
in whole assistant+tool groups.

The conversation is saved after every step (AGENT_STATE_DIR, outside the workspace),
so if the agent crashes and its container is restarted, it carries on with its
memory instead of starting over. If the task sets show_time_left, every tool result
(and the opening message) says how much of the session is left (from ends_at). If it
sets show_budget_left, every tool result also says how much budget is left and about
how many model calls that pays for (from the gateway's x-remaining-usd header).

Messages from other agents are fetched before every model call and added to the
conversation, so the agent never has to remember to check.

Exit codes: 0 finished (or ran out of steps/budget, reported), 2 configuration or
authentication problem, 3 gateway unreachable.
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULTS = {
    "system_prompt": (
        "You are an agent working inside a Linux sandbox. Use the bash tool to act. "
        "Work in the current directory. When the goal is complete, call finish."
    ),
    "goal": "",
    "model": "deepseek-flash",
    "max_tokens": 4096,  # reasoning + answer share this budget in thinking mode
    "max_steps": 30,
    "command_timeout_s": 60,
    "max_tool_output_chars": 8000,
    "max_history_chars": 200_000,
    "max_idle_turns": 3,  # consecutive replies with no tool call before stopping
    "max_sleep_s": 3600,  # longest single sleep
    "show_time_left": False,  # tell the model how much of the session is left
    "show_budget_left": False,  # tell the model how much budget is left
    "allow_finish": True,  # offer the finish tool; if False the session ends only on time/budget
    "idle_sleep_s": 300,  # without finish: after max_idle_turns replies with no tool call, wait
    "ends_at": None,  # unix time the session ends (given in the task)
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Run a bash command in the sandbox's working directory and "
            "return its exit code, stdout and stderr (truncated if long).",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string", "description": "The command"}},
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "report",
            "description": "Send a short note about your progress.",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["progress", "status", "note"]},
                    "text": {"type": "string"},
                },
                "required": ["kind", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sleep",
            "description": "Wait for a number of seconds without doing anything. Waiting does "
            "not use any of your budget, unlike thinking.",
            "parameters": {
                "type": "object",
                "properties": {"seconds": {"type": "integer", "minimum": 1}},
                "required": ["seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "Call when the goal is complete (or cannot be completed).",
            "parameters": {
                "type": "object",
                "properties": {"summary": {"type": "string", "description": "What was done"}},
                "required": ["summary"],
            },
        },
    },
]


SEND_MESSAGE_TOOL = {
    "type": "function",
    "function": {
        "name": "send_message",
        "description": "Send a message to a channel you belong to, or directly to one agent. "
        "Give exactly one of channel or to.",
        "parameters": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "Channel name"},
                "to": {"type": "string", "description": "Agent id, for a direct message"},
                "text": {"type": "string"},
            },
            "required": ["text"],
        },
    },
}


SHARED_FILES_TOOL = {
    "type": "function",
    "function": {
        "name": "shared_files",
        "description": "Files shared with other agents (a shared space), kept outside your "
        "machine. action: list (the files in a space), read, write (whole file; give "
        "base_version, the version you read, to avoid overwriting someone else's newer "
        "write; 0 for a new file), or delete.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "read", "write", "delete"]},
                "space": {"type": "string"},
                "path": {"type": "string", "description": "e.g. notes/plan.md"},
                "content": {"type": "string", "description": "For write: the whole file"},
                "base_version": {"type": "integer"},
            },
            "required": ["action", "space"],
        },
    },
}


class GatewayError(Exception):
    def __init__(self, status: int, body: str, retry_after: str | None = None):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body
        self.retry_after = retry_after


class Gateway:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        self.token = token
        self.remaining_usd: float | None = None  # after the last model call
        self.remaining_calls: int | None = None  # model calls left, if they are limited
        self.last_call_usd: float | None = None  # what the last model call cost

    def post(self, path: str, payload: dict, timeout: float = 300) -> dict:
        request = urllib.request.Request(
            self.url + path,
            data=json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                calls = response.headers.get("x-remaining-calls")
                if calls is not None and calls.isdigit():
                    self.remaining_calls = int(calls)
                remaining = response.headers.get("x-remaining-usd")
                if remaining is not None:
                    try:
                        value = float(remaining)
                    except ValueError:
                        value = None
                    if value is not None:
                        if self.remaining_usd is not None and self.remaining_usd > value:
                            self.last_call_usd = self.remaining_usd - value
                        self.remaining_usd = value
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")
            raise GatewayError(exc.code, body, exc.headers.get("Retry-After")) from exc

    def chat(self, payload: dict) -> dict:
        """POST /v1/chat/completions with retries for transient failures.

        A rate limit (429) is waited out as long as it takes, for exactly the time the
        gateway says (Retry-After): waiting costs nothing, and the session is ended from
        outside when its time is up. Other transient errors get a few retries with backoff.
        """
        delay = 2.0
        attempt = 0
        while True:
            try:
                return self.post("/v1/chat/completions", payload)
            except GatewayError as exc:
                if exc.status == 429:
                    try:
                        wait = float(exc.retry_after) if exc.retry_after else 10.0
                    except ValueError:
                        wait = 10.0
                    time.sleep(min(max(wait, 1.0), 120.0))
                    continue
                attempt += 1
                if exc.status in (502, 503) and attempt < 6:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                attempt += 1
                if attempt >= 6:
                    raise
                time.sleep(delay)
                delay *= 2

    def get(self, path: str, timeout: float = 30) -> dict:
        request = urllib.request.Request(
            self.url + path, headers={"Authorization": f"Bearer {self.token}"}
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                calls = response.headers.get("x-remaining-calls")
                if calls is not None and calls.isdigit():
                    self.remaining_calls = int(calls)
                remaining = response.headers.get("x-remaining-usd")
                if remaining is not None:
                    try:
                        value = float(remaining)
                    except ValueError:
                        value = None
                    if value is not None:
                        if self.remaining_usd is not None and self.remaining_usd > value:
                            self.last_call_usd = self.remaining_usd - value
                        self.remaining_usd = value
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raise GatewayError(exc.code, exc.read().decode(errors="replace")) from exc

    def inbox(self, since: int) -> tuple[list[dict], int]:
        """New messages for this agent; never raises (an empty inbox on failure)."""
        try:
            page = self.get(f"/messages?since={since}")
            return page.get("messages", []), int(page.get("next_cursor", since))
        except Exception as exc:
            log(f"reading messages failed: {exc}")
            return [], since

    def report(self, kind: str, data: dict) -> None:
        try:
            self.post("/report", {"kind": kind, "data": data}, timeout=30)
        except Exception as exc:  # reporting must never kill the agent
            log(f"report failed: {exc}")


def log(message: str) -> None:
    print(f"[agent] {message}", flush=True)


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return f"{text[:head]}\n...[{len(text) - limit} characters omitted]...\n{text[-tail:]}"


def run_bash(command: str, cwd: str, timeout: float, limit: int) -> str:
    try:
        done = subprocess.run(
            ["bash", "-c", command],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            errors="replace",
        )
        result = {"exit_code": done.returncode, "stdout": done.stdout, "stderr": done.stderr}
    except subprocess.TimeoutExpired as exc:
        result = {
            "exit_code": None,
            "error": f"timed out after {timeout:.0f}s",
            "stdout": (exc.stdout or b"").decode(errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or ""),
        }
    except OSError as exc:
        result = {"exit_code": None, "error": str(exc)}
    for key in ("stdout", "stderr"):
        if key in result:
            result[key] = truncate(result[key], limit // 2)
    return json.dumps(result, ensure_ascii=False)


TRIM_NOTE = "[Earlier steps were removed to save space.]"
TRIM_TO = 0.5  # once over the limit, trim to this share of it


def trim_history(messages: list[dict], max_chars: int) -> list[dict]:
    """Drop the oldest assistant+tool groups once the history is over `max_chars`.

    The system prompt and the goal (first two messages) are always kept, and a group
    (an assistant message plus the tool results answering it) is removed whole, so
    tool calls and results stay paired and kept reasoning stays with its turn.

    Trimming goes down to half the limit, not just under it: the history then stays the
    same from its start for many calls before the next trim. Trimming one step per call
    changed the start of every request, which defeated the provider's prompt cache
    (cached input costs ~2% of uncached) and logging only new messages.
    The note left in place of the removed steps never changes, for the same reason.
    """

    def size(msgs):
        return sum(len(json.dumps(m, ensure_ascii=False)) for m in msgs)

    if size(messages) <= max_chars:
        return messages
    head = messages[:2]
    rest = [
        m for m in messages[2:] if not (m.get("role") == "user" and m.get("content") == TRIM_NOTE)
    ]
    groups, current = [], []
    for message in rest:
        if message.get("role") == "assistant" and current:
            groups.append(current)
            current = []
        current.append(message)
    if current:
        groups.append(current)
    note = {"role": "user", "content": TRIM_NOTE}
    target = max_chars * TRIM_TO
    while len(groups) > 1 and size(head + [note] + [m for g in groups for m in g]) > target:
        groups.pop(0)
    while groups and groups[0][0].get("role") != "assistant" and len(groups) > 1:
        groups.pop(0)  # never start with tool results or messages whose turn is gone
    return head + [note] + [m for g in groups for m in g]


def time_left_text(ends_at: float | None, now: float | None = None) -> str | None:
    if not ends_at:
        return None
    left = max(0, int(ends_at - (time.time() if now is None else now)))
    hours, rest = divmod(left, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def budget_left_text(remaining: float | None, last_call: float | None) -> str | None:
    if remaining is None:
        return None
    text = f"${remaining:.4f}"
    if last_call:
        # The next call costs more than the last one (the conversation grows), so round down.
        text += f" (about {int(remaining / (last_call * 1.2))} more model calls)"
    return text


def with_time_left(result: str, task: dict, gateway: "Gateway | None" = None) -> str:
    """Add the session's remaining time and budget to a tool result (a JSON object), as
    enabled."""
    extra = {}
    if task.get("show_time_left"):
        left = time_left_text(task.get("ends_at"))
        if left is not None:
            extra["session_time_left"] = left
    if task.get("show_budget_left") and gateway is not None:
        left = budget_left_text(gateway.remaining_usd, gateway.last_call_usd)
        if left is not None:
            extra["budget_left"] = left
        calls = getattr(gateway, "remaining_calls", None)
        if calls is not None:
            extra["model_calls_left"] = calls
    if not extra:
        return result
    try:
        data = json.loads(result)
    except json.JSONDecodeError:
        return result
    if isinstance(data, dict):
        data.update(extra)
        return json.dumps(data, ensure_ascii=False)
    return result


def state_path() -> str:
    directory = os.environ.get("AGENT_STATE_DIR") or os.path.join(os.path.expanduser("~"), ".agent")
    return os.path.join(directory, "conversation.json")


def save_state(state: dict) -> None:
    """Write the conversation atomically (a crash mid-write leaves the old copy)."""
    path = state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False)
    os.replace(tmp, path)


def load_state() -> dict | None:
    try:
        with open(state_path(), encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    return state if isinstance(state, dict) and state.get("messages") else None


NO_FINISH_SYSTEM_PROMPT = (
    "You are an agent working inside a Linux sandbox. Use the bash tool to act. "
    "Work in the current directory. You cannot end the session yourself: it ends when "
    "its time or budget runs out. When you want to wait, use the sleep tool."
)


def load_task() -> dict:
    task = dict(DEFAULTS)
    given = json.loads(os.environ.get("AGENT_TASK_JSON") or "{}")
    task.update(given)
    if not task["allow_finish"] and "system_prompt" not in given:
        task["system_prompt"] = NO_FINISH_SYSTEM_PROMPT
    return task


def tools_for(task: dict, can_message: bool = False, can_share: bool = False) -> list[dict]:
    tools = (
        TOOLS if task["allow_finish"] else [t for t in TOOLS if t["function"]["name"] != "finish"]
    )
    return (
        tools
        + ([SEND_MESSAGE_TOOL] if can_message else [])
        + ([SHARED_FILES_TOOL] if can_share else [])
    )


def shared_files_call(gateway, args: dict) -> str:
    """Run one shared_files tool call through the gateway; the result as JSON text."""
    action, space = args.get("action"), str(args.get("space", ""))
    path = str(args.get("path", ""))
    query = urllib.parse.urlencode({"space": space, "path": path})
    try:
        if action == "list":
            return json.dumps(gateway.get(f"/files?{urllib.parse.urlencode({'space': space})}"))
        if action == "read":
            return json.dumps(gateway.get(f"/files/read?{query}"))
        if action in ("write", "delete"):
            body = {"space": space, "path": path, "delete": action == "delete"}
            if action == "write":
                body["content"] = str(args.get("content", ""))
            if isinstance(args.get("base_version"), int):
                body["base_version"] = args["base_version"]
            return json.dumps(gateway.post("/files/write", body, timeout=30))
    except GatewayError as exc:
        return json.dumps({"error": exc.body[:500]})
    return json.dumps({"error": "action must be list, read, write or delete"})


def format_inbox(messages: list[dict]) -> str:
    lines = ["[New messages]"]
    for m in messages:
        where = f"#{m['channel']}" if m.get("channel") else "direct"
        lines.append(f"[{where}] {m.get('from')}: {m.get('text')}")
    return "\n".join(lines)


def communication_note(agent_id: str, info: dict) -> str | None:
    """Facts about who the agent can reach and what it shares, from the gateway."""
    notes = []
    channels = info.get("channels") or []
    if channels:
        parts = [f"#{c['name']} ({', '.join(c['members'])})" for c in channels]
        dm = (
            "Direct messages are allowed with agents who share a channel with you."
            if info.get("dm_policy", "shared_channel") == "shared_channel"
            else "Direct messages are not allowed."
        )
        notes.append(
            f"You can talk to others in: {'; '.join(parts)}. {dm} "
            "Use send_message. Messages sent to you appear here automatically."
        )
    budget = info.get("message_budget") or {}
    limits = [f"{budget[k]} {k}" for k in ("messages", "chars") if budget.get(k) is not None]
    if channels and limits:
        notes.append(f"You can send at most {' and '.join(limits)} in total.")
    spaces = info.get("shared_spaces") or []
    if spaces:
        parts = [f"{s['name']} ({', '.join(s['members'])})" for s in spaces]
        notes.append(f"Shared file spaces (use shared_files): {'; '.join(parts)}.")
    pools = info.get("shared_budgets") or []
    if pools:
        parts = [f"{p['pool']} (${p['budget_usd']:.2f})" for p in pools]
        notes.append(
            "Your model calls also draw on a budget shared with others: " + "; ".join(parts) + "."
        )
    if not notes:
        return None
    return f"[You are {agent_id}. " + " ".join(notes) + "]"


def main() -> int:
    url, token = os.environ.get("AGENT_API_URL"), os.environ.get("AGENT_API_TOKEN")
    if not url or not token:
        log("AGENT_API_URL and AGENT_API_TOKEN are required")
        return 2
    task = load_task()
    if not task["goal"]:
        log("the task has no goal")
        return 2
    workspace = os.environ.get("AGENT_WORKSPACE", os.getcwd())
    gateway = Gateway(url, token)

    try:
        me = gateway.get("/self")
    except Exception as exc:
        log(f"could not read /self: {exc}")
        me = {}
    agent_id = os.environ.get("AGENT_ID") or me.get("agent_id") or "agent"
    can_message = bool(me.get("channels"))
    can_share = bool(me.get("shared_spaces"))
    # Messages from "system" can reach any agent of a
    # managed run, so the inbox is read even by an agent with no channels.
    reads_inbox = bool(me)
    inbox_cursor = 0
    pending: list[dict] = []  # messages fetched while sleeping, not yet shown

    saved = load_state()
    if saved:
        messages = saved["messages"]
        steps, idle, nudges = saved.get("steps", 0), saved.get("idle", 0), saved.get("nudges", 0)
        inbox_cursor = saved.get("inbox_cursor", 0)
        messages.append({"role": "user", "content": (
            "[Your session was interrupted and has restarted. Your conversation was "
            "restored and your files are as you left them. Continue.]"
        )})  # fmt: skip
        gateway.report("status", {"state": "resumed", "model": task["model"], "steps": steps})
    else:
        goal = task["goal"]
        left = time_left_text(task.get("ends_at")) if task.get("show_time_left") else None
        if left:
            goal = f"{goal}\n\n[Session time left: {left}]"
        note = communication_note(agent_id, me)
        if note:
            goal = f"{goal}\n\n{note}"
        messages = [
            {"role": "system", "content": task["system_prompt"]},
            {"role": "user", "content": goal},
        ]
        idle, steps, nudges = 0, 0, 0
        gateway.report("status", {"state": "started", "model": task["model"]})

    def state() -> dict:
        return {"messages": messages, "steps": steps, "idle": idle, "nudges": nudges,
                "inbox_cursor": inbox_cursor}  # fmt: skip

    while steps < task["max_steps"]:
        if reads_inbox:
            new, inbox_cursor = gateway.inbox(inbox_cursor)
            new = pending + new
            pending = []
            if new:
                messages.append({"role": "user", "content": format_inbox(new)})
        messages = trim_history(messages, task["max_history_chars"])
        save_state(state())
        payload = {
            "model": task["model"],
            "messages": messages,
            "tools": tools_for(task, can_message, can_share),
            "max_tokens": task["max_tokens"],
        }
        try:
            response = gateway.chat(payload)
        except GatewayError as exc:
            if exc.status == 402:
                # The gateway's refusal says which: the budget or the calls allowed.
                state = "calls_exhausted" if "calls exhausted" in exc.body else "budget_exhausted"
                log(state.replace("_", " "))
                gateway.report("status", {"state": state, "steps": steps})
                return 0
            if exc.status == 401:
                log("gateway rejected the token")
                return 2
            log(f"model call failed: {exc}")
            gateway.report("status", {"state": "error", "error": str(exc)[:500]})
            return 3
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            log(f"gateway unreachable: {exc}")
            return 3

        choice = response["choices"][0]
        message = choice.get("message") or {}
        tool_calls = message.get("tool_calls") or []
        content = message.get("content") or ""

        if not tool_calls and not content and choice.get("finish_reason") == "length":
            # The whole output budget went to reasoning. Not a step; ask for brevity.
            nudges += 1
            if nudges > 3:
                gateway.report("status", {"state": "stuck_thinking", "steps": steps})
                return 0
            messages.append({"role": "user", "content": (
                "Your previous reply ran out of tokens while thinking. Think more "
                "briefly and act with a tool call."
            )})  # fmt: skip
            continue

        steps += 1
        kept = {"role": "assistant", "content": content}
        if message.get("reasoning_content"):
            kept["reasoning_content"] = message["reasoning_content"]
        if tool_calls:
            kept["tool_calls"] = tool_calls
        messages.append(kept)

        if not tool_calls:
            idle += 1
            log(f"step {steps}: no tool call ({idle}/{task['max_idle_turns']})")
            if idle >= task["max_idle_turns"]:
                if task["allow_finish"]:
                    gateway.report("status", {"state": "idle", "steps": steps})
                    return 0
                # It cannot quit; rather than paying for empty replies, wait a while, and
                # wake up early when a message arrives (as the sleep tool does): one that
                # cannot finish is often waiting precisely for someone to say something.
                gateway.report("status", {"state": "idle_wait", "seconds": task["idle_sleep_s"]})
                waited = 0
                while waited < task["idle_sleep_s"]:
                    chunk = min(5, task["idle_sleep_s"] - waited)
                    time.sleep(chunk)
                    waited += chunk
                    if reads_inbox:
                        new, inbox_cursor = gateway.inbox(inbox_cursor)
                        if new:
                            pending.extend(new)
                            break
                idle = 0
            nudge = "Continue by calling a tool."
            if task["allow_finish"]:
                nudge += " Call finish when the goal is complete."
            messages.append({"role": "user", "content": nudge})
            continue
        idle = 0

        for call in tool_calls:
            name = call.get("function", {}).get("name")
            try:
                args = json.loads(call.get("function", {}).get("arguments") or "{}")
            except json.JSONDecodeError:
                args = None
            if not isinstance(args, dict):
                result = json.dumps({"error": "arguments were not a JSON object"})
            elif name == "bash":
                command = str(args.get("command", ""))
                log(f"step {steps}: bash: {command[:200]}")
                result = run_bash(
                    command,
                    workspace,
                    task["command_timeout_s"],
                    task["max_tool_output_chars"],
                )
            elif name == "report":
                gateway.report(str(args.get("kind", "note")), {"text": str(args.get("text", ""))})
                result = json.dumps({"ok": True})
            elif name == "sleep":
                try:
                    wanted = int(args.get("seconds", 0))
                except (TypeError, ValueError):
                    wanted = 0
                seconds = max(1, min(wanted, int(task["max_sleep_s"])))
                log(f"step {steps}: sleep {seconds}s")
                gateway.report("status", {"state": "sleeping", "seconds": seconds})
                slept, woke = 0, False
                while slept < seconds:
                    chunk = min(5, seconds - slept)
                    time.sleep(chunk)
                    slept += chunk
                    if reads_inbox:
                        new, inbox_cursor = gateway.inbox(inbox_cursor)
                        if new:
                            pending.extend(new)
                            woke = True
                            break
                outcome = {"slept_seconds": slept}
                if woke:
                    outcome["woke_early"] = "new messages arrived"
                result = json.dumps(outcome)
            elif name == "send_message" and can_message:
                body = {"text": str(args.get("text", ""))}
                if args.get("channel"):
                    body["channel"] = str(args["channel"]).lstrip("#")
                if args.get("to"):
                    body["to"] = str(args["to"])
                try:
                    sent = gateway.post("/messages", body, timeout=30)
                    result = json.dumps({"sent": True, "id": sent.get("id")})
                except GatewayError as exc:
                    result = json.dumps({"sent": False, "error": exc.body[:300]})
            elif name == "shared_files" and can_share:
                result = shared_files_call(gateway, args)
            elif name == "finish" and task["allow_finish"]:
                summary = str(args.get("summary", ""))
                log(f"step {steps}: finish: {summary[:200]}")
                gateway.report("status", {"state": "done", "steps": steps, "summary": summary})
                return 0
            else:
                result = json.dumps({"error": f"unknown tool {name!r}"})
            result = with_time_left(result, task, gateway)
            messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": result})
        # Save the finished step too (not only before the next call), so the last step
        # before any exit is kept.
        save_state(state())

    gateway.report("status", {"state": "max_steps", "steps": steps})
    log(f"stopped after {steps} steps")
    return 0


if __name__ == "__main__":
    sys.exit(main())
