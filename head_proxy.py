"""
Filename: head_proxy.py
Summary: Pepa's Head. Stands in for the "external LLM" endpoint that the
         Sensory Arm (pepa-sensory-arm-house, PSA-H) calls.
         Step 1: pass each call to the real model server unchanged.
         Step 2: read each call on the way through (what kind it is, what the
         local model wrote, whether it looks like a repeat).
Version Date: 2026-12-29
Coder: Claude
Designer/Supervisor: José

    PSA-H  -->  Head (this file)  -->  model server (llama-swap, Mac Studio)

PSA-H cannot tell the difference. What changed is that there is now code in
the middle: Head.handle(), below. The Head grows from there.

Run it:       python head_proxy.py
Point PSA-H:  External LLM base URL = http://<this machine>:8200/v1

Settings (environment variables):
    HEAD_UPSTREAM     real model server      http://192.168.10.5:7999/v1
    HEAD_HOST         address to listen on   127.0.0.1 (this machine only;
                                             0.0.0.0 lets PSA-H reach it)
    HEAD_PORT         port to listen on      8200
    HEAD_TIMEOUT      seconds per call       29
    HEAD_LEDGER       where calls are noted  ledger/calls.jsonl
    HEAD_LOG_BODIES   1 = also record what was asked and answered, and show it
                      on the console when someone is watching in a terminal
"""

import asyncio
import json
import logging
import os
import sys
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response

# Changes are listed in CHANGELOG.md. Every ledger line carries this number.
__version__ = "0.1.1"

log = logging.getLogger("pepa.head")


# --- Settings ---


@dataclass(frozen=True)
class Settings:
    upstream: str = "http://192.168.10.5:7999/v1"
    host: str = "127.0.0.1"
    port: int = 8200
    # PSA-H gives up at 30 s (its tools_timeout). Stopping just before that
    # means it receives a clear error from us instead of silence.
    timeout: float = 29.0
    ledger: Path = Path(__file__).parent / "ledger" / "calls.jsonl"
    # Off by default: these calls carry household conversations.
    log_bodies: bool = False
    # Console copy of the same words. from_env() turns it on only in a terminal:
    # as a service, the console is the system journal, a second copy to look after.
    show_bodies: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ
        log_bodies = env.get("HEAD_LOG_BODIES", "0") == "1"
        return cls(
            upstream=env.get("HEAD_UPSTREAM", cls.upstream).rstrip("/"),
            host=env.get("HEAD_HOST", cls.host),
            port=int(env.get("HEAD_PORT", cls.port)),
            timeout=float(env.get("HEAD_TIMEOUT", cls.timeout)),
            ledger=Path(env.get("HEAD_LEDGER", cls.ledger)),
            log_bodies=log_bodies,
            show_bodies=log_bodies and sys.stderr.isatty(),
        )


# --- What goes in and what comes out ---


@dataclass(frozen=True)
class Call:
    """One request from an Arm, exactly as it arrived."""

    id: str
    caller: str
    body: bytes
    authorization: str | None


@dataclass(frozen=True)
class Reply:
    """What goes back to the Arm. `outcome` is for the ledger only."""

    outcome: str  # ok | upstream_error | unreachable | timeout
    status: int
    body: bytes
    content_type: str = "application/json"


# --- Reading a call ---

# PSA-H sends two jobs through this one endpoint, both as a single user message.
# These are its own words (agent/memory_extraction.py, tools/external_llm.py).
# If PSA-H rewords the first, extractions will show up here as punts.
EXTRACTION_OPENING = "You are a memory extraction assistant."
CONTEXT_MARK = "\n\nAdditional Context:\n"


@dataclass(frozen=True)
class Asked:
    """What a call says, once read."""

    kind: str  # punt | memory_extraction | other
    prompt: str = ""  # written by the local model, not the person's own words
    context: dict | None = None  # extra data the local model chose to attach


def understand(body: bytes) -> Asked:
    """Read a call. Anything not recognised is "other", and still goes through."""
    messages = _as_json(body).get("messages")
    if not (isinstance(messages, list) and len(messages) == 1 and isinstance(messages[0], dict)):
        return Asked("other")
    text = messages[0].get("content")
    if messages[0].get("role") != "user" or not isinstance(text, str):
        return Asked("other")

    if text.startswith(EXTRACTION_OPENING):
        return Asked("memory_extraction", text)

    prompt, mark, tail = text.rpartition(CONTEXT_MARK)
    context = _as_json(tail.encode()) if mark else None
    return Asked("punt", prompt, context) if context else Asked("punt", text)


# --- The Head ---


