"""Read native dialogue in place. Only completed main-agent turns can be evidence."""
from collections import Counter
import hashlib
import json
import re
import subprocess


def _lines(path):
    if path.suffix != ".zst":
        with path.open("rb") as stream:
            yield from stream
        return
    try:
        import zstandard
    except ImportError:
        # Optional alternate backend for machines with only the zstd executable.
        with subprocess.Popen(["zstd", "-qdc", "--", str(path)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                yield from proc.stdout
                if proc.wait():
                    raise ValueError(f"Unreadable compressed session {path}")
            finally:
                if proc.poll() is None:
                    proc.terminate()
        return
    # A truncated frame must not advance the session cursor.
    decoder = zstandard.ZstdDecompressor().decompressobj()
    tail = bytearray()
    try:
        with path.open("rb") as stream:
            while block := stream.read(8192):
                while block:
                    if decoder.eof:
                        decoder = zstandard.ZstdDecompressor().decompressobj()
                    data = decoder.decompress(block)
                    start = 0
                    while (end := data.find(b"\n", start)) >= 0:
                        tail.extend(data[start:end + 1])
                        yield bytes(tail)
                        tail.clear()
                        start = end + 1
                    tail.extend(data[start:])
                    block = decoder.unused_data
        if not decoder.eof:
            raise ValueError(f"Truncated compressed session {path}")
        if tail:
            yield bytes(tail)
    except zstandard.ZstdError as exc:
        raise ValueError(f"Unreadable compressed session {path}") from exc


def rows(path):
    for number, raw in enumerate(_lines(path), 1):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            row = None
        if (not isinstance(row, dict) or (row.get("type") in {"session_meta", "response_item", "event_msg"}
                                         and not isinstance(row.get("payload"), dict))):
            row = {}
        yield number, raw, row


def session_header(path):
    """Inspect a bounded header. Never retain the agent prompt or tool catalogue."""
    if "subagents" in path.parts or path.name.startswith("agent-"):
        return {}
    for number, _, row in rows(path):
        if number > 256:
            break
        if row.get("type") == "session_meta":
            meta = row.get("payload") or {}
            return {k: meta[k] for k in ("id", "cwd", "timestamp", "source", "thread_source")
                    if k in meta} | {"provider": "codex"}
        if row.get("sessionId") and row.get("cwd"):
            if row.get("isSidechain"):
                return {}
            return {"id": row["sessionId"], "cwd": row["cwd"],
                    "sdk": str(row.get("entrypoint", "")).startswith("sdk-"),
                    "timestamp": row.get("timestamp"), "provider": "claude_code"}
    return {}


def message_body(row, provider):
    if provider != "claude_code":
        return row.get("payload", {}) if row.get("type") == "response_item" else {}
    if (row.get("type") not in {"user", "assistant"}
            or row.get("isSidechain") or row.get("isMeta") or row.get("isCompactSummary")
            or row.get("toolUseResult") is not None):
        return {}
    body = row.get("message", {})
    if not isinstance(body, dict) or body.get("role") != row["type"]:
        return {}
    content = body.get("content", [])
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    return {**body, "type": "message", "content": content}


def message_text(body):
    return "\n".join(item["text"] for item in (body.get("content") or [])
                     if isinstance(item, dict) and isinstance(item.get("text"), str)
                     and item.get("type") in {"input_text", "output_text", "text"})


def claude_text(row, clean):
    text = clean(message_text(message_body(row, "claude_code")))
    if text.startswith(("<local-command-", "<command-name>", "<system-reminder>",
                        "<task-notification>", "<teammate-message>",
                        "[Request interrupted by user", "This session is being continued")):
        return ""
    return text


JOB = re.compile(
    r"(?i)(^automation:|this is phase [ab]|run (?:the )?(?:weekly|monthly|native monthly) "
    r"(?:central|repo|reflection|axiom)|automation context)")
ROBOT = re.compile(r"(?i)(automation|app_tool|subagent|agent_created|scheduled|heartbeat)")


def messages(path, header, digest, clean, *, context=False, single_reply=False):
    """Return filtered messages with the outcome of each message's own turn."""
    if (not header.get("id") or isinstance(header.get("source"), dict)
            or header.get("source") == "exec" or header.get("sdk")):
        return [], {}
    provider = header["provider"]
    native = provider == "claude_code"
    result, pending, parents, users = [], [], {}, {}
    counts = Counter()
    turn = None
    starts = 0
    thread = header.get("thread_source", "")
    job = thread in ("automation", "agent_created_thread")

    def close(status):
        for item in pending:
            item["completion"] = status
        pending.clear()

    for number, raw, row in rows(path):
        if not row:
            counts["malformed"] += 1
            close("ambiguous")
            continue
        kind = row.get("type")
        body = message_body(row, provider)
        role = body.get("role")
        if native:
            uid = row.get("uuid")
            if not uid or row.get("isSidechain") or row.get("sessionId") != header["id"]:
                continue
            parents[uid] = row.get("parentUuid")
            interrupted = role == "user" and message_text(body).startswith("[Request interrupted")
            if interrupted or (role == "assistant" and body.get("stop_reason") in {"end_turn", "refusal"}):
                # Resolve the chain as it existed at completion, before a later fork or replay.
                parent, seen = parents[uid], set()
                while parent and parent not in seen:
                    if parent in users:
                        if users[parent]["completion"] == "unfinished":
                            users[parent]["completion"] = "interrupted" if interrupted else "complete"
                        break
                    seen.add(parent)
                    parent = parents.get(parent)
            origin = row.get("origin")
            origin = origin.get("kind") if isinstance(origin, dict) else origin
            # Claude Desktop marks many human prompts as promptSource=sdk.
            job = (str(row.get("entrypoint", "")).startswith("sdk-")
                   or row.get("turnOrigin") not in (None, "human", "user")
                   or origin not in (None, "human", "user"))
        elif kind == "session_meta":
            meta = row.get("payload", {})
            if meta.get("source") == "exec":
                return [], {}  # A repeated header must not admit a noninteractive run.
            if meta.get("id") != header["id"] or isinstance(meta.get("source"), dict):
                raise ValueError("Ambiguous session identity")
        elif kind == "event_msg":
            event = row["payload"]
            marker = event.get("type")
            if marker == "task_started":
                close("unmatched")
                turn = event.get("turn_id")
                attribution = event.get("turn_attribution")
                trigger = attribution.get("turn_trigger") if isinstance(attribution, dict) else None
                job = bool(ROBOT.search(str(trigger)) or thread == "agent_created_thread"
                           or (not trigger and thread == "automation" and starts == 0))
                starts += 1
            elif marker in ("turn_aborted", "task_complete"):
                if event.get("turn_id") == turn:
                    close("complete" if marker == "task_complete" else "interrupted")
                    turn = None
                elif pending:
                    counts["unmatched_stops"] += 1
            continue
        if (role not in {"user", "assistant"} or body.get("type", "message") != "message"
                or (role == "assistant" and not context)):
            continue
        original = message_text(body)
        text = claude_text(row, clean) if native else clean(original)
        if not text:
            continue
        reply = original.strip().startswith("<send_user_message_question_reply>")
        automatic = role == "user" and (JOB.search(text) or (job and not (single_reply and reply)))
        if automatic:
            counts["automation"] += 1
        message = {"line": number, "role": role, "sha256": hashlib.sha256(raw).hexdigest(),
                   "text": "" if automatic else text}
        if automatic:
            message["origin"] = "automation"
        if single_reply and role == "user":
            # Approval is stricter than a monthly answer. Compare the unprocessed message.
            message["standalone"] = bool(not (automatic or job or reply)
                and not ROBOT.search(str(thread)) and not ROBOT.search(str(header.get("source")))
                and len(body.get("content", [])) == 1 and original.strip() == text.strip())
        if role == "user":
            key = uid if native else body.get("id") or digest([row.get("timestamp"), text])
            message.update(source_id=("dialog-claude-" if native else "dialog-") + digest(key)[:24],
                           timestamp=row.get("timestamp") or header.get("timestamp"),
                           cwd=row.get("cwd", header.get("cwd")), completion="unfinished")
            if native:
                users[uid] = message
            elif body.get("turn_id", turn) != turn or (starts and not turn):
                message["completion"] = "ambiguous"
            else:
                if turn:
                    message["turn_id"] = turn
                pending.append(message)
        result.append(message)
    counts.update(m["completion"] for m in result if m["role"] == "user")
    return result, dict(counts)
