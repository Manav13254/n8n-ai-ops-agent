#!/usr/bin/env python3
"""Mock OpenAI-compatible LLM (port 9001) + sink/alert receiver (port 9002) for offline tests.
The mock LLM is a deterministic keyword classifier and scripted tool-caller. It is NOT a real model;
it exists so workflow logic (routing, validation, retries, loops) can be tested without GPU/network."""
import json, re, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
SINK = []; FLAKY_SEEN = set()

def classify(text):
    t = text.lower()
    if "invoice" in t or "payment" in t: cat = "invoice"
    elif "meeting" in t or "notes" in t: cat = "meeting_notes"
    elif "support" in t or "cannot log in" in t or "help" in t: cat = "support_request"
    else: cat = "other"
    pri = "high" if ("urgent" in t or "asap" in t) else ("medium" if cat != "other" else "low")
    amounts = re.findall(r"\d[\d,]*(?:\.\d+)?\s?(?:USD|EUR|INR)", text)
    items = [{"task": m.strip(), "owner": m.split()[0]} for m in re.findall(r"([A-Z][a-z]+ (?:will|to) [^.]+)\.", text)]
    return {"category": cat, "summary": text[:80], "priority": pri,
            "entities": {"people": [], "organizations": [], "amounts": amounts, "dates": []}, "action_items": items}

def agent_reply(msgs):
    goal = next(m["content"] for m in msgs if m["role"] == "user")
    tool_results = [m["content"] for m in msgs if m["role"] == "user" and m["content"].startswith("Tool result")]
    g = goal.lower()
    if "loop forever" in g: return json.dumps({"tool": "list_docs", "args": {}})
    if "refund" in g:
        if not tool_results: return json.dumps({"tool": "lookup_doc", "args": {"id": "kb-001"}})
        return json.dumps({"final": "Refunds within 14 days; over 500 USD needs manager approval."})
    if "calculate" in g or "total" in g:
        if not tool_results:
            expr = re.split(r"calculate(?: total)?", goal, flags=re.I)[-1].strip()
            return json.dumps({"tool": "calculator", "args": {"expression": expr}})
        return json.dumps({"final": "The result is " + tool_results[-1].split(": ")[-1]})
    if "garbage" in g: return "I am not going to use JSON, sorry"
    return json.dumps({"final": "no tool needed"})

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        b = json.dumps(obj).encode(); self.send_response(code)
        self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path.startswith("/sink"): return self._send(200, SINK)
        self._send(404, {})
    def do_DELETE(self): SINK.clear(); self._send(200, {"cleared": True})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path.endswith("/chat/completions"):
            msgs = body["messages"]; sys_prompt = msgs[0]["content"]
            if "task agent with tools" in sys_prompt: content = agent_reply(msgs)
            else:
                text = msgs[-1]["content"]
                if "[[FLAKY]]" in text and text not in FLAKY_SEEN:
                    FLAKY_SEEN.add(text); return self._send(500, {"error": "transient"})
                if "[[BAD_JSON]]" in text: content = "Sorry, here is no JSON."
                elif "[[BAD_SCHEMA]]" in text: content = json.dumps({"category": "spam", "summary": "x", "priority": "low"})
                else: content = "```json\n" + json.dumps(classify(text)) + "\n```"
            return self._send(200, {"choices": [{"message": {"role": "assistant", "content": content}}]})
        SINK.append(body); self._send(200, {"ok": True})

if __name__ == "__main__":
    for port in (9001, 9002):
        threading.Thread(target=ThreadingHTTPServer((__import__("os").environ.get("MOCK_HOST", "127.0.0.1"), port), H).serve_forever, daemon=True).start()
    print("mock LLM :9001  sink :9002", flush=True); threading.Event().wait()
