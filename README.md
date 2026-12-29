# pepa-head

The Head of [Pepa](https://ai4aging.org), a local-first assistant for aging in
place. Pepa is built like an octopus: semi-autonomous Arms do the work, and a
Head coordinates them.

This is an early build, grown one small step at a time. Today the Head does one
thing: it stands in for the "external LLM" (large language model) endpoint that
the Sensory Arm calls when a question is too big for its small local model.

```
Sensory Arm  -->  Head  -->  model server
```

The Sensory Arm ([pepa-sensory-arm-house](https://github.com/prsws/pepa-sensory-arm-house),
which runs inside Home Assistant) sends the same request and gets the same
answer as before. The difference is that there is now code in the middle.

## What it does today

- **Passes each call through unchanged**, in both directions.
- **Reads each call** on the way: whether it is a *punt* (a question the local
  model handed up) or a memory extraction, what the local model wrote, and what
  context it attached.
- **Points out likely repeats** on the console: a punt within 3 seconds of the
  last answer to the same caller. Nothing is blocked.
- **Fails clearly.** If the model server is down or slow, the caller gets an
  error that says so, just before the Sensory Arm's own 30-second limit.
- **Keeps a ledger:** one line per call.

There is no model inside the Head. It is plain code.

## What this version is, and is not

- **The ledger is an observation log.** It notes what comes in and what goes
  out, with no interpretation added. It is not a work queue, and nothing is run
  or resumed from it.
- **The chat endpoint is open to any Pepa subsystem that needs it.** As
  subsystems evolve, they move to other endpoints. The Sensory Arm is the first
  user. It is planned to get a switch between this plain endpoint and a smarter
  mode based on the Agent2Agent (A2A) protocol. Neither the switch nor that mode
  is built yet.
- **This version is not a memory manager.** Memory extractions pass through it,
  but it is only a paper pusher: it does not judge, change or store memories.
  That may change as Pepa evolves.

## Run it

Needs Python 3.14 or later, and a model server with an OpenAI-compatible API.

```bash
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
HEAD_UPSTREAM=http://<model-server>:<port>/v1 .venv/bin/python head_proxy.py
```

Check it from the same machine:

```bash
curl http://127.0.0.1:8200/health
```

To let the Sensory Arm reach it, add `HEAD_HOST=0.0.0.0`, then set the
integration's External LLM Base URL to `http://<this-machine>:8200/v1`.

> **The Head has no login of its own.** With `HEAD_HOST=0.0.0.0`, any device on
> the network can use it. Keep it on a trusted home network.

To keep it running on a Linux machine or container, see
[deploy/INSTALL.md](deploy/INSTALL.md).

## Going around the Head

If the Head is down or misbehaving, the calls that pass through it fail, even if
the model server is fine. To take it out of the path, set the Sensory Arm's
External LLM Base URL back to the model server's own address, the same one as
`HEAD_UPSTREAM`. Nothing else changes, and calls made that way are missing from
the ledger.

Simple commands, such as turning on a light, do not pass through the Head.

## Settings

All are environment variables.

| Variable | What it sets | Default |
|---|---|---|
| `HEAD_UPSTREAM` | The real model server | `http://192.168.10.5:7999/v1` |
| `HEAD_HOST` | Address to listen on | `127.0.0.1` (this machine only) |
| `HEAD_PORT` | Port to listen on | `8200` |
| `HEAD_TIMEOUT` | Seconds allowed per call | `29` |
| `HEAD_LEDGER` | Where calls are noted | `ledger/calls.jsonl` |
| `HEAD_LOG_BODIES` | `1` also records what was asked and answered | `0` |

## Endpoints

| Endpoint | What it does |
|---|---|
| `POST /v1/chat/completions` | Reads the call, forwards it and records it |
| `GET /v1/models` | Passes through the model server's list |
| `GET /health` | Says whether the Head itself is up, and its version |

## The ledger and privacy

Each call adds one line of JSON to `ledger/calls.jsonl`: when it ended, who
called, which model, how it ended, how long it took and how big it was. It also
carries a call ID and the version of the Head that wrote it.

The caller is a network address. One Home Assistant is one caller, whoever is
speaking.

The console also shows two guesses that stay out of the ledger: the kind of
call, taken from the wording the Sensory Arm uses today, and a possible repeat,
taken from timing alone.

What was said is opt-in. It is left out by default, because these calls carry
household conversations. `HEAD_LOG_BODIES=1` adds it to the ledger. It is also
shown on the console, but only in a terminal, so a service does not leave a
second copy in the system journal. Git ignores the ledger, so it stays on the machine that ran the Head.

## Tests

```bash
.venv/bin/python -m pytest
```

The tests use a fake model server, so they need no network and no model.

## Known limits

- **Cold starts:** if the model server is still loading a model, the first call
  can time out. Asking again once it has loaded works.
- **The prompt is the local model's wording**, not the person's own words. The
  Sensory Arm does not send those yet.
- **Rejected punts are invisible here.** When the local model attaches context
  in the wrong shape, the Sensory Arm drops the call before it reaches the Head.
- **Streaming:** answers are sent back whole, not word by word.

## Where it is going

The proposed design is open for comments:
[Head Call for Review](https://ai4aging.org/head/head-call-for-review/).
Most of it is not built. This repository holds what works so far.

## Versions

Changes are listed in [CHANGELOG.md](CHANGELOG.md), newest first.

## License

MIT. See [LICENSE.md](LICENSE.md).
