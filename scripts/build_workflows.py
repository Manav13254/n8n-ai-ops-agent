#!/usr/bin/env python3
"""Generates the n8n workflow JSON files in ../workflows (keeps big Code-node JS readable)."""
import json, pathlib
OUT = pathlib.Path(__file__).resolve().parent.parent / "workflows"
LLM_URL = "={{ $env.LLM_BASE_URL }}/chat/completions"

def node(name, type_, params, pos, ver=1, **extra):
    n = {"parameters": params, "name": name, "type": type_, "typeVersion": ver, "position": pos}
    n.update(extra); return n

def conn(*pairs):
    c = {}
    for a, b, *rest in pairs:
        idx = rest[0] if rest else 0
        c.setdefault(a, {"main": []})
        while len(c[a]["main"]) <= idx: c[a]["main"].append([])
        c[a]["main"][idx].append({"node": b, "type": "main", "index": 0})
    return c

def webhook(name, path, pos):
    return node(name, "n8n-nodes-base.webhook",
        {"httpMethod": "POST", "path": path, "responseMode": "responseNode", "options": {}}, pos, 2,
        webhookId=path)

def respond(name, code_expr, pos):
    return node(name, "n8n-nodes-base.respondToWebhook",
        {"respondWith": "json", "responseBody": code_expr,
         "options": {"responseCode": 200}}, pos, 1.1)

def llm_http(name, pos):
    return node(name, "n8n-nodes-base.httpRequest", {
        "method": "POST", "url": LLM_URL, "sendBody": True, "specifyBody": "json",
        "jsonBody": "={{ JSON.stringify({model: $env.LLM_MODEL, temperature: 0, response_format: {type: 'json_object'}, messages: $json.messages}) }}",
        "options": {"timeout": 120000}}, pos, 4.2,
        retryOnFail=True, maxTries=3, waitBetweenTries=1500, onError="continueRegularOutput")

ERR_ID = "errhandler03"
def wf(name, nodes, connections, is_error_wf=False):
    d = {"name": name, "nodes": nodes, "connections": connections, "active": not is_error_wf,
         "settings": {"executionOrder": "v1"}, "meta": {"generator": "scripts/build_workflows.py"}}
    if is_error_wf: d["id"] = ERR_ID
    else: d["settings"]["errorWorkflow"] = ERR_ID
    return d

