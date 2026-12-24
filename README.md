# n8n AI Ops Agent

Four self-hostable n8n workflows that turn unstructured documents and free-form goals into structured, routed, testable output. Runs against any OpenAI-compatible endpoint, with a local Ollama model as the default.

The workflow JSON is generated from a Python build script, so the JavaScript inside the Code nodes stays readable and every change to a workflow shows up as a reviewable diff.

| Workflow | Trigger | What it does |
|---|---|---|
| `01-document-intake` | `POST /webhook/doc-intake` | Classifies and extracts a document, validates the model's output in code, routes it by category, dead-letters failures |
| `02-tool-using-agent` | `POST /webhook/agent` | Bounded agent loop over three tools with a hard step budget |
| `03-error-handler` | n8n Error Trigger | Global failure path for the other three workflows |
| `04-eval-harness` | `POST /webhook/run-evals`, nightly 02:00 | Scores the intake pipeline against a golden set and publishes a report |

## 1. Document intake

`POST /webhook/doc-intake` with `{title, text, source}`.

```
webhook -> validate -> LLM (3 tries) -> parse + schema check -+-> route by category -> sink (3 tries) -> 200
                                                              +-> dead letter -> 502
```

**Input validation** runs before any model call: `text` must be a string of at least 20 characters and at most 20,000, `title` and `source` fall back to `untitled` and `api`. A rejected request returns 400 with the field errors and never reaches the model.

**The model contract** is one JSON object: `category` (`invoice`, `meeting_notes`, `support_request`, `other`), `summary` of 40 words or fewer, `priority` (`low`, `medium`, `high`), `entities` with `people`, `organizations`, `amounts` and `dates`, and `action_items` as `{task, owner}` pairs. The HTTP node sends `temperature: 0` and `response_format: {"type": "json_object"}`.

**Validation happens in code, not in the prompt.** The Parse node pulls the first `{...}` block out of the reply, so a fenced code block or a sentence of preamble does not break the run, then checks every field against the allowed values. A wrong category, a missing summary or a bad priority fails the request. Entity arrays are defaulted, action items without a task string are dropped, and a missing owner becomes `unassigned`. The model's output is data to be checked, not a result to be trusted.

**Routing** maps the category to a destination and an action:

| Category | Destination | Action |
|---|---|---|
| `invoice` | `finance_queue` | `create_payable_review` |
| `meeting_notes` | `notes_db` | `store_notes_and_create_tasks` |
| `support_request` | `support_queue` | `open_ticket` |
| `other` | `inbox_triage` | `manual_triage` |

A `high` priority sets `escalate` on the route, which travels with the payload to the sink.

**Delivery** posts the routed payload to `SINK_URL` with three attempts, one second apart, and a 15 second timeout. The webhook response reports `delivered` so a sink failure is visible in the response without failing a document that was classified successfully.

**Failures** produce a dead-letter record, not a silent drop: request id, title, reason, the first 300 characters of the text and a timestamp, posted to the same sink, with the webhook returning 502 and the reason. Reasons are specific (`llm_call_failed`, `empty_llm_response`, `no_json_in_response`, `invalid_json`, `schema_invalid:category,priority`) so a bad prompt is distinguishable from a bad model.

## 2. Tool-using agent

`POST /webhook/agent` with `{goal}`.

Each turn the model replies with exactly one JSON object: `{"tool": "<name>", "args": {...}}` or `{"final": "<answer>"}`.

| Tool | Behaviour |
|---|---|
| `calculator` | Arithmetic only. The expression must match `^[0-9+\-*/().%\s]+$` before it is evaluated, so nothing but numbers and operators reaches the evaluator. |
| `lookup_doc` | Fetches one document from a small knowledge base held in the workflow. |
| `list_docs` | Lists the available document ids and titles. |

**The loop is bounded.** `AGENT_MAX_STEPS` (default 5) caps the tool calls. Past the budget the run stops with `step_budget_exceeded` instead of spinning. An unparseable reply gets one corrective message; if the next reply is also unparseable the run ends with `error` and reason `unparseable_reply`. A tool that throws returns `TOOL_ERROR: ...` to the model as a tool result, so a bad argument is something the model can recover from rather than something that kills the execution.

The response carries `run_id`, `status` (`ok`, `error`, `step_budget_exceeded`), `answer`, `steps` and a `trace` of every tool call with its arguments and a truncated result. The trace is the point: an agent run you cannot read afterwards is not debuggable.

## 3. Global error handler

An Error Trigger registered as the `errorWorkflow` of the other three. It formats the workflow name, execution id, last executed node, error message and timestamp, then posts that to `ALERT_URL`, falling back to `SINK_URL` if no alert endpoint is configured. Three attempts, two seconds apart. One place to watch failures instead of per-workflow notification nodes.

