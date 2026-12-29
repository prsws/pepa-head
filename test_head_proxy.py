"""Tests for head_proxy.py. A fake model server stands in for the Mac Studio."""

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from head_proxy import Asked, Head, Settings, __version__, create_app, understand

# The body PSA-H's external_llm tool sends: one user message, four fields.
PSA_H_CALL = {
    "model": "large",
    "messages": [{"role": "user", "content": "¿Por qué el cielo es azul?"}],
    "temperature": 0.7,
    "max_tokens": 1000,
}
# Odd spacing and an unknown field: a proxy that re-writes the JSON would lose both.
ANSWER = (
    '{"choices":  [{"message": {"role": "assistant", "content": "Por la dispersión."}}],'
    ' "usage": {"total_tokens": 42}, "x_unknown": true}'
).encode()


@pytest.fixture
def studio():
    """Fake model server. Tests set .status, .answer and .delay, and read .seen."""

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            server.seen.append((self.command, self.path, dict(self.headers), body))
            time.sleep(server.delay)
            try:
                self.send_response(server.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(server.answer)))
                self.end_headers()
                self.wfile.write(server.answer)
            except OSError:
                pass  # the Head hung up first (timeout test)

        do_GET = do_POST = _reply

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.status, server.answer, server.delay, server.seen = 200, ANSWER, 0, []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def head(studio, tmp_path):
    """Builds a running Head aimed at the fake server; keyword arguments change its settings."""
    clients = []

    def start(**changes):
        settings = {
            "upstream": f"http://127.0.0.1:{studio.server_port}/v1",
            "ledger": tmp_path / "ledger" / "calls.jsonl",
        } | changes
        client = TestClient(create_app(Settings(**settings)))
        client.__enter__()
        client.ledger = settings["ledger"]
        clients.append(client)
        return client

    yield start
    for client in clients:
        client.__exit__(None, None, None)


def ask(client, call=PSA_H_CALL):
    return client.post("/v1/chat/completions", json=call, headers={"Authorization": "Bearer none"})


def ledger_lines(client):
    return [json.loads(line) for line in client.ledger.read_text(encoding="utf-8").splitlines()]


def test_call_and_answer_pass_through_unchanged(head, studio):
    raw = json.dumps(PSA_H_CALL, indent=3).encode()
    r = head().post(
        "/v1/chat/completions",
        content=raw,
        headers={"Authorization": "Bearer none", "Content-Type": "application/json"},
    )

    method, path, headers, body = studio.seen[0]
    assert (method, path) == ("POST", "/v1/chat/completions")
    assert body == raw
    assert headers["Authorization"] == "Bearer none"
    assert r.status_code == 200
    assert r.content == ANSWER


def test_model_server_error_reaches_psa_h_as_is(head, studio):
    studio.status, studio.answer = 429, b'{"error": "busy"}'
    client = head()
    r = ask(client)

    assert (r.status_code, r.content) == (429, b'{"error": "busy"}')
    assert ledger_lines(client)[0]["outcome"] == "upstream_error"


def test_model_server_down_is_a_clear_error(head):
    client = head(upstream="http://127.0.0.1:1/v1")
    r = ask(client)

    assert r.status_code == 502
    assert "cannot reach" in r.json()["error"]["message"]
    assert ledger_lines(client)[0]["outcome"] == "unreachable"


def test_slow_model_server_is_cut_off(head, studio):
    studio.delay = 1
    client = head(timeout=0.2)
    r = ask(client)

    assert r.status_code == 504
    assert ledger_lines(client)[0]["outcome"] == "timeout"


def test_ledger_notes_each_call_without_its_content(head):
    client = head()
    ask(client)
    ask(client)

    first, second = ledger_lines(client)
    assert first["model"] == "large"
    assert first["outcome"] == "ok"
    assert first["usage"] == {"total_tokens": 42}
    assert first["call_id"] < second["call_id"]  # UUIDv7 sorts by time
    text = client.ledger.read_text(encoding="utf-8")
    assert "cielo" not in text and "dispersión" not in text and "Bearer" not in text


def test_ledger_records_content_only_when_asked(head):
    client = head(log_bodies=True)
    ask(client)

    line = ledger_lines(client)[0]
    assert json.loads(line["asked"]) == PSA_H_CALL
    assert line["answered"].encode() == ANSWER


def test_broken_ledger_does_not_cost_the_person_the_answer(head, tmp_path, caplog):
    blocker = tmp_path / "a_file"
    blocker.write_text("not a folder")
    r = ask(head(ledger=blocker / "calls.jsonl"))

    assert r.content == ANSWER
    assert "LEDGER WRITE FAILED" in caplog.text


def test_models_list_passes_through(head, studio):
    studio.answer = b'{"data": [{"id": "large"}]}'
    assert head().get("/v1/models").json() == {"data": [{"id": "large"}]}
    assert studio.seen[0][:2] == ("GET", "/v1/models")