RESP_OK = r"""
const d = $('Route By Category').first().json;
return [{json: {status: 'processed', request_id: d.request_id, category: d.result.category, priority: d.result.priority, summary: d.result.summary, action_items: d.result.action_items, route: d.route, delivered: !$input.first().json.error}}];
"""
RESP_FAIL = r"""
const d = $('Build Dead Letter').first().json;
return [{json: {status: 'failed', request_id: d.request_id, reason: d.reason, note: 'stored in dead-letter sink'}}];
"""
# ---------------- 01 document intake ----------------
VALIDATE = r"""
const b = $input.first().json.body || {};
const errors = [];
if (typeof b.text !== 'string' || b.text.trim().length < 20) errors.push('text must be a string of at least 20 chars');
if (typeof b.text === 'string' && b.text.length > 20000) errors.push('text exceeds 20000 chars');
if (errors.length) return [{json: {valid: false, http_status: 400, error: 'invalid_request', details: errors}}];
const system = `You classify business documents and extract fields. Reply with ONLY a JSON object:
{"category": "invoice|meeting_notes|support_request|other", "summary": "<=40 words", "priority": "low|medium|high", "entities": {"people": [], "organizations": [], "amounts": [], "dates": []}, "action_items": [{"task": "", "owner": ""}]}`;
return [{json: {valid: true, request_id: 'req_' + Date.now().toString(36) + Math.random().toString(36).slice(2,6),
  title: b.title || 'untitled', source: b.source || 'api', text: b.text, attempt: 1,
  messages: [{role: 'system', content: system}, {role: 'user', content: `Title: ${b.title||''}\n\n${b.text}`}]}}];
"""
PARSE = r"""
// Parses and schema-validates the model output. Never trusts the LLM blindly.
const ctx = $('Validate Request').first().json;
const resp = $input.first().json;
const CATS = ['invoice','meeting_notes','support_request','other'];
const PRI = ['low','medium','high'];
function fail(reason) { return [{json: {...ctx, ok: false, reason, raw: resp.error ? String(resp.error.message||resp.error) : undefined}}]; }
if (resp.error) return fail('llm_call_failed');
let content = resp?.choices?.[0]?.message?.content;
if (typeof content !== 'string') return fail('empty_llm_response');
const m = content.match(/\{[\s\S]*\}/);               // tolerate prose / code fences around the JSON
if (!m) return fail('no_json_in_response');
let o; try { o = JSON.parse(m[0]); } catch (e) { return fail('invalid_json'); }
const errs = [];
if (!CATS.includes(o.category)) errs.push('category');
if (typeof o.summary !== 'string' || !o.summary.trim()) errs.push('summary');
if (!PRI.includes(o.priority)) errs.push('priority');
if (!o.entities || typeof o.entities !== 'object') o.entities = {people:[],organizations:[],amounts:[],dates:[]};
for (const k of ['people','organizations','amounts','dates']) if (!Array.isArray(o.entities[k])) o.entities[k] = [];
if (!Array.isArray(o.action_items)) o.action_items = [];
o.action_items = o.action_items.filter(a => a && typeof a.task === 'string' && a.task.trim()).map(a => ({task: a.task.trim(), owner: a.owner || 'unassigned'}));
if (errs.length) return fail('schema_invalid:' + errs.join(','));
return [{json: {...ctx, ok: true, result: o}}];
"""
ROUTE = r"""
const d = $input.first().json, r = d.result;
const actions = {
  invoice: {destination: 'finance_queue', action: 'create_payable_review'},
  meeting_notes: {destination: 'notes_db', action: 'store_notes_and_create_tasks'},
  support_request: {destination: 'support_queue', action: 'open_ticket'},
  other: {destination: 'inbox_triage', action: 'manual_triage'}
}[r.category];
const escalate = r.priority === 'high';
return [{json: {...d, route: {...actions, escalate}, sink_payload: {
  type: 'document_processed', request_id: d.request_id, title: d.title, source: d.source,
  category: r.category, priority: r.priority, summary: r.summary, entities: r.entities,
  action_items: r.action_items, destination: actions.destination, action: actions.action, escalate}}}];
"""
DEAD = r"""
const d = $input.first().json;
return [{json: {type: 'dead_letter', request_id: d.request_id, title: d.title, reason: d.reason, text_preview: String(d.text).slice(0, 300), failed_at: new Date().toISOString()}}];
"""
n = [
 webhook("Doc Intake Webhook", "doc-intake", [0,300]),
 node("Validate Request", "n8n-nodes-base.code", {"jsCode": VALIDATE}, [220,300], 2),
 node("Request Valid?", "n8n-nodes-base.if", {"conditions": {"options": {"caseSensitive": True, "typeValidation": "strict", "version": 2},
   "conditions": [{"id": "c1", "leftValue": "={{ $json.valid }}", "rightValue": True, "operator": {"type": "boolean", "operation": "true", "singleValue": True}}], "combinator": "and"}}, [440,300], 2.2),
 respond("Respond 400", "={{ {error: $json.error, details: $json.details} }}", [660,500]),
 llm_http("LLM Classify + Extract", [660,200]),
 node("Parse + Schema Validate", "n8n-nodes-base.code", {"jsCode": PARSE}, [880,200], 2),
 node("Model Output OK?", "n8n-nodes-base.if", {"conditions": {"options": {"caseSensitive": True, "typeValidation": "strict", "version": 2},
   "conditions": [{"id": "c2", "leftValue": "={{ $json.ok }}", "rightValue": True, "operator": {"type": "boolean", "operation": "true", "singleValue": True}}], "combinator": "and"}}, [1100,200], 2.2),
 node("Route By Category", "n8n-nodes-base.code", {"jsCode": ROUTE}, [1320,100], 2),
 node("Deliver To Sink", "n8n-nodes-base.httpRequest", {"method": "POST", "url": "={{ $env.SINK_URL }}", "sendBody": True, "specifyBody": "json",
   "jsonBody": "={{ JSON.stringify($json.sink_payload) }}", "options": {"timeout": 15000}}, [1540,100], 4.2,
   retryOnFail=True, maxTries=3, waitBetweenTries=1000, onError="continueRegularOutput"),
 node("Build Response", "n8n-nodes-base.code", {"jsCode": RESP_OK}, [1760,100], 2),
 respond("Respond OK", "={{ $json }}", [1980,100]),
 respond("UNUSED", "={{ {status: 'processed', request_id: $('Route By Category').first().json.request_id, category: $('Route By Category').first().json.result.category, priority: $('Route By Category').first().json.result.priority, summary: $('Route By Category').first().json.result.summary, action_items: $('Route By Category').first().json.result.action_items, route: $('Route By Category').first().json.route, delivered: !$json.error} }}", [1760,100]),
 node("Build Dead Letter", "n8n-nodes-base.code", {"jsCode": DEAD}, [1320,320], 2),
 node("Write Dead Letter", "n8n-nodes-base.httpRequest", {"method": "POST", "url": "={{ $env.SINK_URL }}", "sendBody": True, "specifyBody": "json",
   "jsonBody": "={{ JSON.stringify($json) }}", "options": {"timeout": 15000}}, [1540,320], 4.2, retryOnFail=True, maxTries=3, waitBetweenTries=1000, onError="continueRegularOutput"),
 node("Build Fail Response", "n8n-nodes-base.code", {"jsCode": RESP_FAIL}, [1760,320], 2),
 respond("Respond 502", "={{ $json }}", [1980,320]),
]
n = [x for x in n if x["name"] != "UNUSED"]
# 502 status for failed path
n[-1]["parameters"]["options"]["responseCode"] = 502
n[3]["parameters"]["options"]["responseCode"] = 400
c = conn(("Doc Intake Webhook","Validate Request"),("Validate Request","Request Valid?"),
 ("Request Valid?","LLM Classify + Extract",0),("Request Valid?","Respond 400",1),
 ("LLM Classify + Extract","Parse + Schema Validate"),("Parse + Schema Validate","Model Output OK?"),
 ("Model Output OK?","Route By Category",0),("Model Output OK?","Build Dead Letter",1),
 ("Route By Category","Deliver To Sink"),("Deliver To Sink","Build Response"),("Build Response","Respond OK"),
 ("Build Dead Letter","Write Dead Letter"),("Write Dead Letter","Build Fail Response"),("Build Fail Response","Respond 502"))
