"""Build ui/golive.html: the real Teams card and the real model request, produced by the platform's own code on the offline demo sprint."""
import html, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path.insert(0, ROOT)
from langgraph.types import Command
import teams_card
from demo_estimate import build, make_llm
from engine import compile_app
from impls import IMPLS
from llm_live import DATA_NOTE

seen = []
def spy(model, task, payload):
    seen.append((model, task, payload)); return make_llm([])(model, task, payload)
reg, bp, ctx, logs = build(llm=spy)
app = compile_app(bp, reg, IMPLS, ctx); cfg = {"configurable": {"thread_id": "g"}}
app.invoke({"team": "demo", "board": 1, "sprint_ref": "active", "llm_checks": True}, cfg)
out = app.get_state(cfg).values
card = out["card"]; msg = teams_card.payload(card, "https://your-site.atlassian.net")
model, task, payload = seen[0]; spec = reg.tasks[task]
e = html.escape
def render(c):
    h = f'<div class="t">{e(c["body"][0]["text"])}</div><p>{e(c["body"][1]["text"])}</p>'
    for b in c["body"][2:]:
        if b["type"] == "Container":
            it = b["items"]; h += '<div class="s">' + f'<div>{e(it[0]["text"]).replace("**","")}</div>'
            h += '<div class="f">' + "".join(f'<span><i>{e(f["title"])}</i> {e(f["value"])}</span>' for f in it[1]["facts"]) + '</div>'
            if len(it) > 2: h += f'<small>{e(it[2]["text"])}</small>'
            h += '</div>'
        else: h += f'<small>{e(b["text"])}</small>'
    if c.get("actions"): h += f'<div class="b">{e(c["actions"][0]["title"])}</div>'
    return h
page = open(os.path.join(HERE, "golive_template.html"), encoding="utf-8").read()
rep = {"{{CARD}}": render(msg["attachments"][0]["content"]), "{{PAYLOAD}}": e(json.dumps(msg, indent=1)[:6000]),
       "{{MODEL}}": e(model), "{{TASK}}": e(task), "{{SYSTEM}}": e(spec["instruction"].strip() + DATA_NOTE),
       "{{USER}}": e(json.dumps(payload, indent=1, default=str)[:3500]), "{{NSTORIES}}": str(len(payload.get("stories", payload)) if isinstance(payload, dict) else len(payload)),
       "{{ROWS}}": str(len(card["rows"]))}
for k, v in rep.items(): page = page.replace(k, v)
open(os.path.join(HERE, "golive.html"), "w", encoding="utf-8").write(page); print("built", len(page))
