# The copilot agent service

This is the piece you did not have. It runs on port 8091, and it is what your
Spring Boot `/api/agent/chat` calls.

Tested here against a stub backend that behaves like your controllers: 15 tests
pass, and I started it as a real HTTP server and drove it with curl. What I
could **not** test is your actual Spring Boot, because there is no JDK in my
workspace and your database is not here.

## Run it in four commands

```bash
cd copilot-agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # Windows
pip install -r requirements.txt
```

Create the secret. **The same value must go into Spring Boot**, or every
Confirm is refused as a bad signature:

```bash
# Windows PowerShell
$env:COPILOT_GATE_SECRET = -join ((1..32) | ForEach-Object { '{0:x}' -f (Get-Random -Max 16) })
$env:COPILOT_BACKEND_BASE_URL = "http://localhost:8080"
uvicorn app.main:app --port 8091
```

```bash
# bash
export COPILOT_GATE_SECRET="$(openssl rand -hex 32)"
export COPILOT_BACKEND_BASE_URL="http://localhost:8080"
uvicorn app.main:app --port 8091
```

Then check it:

```bash
curl http://localhost:8091/healthz
curl -X POST http://localhost:8091/agent/chat \
  -H 'content-type: application/json' \
  -d '{"message":"list my clients","rmId":"1001","allowedClients":["AB345678"]}'
```

There is **no model key required** for this. Without `ANTHROPIC_API_KEY` a
deterministic rule planner runs: it reads the scope decision, calls the right
tools, and composes an answer from tool output only. It is a stand-in, not the
product's brain, and it is labelled as one. Set the key and the same turn goes
through a real model, no code change.

## What the service does on a turn

```
Spring Boot POST /agent/chat  {message, rmId, allowedClients}
  |
  1. scope: refuse off-topic and injection before any tool or token is spent
  2. find the client code inside the message text (AB345678)
  3. resolve it to a numeric id via GET /client/resolve   (once, cached)
  4. call the tool that answers the question
  5. if it is a write: mint a card and stop. Nothing is written.
  6. otherwise: compose an answer, then check every figure is in the evidence
  |
200 {kind, text, action?, toolsUsed, turnId, timings_ms}
```

`timings_ms` is the point. Run one real turn and you can see how much of your
latency is the model and how much is your chain.

## Two things I verified because they are the ones that break

**A client on another RM's book and a code that does not exist give the same
answer.** Not just the same words: the same keys, the same `toolsUsed` (empty),
nothing distinguishing. That property caught a real bug while I was building
this, because recording `ok: false` on the tool call made the two responses
differ by one boolean. It is fixed, and there is a test.

**The card your Confirm button sends verifies with the Java format.**
`app/gate.py` and `GateTokenService.java` must agree byte for byte:
`hex(json) + "." + hex(hmac_sha256)`, keys sorted, compact separators. A test
pins the shape, and `spring-boot-copilot/verify/test_gate_interop.py` checks it
from the Java side. If you change a key name on one side, every Confirm is
refused, so keep both checks.

## The one endpoint to add to Spring Boot

The agent needs to turn `AB345678` into the numeric id your schema uses.
`ClientResolveController.java` is in `spring-boot-copilot`. It needs one derived
query on your repository:

```java
Optional<Client> findByClientCode(String clientCode);
```

If that method is missing, the agent falls back to passing the code through
unchanged, which your current endpoints will reject with a 400. That is a clear
failure, not a wrong-client, which is the right way for it to break.

## What still is not real

- **The planner is deterministic.** Good enough to prove the wiring and to write
  your evaluation questions against. Not good enough to ship as the brain.
- **`rmId` still travels in the request body.** It comes from Spring Boot, which
  derives `allowedClients` from the database, so the scope is enforced. But the
  RM id itself is not yet proven by a signature. That is the next security step,
  not a blocker for a local demo.
- **`/agent/confirm` only verifies.** Spring Boot performs the write, because it
  owns the calendar token and the preference table. The agent's confirm endpoint
  exists so you can test the gate on its own.
- **In-memory client id cache.** Correct for one instance, wrong for two. It
  becomes a shared cache when you scale out.
