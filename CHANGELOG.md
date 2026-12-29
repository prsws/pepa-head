# Changelog

Newest first. Versions are `major.minor.patch`. While the major number is 0,
the Head is an early build:

- **minor** goes up when the Head does something new or the ledger's fields change;
- **patch** goes up for fixes that change neither.

The number lives in `head_proxy.py` (`__version__`). Released versions are
tagged in Git as `v0.1.0`, `v0.2.0` and so on.

## 0.1.1 (2026-12-29)

- With `HEAD_LOG_BODIES=1`, the words are shown on the console only in a
  terminal. As a service, they go to the ledger alone and not to the system
  journal.
- Adds `deploy/`: a systemd service, its settings file and install steps.

## 0.1.0 (2026-12-29)

First numbered version.

- Stands in for the Sensory Arm's external LLM endpoint and passes each call
  through unchanged.
- Reads each call: punt, memory extraction or other; the local model's prompt
  and any context it attached.
- Points out likely repeats on the console without blocking them.
- Keeps a ledger, one line per call, of what came in and what went out. The
  Head's guesses (kind of call, possible repeat) stay out of it. What was said
  is left out unless `HEAD_LOG_BODIES=1`.
- States in the README what this version is and is not, and how to go around it.
- Reports its version on `/health`, in the startup message and on every ledger
  line (`head_version`). Lines without that field were written before 0.1.0.