def test_health_does_not_touch_the_model_server(head, studio):
    assert head().get("/health").json()["status"] == "ok"
    assert studio.seen == []


# --- Reading the call ---


def body(text):
    return json.dumps({"model": "large", "messages": [{"role": "user", "content": text}]}).encode()


def test_reads_a_punt_and_the_context_the_local_model_attached():
    # Same layout as PSA-H: prompt, the mark, then indented JSON.
    context = {"hall_temp": 84, "zona": "pasillo"}
    text = "¿Por qué hace calor?\n\nAdditional Context:\n" + json.dumps(context, indent=2)

    assert understand(body(text)) == Asked("punt", "¿Por qué hace calor?", context)
    assert understand(body("¿Por qué?")) == Asked("punt", "¿Por qué?", None)


def test_prompt_that_only_mentions_the_mark_is_kept_whole():
    text = "Explain this:\n\nAdditional Context:\nnot json"
    assert understand(body(text)) == Asked("punt", text, None)


def test_tells_memory_extraction_from_a_punt():
    text = "You are a memory extraction assistant. Analyze this conversation..."
    assert understand(body(text)).kind == "memory_extraction"


@pytest.mark.parametrize(
    "odd",
    [
        b"",
        b"not json",
        b"[]",
        b'{"messages": null}',
        b'{"messages": []}',
        b'{"messages": ["hi"]}',
        b'{"messages": [{"role": "user", "content": null}]}',
        b'{"messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]}',
        b'{"messages": [{"role": "system", "content": "x"}, {"role": "user", "content": "y"}]}',
    ],
)
def test_unrecognised_calls_still_go_through(head, studio, odd):
    client = head()
    r = client.post("/v1/chat/completions", content=odd)

    assert understand(odd).kind == "other"
    assert r.content == ANSWER
    assert studio.seen[0][3] == odd
    assert ledger_lines(client)[0]["outcome"] == "ok"


def test_a_punt_right_after_another_is_shown_as_a_possible_repeat(head, monkeypatch, caplog):
    caplog.set_level("INFO", "pepa.head")
    client = head()
    ask(client)
    assert "repeat" not in caplog.text

    ask(client)
    assert f"looks like a repeat of {ledger_lines(client)[0]['call_id']}" in caplog.text

    caplog.clear()
    monkeypatch.setattr(Head, "REPEAT_WITHIN", 0)
    ask(client)
    assert "repeat" not in caplog.text


def test_memory_extraction_is_not_mistaken_for_a_repeat(head, caplog):
    caplog.set_level("INFO", "pepa.head")
    client = head()
    ask(client)
    client.post("/v1/chat/completions", content=body("You are a memory extraction assistant. ..."))

    assert "memory_extraction" in caplog.text
    assert "repeat" not in caplog.text


@pytest.mark.parametrize("log_bodies", [False, True])
def test_ledger_holds_what_happened_and_no_guesses(head, log_bodies):
    client = head(log_bodies=log_bodies)
    ask(client)
    ask(client)

    facts = {
        "head_version", "call_id", "at", "caller", "model", "outcome",
        "status", "ms", "bytes_in", "bytes_out", "usage",
    }
    opted_in = {"asked", "answered"} if log_bodies else set()
    assert all(set(line) == facts | opted_in for line in ledger_lines(client))


def test_console_shows_what_was_said_only_when_asked(head, caplog):
    caplog.set_level("INFO")
    ask(head())
    assert "punt" in caplog.text and "cielo" not in caplog.text

    ask(head(log_bodies=True))
    assert "cielo" not in caplog.text  # recorded, but not shown

    ask(head(log_bodies=True, show_bodies=True))
    assert "prompt:  ¿Por qué el cielo es azul?" in caplog.text
    assert "context: (none)" in caplog.text
    assert "answer:  Por la dispersión." in caplog.text


@pytest.mark.parametrize(
    "log_bodies, in_a_terminal, shown", [("1", True, True), ("1", False, False), ("0", True, False)]
)
def test_words_are_shown_only_in_a_terminal(monkeypatch, log_bodies, in_a_terminal, shown):
    monkeypatch.setenv("HEAD_LOG_BODIES", log_bodies)
    monkeypatch.setattr("sys.stderr.isatty", lambda: in_a_terminal, raising=False)

    settings = Settings.from_env()
    assert settings.log_bodies == (log_bodies == "1")
    assert settings.show_bodies == shown


# --- Version ---


def test_version_is_on_health_and_on_every_ledger_line(head):
    client = head()
    ask(client)

    assert client.get("/health").json()["version"] == __version__
    assert ledger_lines(client)[0]["head_version"] == __version__


def test_changelog_starts_with_this_version():
    changelog = (Path(__file__).parent / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## (\S+)", changelog, re.MULTILINE).group(1) == __version__