(OUT/"01-document-intake.json").write_text(json.dumps(wf("01 Document Intake (classify, extract, route)", n, c), indent=2) + "\n")

# ---------------- 02 tool-using agent ----------------
AGENT_INIT = r"""
const b = $input.first().json.body || {};
if (typeof b.goal !== 'string' || b.goal.trim().length < 3) return [{json: {valid:false, http_status:400, error:'goal required'}}];
const system = `You are a task agent with tools. Each turn reply with ONLY one JSON object, either
{"tool": "<name>", "args": {...}}  or  {"final": "<answer>"}.
Tools:
- calculator {"expression": "2*(3+4)"}   arithmetic only
- lookup_doc {"id": "<doc id>"}          fetch a document from the knowledge base
- list_docs {}                           list available document ids and titles
Use tools when needed, then give {"final": ...}. Max ${$env.AGENT_MAX_STEPS || 5} tool calls.`;
return [{json: {valid:true, run_id:'run_'+Date.now().toString(36), goal:b.goal, step:0, trace:[],
  messages:[{role:'system',content:system},{role:'user',content:b.goal}]}}];
"""
AGENT_STEP = r"""
// Interprets the model's reply, enforces the step budget, executes the chosen tool in a sandboxed Code node.
const prev = $('Agent State').first().json;
const resp = $input.first().json;
const max = parseInt($env.AGENT_MAX_STEPS || '5', 10);
const KB = {
  'kb-001': {title: 'Refund policy', body: 'Refunds are issued within 14 days of purchase. Amounts over 500 USD need manager approval.'},
  'kb-002': {title: 'Onboarding checklist', body: '1. Create accounts. 2. Assign mentor. 3. Schedule week-1 review. 4. Grant repo access.'},
  'kb-003': {title: 'Pricing', body: 'Starter 29 USD/month, Team 99 USD/month, Enterprise on request.'}
};
const state = {...prev};
state.step = (prev.step || 0) + 1;
state.messages = [...prev.messages];
if (resp.error) return [{json: {...state, done: true, status: 'error', answer: null, reason: 'llm_call_failed'}}];
const content = resp?.choices?.[0]?.message?.content || '';
const m = content.match(/\{[\s\S]*\}/);
let act; try { act = m && JSON.parse(m[0]); } catch (e) { act = null; }
state.messages.push({role: 'assistant', content});
if (!act) {
  if (state.step >= max) return [{json: {...state, done: true, status: 'error', reason: 'unparseable_reply'}}];
  state.messages.push({role: 'user', content: 'Invalid reply. Respond with ONLY a JSON object as specified.'});
  state.trace = [...prev.trace, {step: state.step, error: 'unparseable'}];
  return [{json: {...state, done: false}}];
}
if (act.final !== undefined) return [{json: {...state, done: true, status: 'ok', answer: String(act.final), trace: [...prev.trace, {step: state.step, final: true}]}}];
if (state.step > max) return [{json: {...state, done: true, status: 'step_budget_exceeded', answer: null}}];
let out;
try {
  if (act.tool === 'calculator') {
    const ex = String(act.args?.expression || '');
    if (!/^[0-9+\-*/().%\s]+$/.test(ex)) throw new Error('expression has disallowed characters');
    out = String(Function('"use strict"; return (' + ex + ')')());
  } else if (act.tool === 'lookup_doc') {
    const d = KB[act.args?.id]; if (!d) throw new Error('unknown doc id');
    out = JSON.stringify(d);
  } else if (act.tool === 'list_docs') {
    out = JSON.stringify(Object.entries(KB).map(([id, d]) => ({id, title: d.title})));
  } else throw new Error('unknown tool: ' + act.tool);
} catch (e) { out = 'TOOL_ERROR: ' + e.message; }
state.messages.push({role: 'user', content: `Tool result for ${act.tool}: ${out}`});
state.trace = [...prev.trace, {step: state.step, tool: act.tool, args: act.args, result: out.slice(0, 300)}];
return [{json: {...state, done: false}}];
"""
n = [
 webhook("Agent Webhook", "agent", [0,300]),
 node("Agent State", "n8n-nodes-base.code", {"jsCode": AGENT_INIT}, [220,300], 2),
 node("Goal Valid?", "n8n-nodes-base.if", {"conditions": {"options": {"caseSensitive": True, "typeValidation": "strict", "version": 2},
   "conditions": [{"id": "c1", "leftValue": "={{ $json.valid }}", "rightValue": True, "operator": {"type": "boolean", "operation": "true", "singleValue": True}}], "combinator": "and"}}, [440,300], 2.2),
 respond("Respond 400", "={{ {error: $json.error} }}", [660,520]),
 llm_http("LLM Step", [660,260]),
 node("Interpret + Run Tool", "n8n-nodes-base.code", {"jsCode": AGENT_STEP}, [880,260], 2),
 node("Done?", "n8n-nodes-base.if", {"conditions": {"options": {"caseSensitive": True, "typeValidation": "strict", "version": 2},
   "conditions": [{"id": "c2", "leftValue": "={{ $json.done }}", "rightValue": True, "operator": {"type": "boolean", "operation": "true", "singleValue": True}}], "combinator": "and"}}, [1100,260], 2.2),
 node("Build Result", "n8n-nodes-base.code", {"jsCode": "const j = $input.first().json; return [{json: {run_id: j.run_id, status: j.status, answer: j.answer ?? null, reason: j.reason, steps: j.step, trace: j.trace}}];"}, [1320,160], 2),
 respond("Respond Result", "={{ $json }}", [1540,160]),
]
n[3]["parameters"]["options"]["responseCode"] = 400
# loop-back: "Interpret + Run Tool" output feeds the next LLM call but 'Agent State' must also see updated state
# -> loop node re-reads state from itself via $('Interpret + Run Tool'); so make Agent State lookups robust:
n[5]["parameters"]["jsCode"] = n[5]["parameters"]["jsCode"].replace(
  "const prev = $('Agent State').first().json;",
  "const prev = ($('Interpret + Run Tool').isExecuted ? $('Interpret + Run Tool').last().json : $('Agent State').first().json);")