class Head:
    # A punt this soon after the last one was answered is too quick for a
    # person: the local model probably asked again on its own.
    REPEAT_WITHIN = 3.0

    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.settings = settings
        self.client = client
        # caller -> (call id, when it was answered) of its latest punt
        self.last_punt: dict[str, tuple[str, float]] = {}

    async def handle(self, call: Call) -> Reply:
        """THE CODE IN THE MIDDLE.

        Today it reads the call, forwards it untouched, and notes what happened.
        Everything the Head learns to do starts here.
        """
        asked = understand(call.body)
        start = time.perf_counter()
        repeat_of = self.looks_like_repeat(call, asked, start)

        reply = await self.forward("POST", "/chat/completions", call.body, call.authorization)

        end = time.perf_counter()
        if asked.kind == "punt":
            self.last_punt[call.caller] = (call.id, end)
        self.record(call, asked, reply, end - start, repeat_of)
        return reply

    def looks_like_repeat(self, call: Call, asked: Asked, now: float) -> str | None:
        """The id of the punt this one seems to repeat, or None. Only a guess."""
        if asked.kind != "punt" or call.caller not in self.last_punt:
            return None
        last_id, answered_at = self.last_punt[call.caller]
        return last_id if now - answered_at < self.REPEAT_WITHIN else None

    async def forward(
        self, method: str, path: str, body: bytes = b"", authorization: str | None = None
    ) -> Reply:
        """Send bytes to the model server and bring its bytes back."""
        headers = {"Content-Type": "application/json"}
        if authorization:
            headers["Authorization"] = authorization

        url = self.settings.upstream + path
        try:
            async with asyncio.timeout(self.settings.timeout):
                r = await self.client.request(method, url, content=body, headers=headers)
        except TimeoutError:
            return _failure("timeout", 504, f"no answer from {url} in {self.settings.timeout:g} s")
        except httpx.HTTPError as err:
            return _failure("unreachable", 502, f"cannot reach {url}: {type(err).__name__}: {err}")

        return Reply(
            outcome="ok" if r.is_success else "upstream_error",
            status=r.status_code,
            body=r.content,
            content_type=r.headers.get("content-type", "application/json"),
        )

    def record(
        self, call: Call, asked: Asked, reply: Reply, seconds: float, repeat_of: str | None
    ) -> None:
        """Append one line per call to the ledger, and say it on the console.

        The ledger holds only what came in and what went out. What the Head
        makes of a call (its kind, a possible repeat) is a guess, so it is said
        on the console and left out of the ledger.
        """
        answered = _as_json(reply.body)
        line = {
            "head_version": __version__,
            "call_id": call.id,
            "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "caller": call.caller,
            "model": _as_json(call.body).get("model"),
            "outcome": reply.outcome,
            "status": reply.status,
            "ms": round(seconds * 1000),
            "bytes_in": len(call.body),
            "bytes_out": len(reply.body),
            "usage": answered.get("usage"),
        }
        said = f"{asked.kind} {call.id} from {call.caller}: {reply.outcome} in {seconds:.1f} s"
        if repeat_of:
            said += f" (looks like a repeat of {repeat_of})"
        if self.settings.log_bodies:
            line["asked"] = call.body.decode("utf-8", "replace")
            line["answered"] = reply.body.decode("utf-8", "replace")
        if self.settings.show_bodies:
            context = json.dumps(asked.context, ensure_ascii=False) if asked.context else "(none)"
            said += f"\n  prompt:  {asked.prompt}\n  context: {context}\n  answer:  {_answer_text(answered)}"
        log.log(logging.INFO if reply.outcome == "ok" else logging.ERROR, said)

        try:
            self.settings.ledger.parent.mkdir(parents=True, exist_ok=True)
            with self.settings.ledger.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError:
            # The person still gets the answer; the missing line is not hidden.
            log.exception("call %s: LEDGER WRITE FAILED", call.id)


def _failure(outcome: str, status: int, message: str) -> Reply:
    log.error(message)
    body = {"error": {"message": f"Pepa Head: {message}", "type": outcome}}
    return Reply(outcome, status, json.dumps(body).encode())


def _as_json(body: bytes) -> dict:
    """Best effort: {} if it isn't a JSON object. The call is forwarded either way."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _answer_text(answered: dict) -> str:
    try:
        return str(answered["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError):
        return "(no answer text)"


# --- The door: same paths and shapes as the endpoint it replaces ---


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # timeout=None: Head.forward owns the one clock.
        # trust_env=False: ignore proxy variables; this is house traffic.
        async with httpx.AsyncClient(timeout=None, trust_env=False) as client:
            app.state.head = Head(settings, client)
            log.info(
                "Head %s listening on %s:%s -> %s",
                __version__, settings.host, settings.port, settings.upstream,
            )
            yield

    app = FastAPI(title="Pepa Head", version=__version__, lifespan=lifespan)

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request) -> Response:
        head: Head = request.app.state.head
        call = Call(
            id=str(uuid.uuid7()),
            caller=request.client.host if request.client else "unknown",
            body=await request.body(),
            authorization=request.headers.get("authorization"),
        )
        reply = await head.handle(call)
        return Response(reply.body, reply.status, media_type=reply.content_type)

    @app.get("/v1/models")
    async def models(request: Request) -> Response:
        head: Head = request.app.state.head
        reply = await head.forward("GET", "/models", authorization=request.headers.get("authorization"))
        return Response(reply.body, reply.status, media_type=reply.content_type)

    @app.get("/health")
    async def health() -> dict:
        """Is the Head itself up? Says nothing about the model server."""
        return {"status": "ok", "version": __version__, "upstream": settings.upstream}

    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    _settings = Settings.from_env()
    uvicorn.run(create_app(_settings), host=_settings.host, port=_settings.port)