## 4. Eval harness

`POST /webhook/run-evals`, or the 02:00 cron.

Loads a golden set of four labelled documents (one per category, replaceable with `EVAL_CASES_JSON`), calls the intake webhook over HTTP once per case, scores category accuracy, publishes an `eval_report` to the sink and returns it. A model swap or a prompt change gets a number instead of an opinion, and the nightly run keeps that number current.

## Running it

### Docker

```bash
cp .env.example .env       # set N8N_ENCRYPTION_KEY
docker compose up -d       # n8n + Postgres 16 + Ollama (pulls LLM_MODEL) + a payload sink
make import                # imports workflows/*.json
```

Then open http://localhost:5678 and activate `01`, `02` and `04`. Workflow `03` stays inactive because it is an error workflow.

The `sink` service is a small Python receiver on port 9002 that records what was delivered, so you can watch payloads arrive before wiring a real destination. `GET /sink` returns everything received, `DELETE /sink` clears it.

### Without Docker

```bash
npm i -g n8n@1.123.84
python3 mock/mock_services.py &           # mock LLM on :9001, sink on :9002
N8N_BIN=n8n bash scripts/run_local.sh &   # imports and activates the workflows, n8n on :5678
python3 tests/run_tests.py
```

`run_local.sh` imports every workflow in one pass, activates all of them except the error handler, and starts n8n on port 5678 with a temporary user folder. Against a real model, point it at Ollama first:

```bash
export LLM_BASE_URL=http://127.0.0.1:11434/v1 LLM_MODEL=llama3.2:3b
```

`make workflows` regenerates the workflow JSON from `scripts/build_workflows.py`. That script is the source of truth for node parameters, prompts and Code-node JavaScript; edit it rather than the JSON.

## Configuration

Everything is environment, no credentials or endpoints in the workflow files.

| Variable | Default | Used for |
|---|---|---|
| `N8N_ENCRYPTION_KEY` | required | n8n's stored-credential encryption |
| `POSTGRES_PASSWORD` | `n8n_change_me` | Postgres in the compose stack |
| `LLM_BASE_URL` | `http://ollama:11434/v1` | Any OpenAI-compatible endpoint |
| `LLM_MODEL` | `llama3.2:3b` | Model name passed to that endpoint |
| `SINK_URL` | `http://sink:9002/sink` | Where processed documents, dead letters and eval reports go |
| `ALERT_URL` | empty, falls back to `SINK_URL` | Error-handler destination |
| `AGENT_MAX_STEPS` | `5` | Tool-call budget for the agent |
| `INTAKE_URL` | `http://localhost:5678/webhook/doc-intake` | What the eval harness calls |
| `EVAL_CASES_JSON` | built-in four cases | Replaces the golden set |

Code nodes read these through `$env`, which is why the compose file sets `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`. `LLM_BASE_URL` and `LLM_MODEL` are resolved on every call, so pointing the workflows at a different model needs no workflow edit.

## Tests

`tests/run_tests.py` runs 17 checks against a live n8n and the mock services: category routing and escalation, input validation at both ends of the size limit, non-JSON and schema-invalid model output, a transient 500 that must be retried, dead-letter and delivery counts, agent tool use, the calculator result, the step budget, unparseable replies, an empty goal, the calculator sandbox and the eval pass rate. 17 of 17 pass against the deterministic mock LLM on n8n 1.123.84.

That mock (`mock/mock_services.py`) is a keyword classifier and a scripted tool caller, not a model. It exists so routing, retries and loop control can be tested with no GPU and no network, and it has three sentinels that drive the failure paths on demand: `[[FLAKY]]` returns a single 500, `[[BAD_JSON]]` returns prose, `[[BAD_SCHEMA]]` returns a valid JSON object with an invalid category.

`.github/workflows/test.yml` runs the same suite on every push and pull request: it regenerates the workflow JSON and fails if the committed files differ, installs n8n, starts it against the mocks, waits for the intake webhook to answer, then runs the tests and prints the n8n log if anything fails. The drift check means a hand-edited workflow JSON cannot slip through.

## Layout

```
workflows/   exported n8n workflow JSON (generated, do not edit)
scripts/     build_workflows.py (source of truth), run_local.sh
mock/        mock_services.py: mock LLM + sink receiver
tests/       run_tests.py: end-to-end suite
```

## Deployment notes

The webhooks have no authentication of their own, so terminate auth at a reverse proxy before exposing them. Set `N8N_ENCRYPTION_KEY` to a long random string and keep it out of version control. The agent and intake workflows assume a model that reliably returns a single JSON object per turn; the compose default is `llama3.2:3b`, and sub-1B models tend to fail the format requirement in the agent loop.

MIT licensed.