c = conn(("Agent Webhook","Agent State"),("Agent State","Goal Valid?"),("Goal Valid?","LLM Step",0),("Goal Valid?","Respond 400",1),
 ("LLM Step","Interpret + Run Tool"),("Interpret + Run Tool","Done?"),("Done?","Build Result",0),("Build Result","Respond Result"),("Done?","LLM Step",1))
# messages for LLM Step come from $json.messages (state carried through)
(OUT/"02-tool-using-agent.json").write_text(json.dumps(wf("02 Tool-Using Agent (bounded loop)", n, c), indent=2) + "\n")

# ---------------- 03 error handler ----------------
ERRFMT = r"""
const e = $input.first().json;
return [{json: {type: 'workflow_error', workflow: e.workflow?.name, execution_id: e.execution?.id, failed_node: e.execution?.lastNodeExecuted,
  message: e.execution?.error?.message, at: new Date().toISOString()}}];
"""
n = [
 node("Error Trigger", "n8n-nodes-base.errorTrigger", {}, [0,200]),
 node("Format Alert", "n8n-nodes-base.code", {"jsCode": ERRFMT}, [220,200], 2),
 node("Send Alert", "n8n-nodes-base.httpRequest", {"method": "POST", "url": "={{ $env.ALERT_URL || $env.SINK_URL }}", "sendBody": True, "specifyBody": "json",
   "jsonBody": "={{ JSON.stringify($json) }}", "options": {"timeout": 10000}}, [440,200], 4.2, retryOnFail=True, maxTries=3, waitBetweenTries=2000),
]
c = conn(("Error Trigger","Format Alert"),("Format Alert","Send Alert"))
(OUT/"03-error-handler.json").write_text(json.dumps(wf("03 Global Error Handler", n, c, True), indent=2) + "\n")

