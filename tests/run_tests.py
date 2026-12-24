#!/usr/bin/env python3
"""End-to-end tests against a running n8n (default http://127.0.0.1:5678) + mock services (mock/mock_services.py).
Usage: python3 tests/run_tests.py     (start scripts/run_local.sh and mock/mock_services.py first)"""
import json, sys, time, urllib.request, urllib.error
N8N = "http://127.0.0.1:5678/webhook"; SINK = "http://127.0.0.1:9002/sink"
def call(url, body=None, method="POST"):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=150) as r: return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"null")
results = []
def check(name, cond, detail=""):
    results.append(cond); print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
call(SINK, method="DELETE")
intake = lambda text, title="t": call(f"{N8N}/doc-intake", {"title": title, "text": text})

s, r = intake("Invoice #4471 from Acme Supplies for 2,340 USD, due 30 November. Please arrange payment.")
check("intake: invoice routed to finance_queue", s == 200 and r.get("category") == "invoice" and r["route"]["destination"] == "finance_queue", (s, r))
s, r = intake("Meeting notes product sync. Priya will update the roadmap. Rahul to fix the login bug by Friday.")
check("intake: meeting notes -> action items extracted", s == 200 and r.get("category") == "meeting_notes" and len(r["action_items"]) == 2, (s, r))
s, r = intake("Hi support, I cannot log in and need help ASAP, it is urgent.")
check("intake: urgent support request escalates", s == 200 and r["priority"] == "high" and r["route"]["escalate"] is True, (s, r))
s, r = call(f"{N8N}/doc-intake", {"title": "x", "text": "short"})
check("intake: too-short text rejected with 400", s == 400 and r["error"] == "invalid_request", (s, r))
s, r = call(f"{N8N}/doc-intake", {"text": "x" * 20001})
check("intake: oversized text rejected with 400", s == 400, (s, r))
s, r = intake("Some document body that makes the model reply with prose [[BAD_JSON]] and nothing else.")
check("intake: non-JSON model output -> 502 + dead letter", s == 502 and r["reason"] == "no_json_in_response", (s, r))
s, r = intake("Another document body whose model output has a wrong schema [[BAD_SCHEMA]] right here.")
check("intake: schema-invalid model output -> 502", s == 502 and r["reason"].startswith("schema_invalid"), (s, r))
s, r = intake("Invoice for retry test, payment 100 USD [[FLAKY]] please process.")
check("intake: transient LLM 500 is retried and succeeds", s == 200 and r.get("category") == "invoice", (s, r))
_, sink = call(SINK, method="GET")
check("sink: 2 failures dead-lettered", sum(1 for x in sink if x.get("type") == "dead_letter") == 2, sink)
check("sink: 4 documents delivered", sum(1 for x in sink if x.get("type") == "document_processed") == 4, len(sink))

s, r = call(f"{N8N}/agent", {"goal": "What is the refund policy?"})
check("agent: uses lookup_doc tool then answers", s == 200 and r["status"] == "ok" and any(t.get("tool") == "lookup_doc" for t in r["trace"]), (s, r))
s, r = call(f"{N8N}/agent", {"goal": "Calculate total 12*(3+4)"})
check("agent: calculator tool gives 84", s == 200 and r["status"] == "ok" and "84" in r["answer"], (s, r))
s, r = call(f"{N8N}/agent", {"goal": "loop forever please"})
check("agent: step budget stops runaway loop", s == 200 and r["status"] == "step_budget_exceeded" and r["steps"] <= 6, (s, r))
s, r = call(f"{N8N}/agent", {"goal": "garbage reply test"})
check("agent: unparseable replies end with error, not hang", s == 200 and r["status"] == "error", (s, r))
s, r = call(f"{N8N}/agent", {"goal": ""})
check("agent: empty goal rejected", s == 400, (s, r))
s, r = call(f"{N8N}/agent", {"goal": "Calculate 1+1; process.exit()"})
check("agent: calculator input sandboxed (disallowed chars)", s == 200 and "TOOL_ERROR" in json.dumps(r["trace"]), (s, r))

s, r = call(f"{N8N}/run-evals", {})
check("evals: golden set pass rate 1.0 on 4 cases", s == 200 and r["total"] == 4 and r["pass_rate"] == 1.0, (s, r))
print(f"\n{sum(results)}/{len(results)} passed"); sys.exit(0 if all(results) else 1)