# ---------------- 04 evals ----------------
CASES = r"""
const cases = JSON.parse($env.EVAL_CASES_JSON || 'null') || [
 {id:'inv-1', expect:'invoice', text:'Invoice #4471 from Acme Supplies for 2,340 USD, due 30 November. Please arrange payment.'},
 {id:'mtg-1', expect:'meeting_notes', text:'Meeting notes, product sync, 3 Oct. Priya will update the roadmap. Rahul to fix the login bug by Friday. Next sync Tuesday.'},
 {id:'sup-1', expect:'support_request', text:'Hi support, I cannot log in to my account since yesterday and the password reset email never arrives. Please help urgently.'},
 {id:'oth-1', expect:'other', text:'Reminder that the office plants get watered on Thursdays. Thanks everyone for keeping the kitchen tidy.'}
];
return cases.map(c => ({json: c}));
"""
SCORE = r"""
const rows = $input.all().map(i => i.json);
const cases = $('Load Golden Cases').all().map(i => i.json);
const results = rows.map((r, i) => {
  const got = r.category || (r.body && r.body.category) || null;
  return {id: cases[i].id, expected: cases[i].expect, got, pass: got === cases[i].expect};
});
const passed = results.filter(r => r.pass).length;
return [{json: {type: 'eval_report', total: results.length, passed, pass_rate: results.length ? +(passed/results.length).toFixed(3) : 0, results, ran_at: new Date().toISOString()}}];
"""
n = [
 node("Manual / Webhook Start", "n8n-nodes-base.webhook", {"httpMethod": "POST", "path": "run-evals", "responseMode": "responseNode", "options": {}}, [0,200], 2, webhookId="run-evals"),
 node("Nightly Schedule", "n8n-nodes-base.scheduleTrigger", {"rule": {"interval": [{"field": "cronExpression", "expression": "0 2 * * *"}]}}, [0,380], 1.2),
 node("Load Golden Cases", "n8n-nodes-base.code", {"jsCode": CASES}, [220,280], 2),
 node("Call Intake Pipeline", "n8n-nodes-base.httpRequest", {"method": "POST", "url": "={{ $env.INTAKE_URL || 'http://localhost:5678/webhook/doc-intake' }}", "sendBody": True, "specifyBody": "json",
   "jsonBody": "={{ JSON.stringify({title: $json.id, text: $json.text, source: 'eval'}) }}", "options": {"timeout": 150000, "response": {"response": {"neverError": True}}}}, [440,280], 4.2),
 node("Score", "n8n-nodes-base.code", {"jsCode": SCORE}, [660,280], 2),
 node("Publish Report", "n8n-nodes-base.httpRequest", {"method": "POST", "url": "={{ $env.SINK_URL }}", "sendBody": True, "specifyBody": "json",
   "jsonBody": "={{ JSON.stringify($json) }}", "options": {"timeout": 15000}}, [880,280], 4.2, onError="continueRegularOutput"),
 node("Final Report", "n8n-nodes-base.code", {"jsCode": "return [{json: $('Score').first().json}];"}, [1100,280], 2),
 respond("Respond Report", "={{ $json }}", [1320,280]),
]
n[3]["parameters"]["options"]["response"]["response"]["responseFormat"] = "json"
c = conn(("Manual / Webhook Start","Load Golden Cases"),("Nightly Schedule","Load Golden Cases"),("Load Golden Cases","Call Intake Pipeline"),
 ("Call Intake Pipeline","Score"),("Score","Publish Report"),("Publish Report","Final Report"),("Final Report","Respond Report"))
(OUT/"04-eval-harness.json").write_text(json.dumps(wf("04 Eval Harness (golden set)", n, c), indent=2) + "\n")
print("ok")
