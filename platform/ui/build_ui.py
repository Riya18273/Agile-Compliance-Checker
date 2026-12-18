"""Build ui/<scenario>.html from ui/data_<scenario>.json and ui/template.html.

Usage: python ui/build_ui.py planner|sprint|ac|estimate
The graph layout is computed from layout_spec: a main column of nodes, side nodes placed beside a
main node, and lanes for edges that loop back up.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
scenario = sys.argv[1] if len(sys.argv) > 1 else "planner"
data = json.load(open(os.path.join(HERE, f"data_{scenario}.json"), encoding="utf-8"))
bp, spec = data["blueprint"], data["layout_spec"]
pauses = {n["id"]: n["pauses"] for n in bp["nodes"]}

CX, W, H, STEP, Y0 = 330, 210, 46, 80, 44
SIDE_X = CX + 300
END_X = CX + W // 2 + 95
main = spec["main"]
row = {"START": 0}
for i, n in enumerate(main):
    row[n] = i + 1
for side, anchor in spec["side"].items():
    row[side] = row[anchor]
cy = lambda r: Y0 + r * STEP
nodes = {n: {"x": CX, "y": cy(row[n]), "w": W, "h": H} for n in main}
for side in spec["side"]:
    nodes[side] = {"x": SIDE_X, "y": cy(row[side]), "w": W, "h": H}
assert set(nodes) == {n["id"] for n in bp["nodes"]}, set(nodes) ^ {n["id"] for n in bp["nodes"]}

stubs = [{"name": "START", "x": CX, "y": cy(0), "w": 70, "h": 24, "owner": "__start__"}]
sib = {}
for e in bp["edges"]:
    sib.setdefault(e["from"], []).append(e)


def label_for(e):
    if e["default"]:
        return "otherwise" if any(not x["default"] for x in sib[e["from"]]) else None
    a = e["args"]
    if e["rule"] == "under_budget":
        return f"under_budget {a['field']} <= {a['budget']}"
    if "field" in a:
        return f"{e['rule']} {a['field']}"
    return e["rule"]


# Forward edges that jump over main-column nodes run down a lane on the right. The longest jump gets the outer lane, so lanes nest.
skips = sorted([e for e in bp["edges"] if e["from"] in main and e["to"] in main and row[e["to"]] - row[e["from"]] > 1],
               key=lambda e: (row[e["from"]], row[e["to"]]))
skip_rank = {(e["from"], e["to"]): len(skips) - i for i, e in enumerate(skips)}
into = {}
for e in skips:
    into.setdefault(e["to"], []).append((e["from"], e["to"]))
edges = []
for e in bp["edges"]:
    f, t = e["from"], e["to"]
    item = {"from": f, "to": t, "label": label_for(e)}
    if f == "START":
        item["d"] = f"M{CX},{cy(0) + 12} V{cy(row[t]) - H // 2}"
    elif t == "END":
        p = nodes[f]
        if f in main and pauses[f]:  # a gate in the main column: the stop sits to its right
            x0, x1 = CX + W // 2, END_X - 28
            item["d"] = f"M{x0},{p['y']} H{x1}"
            stubs.append({"name": "END", "x": END_X, "y": p["y"], "w": 56, "h": 24, "owner": f})
            item["lx"], item["ly"] = x0 + 6, p["y"] - 5
        elif f in main and main.index(f) < len(main) - 1:  # a non-gate node with more nodes below it: the stop sits to its left
            x0, x1 = CX - W // 2, CX - W // 2 - 95 + 28
            item["d"] = f"M{x0},{p['y']} H{x1}"
            stubs.append({"name": "END", "x": CX - W // 2 - 95, "y": p["y"], "w": 56, "h": 24, "owner": f})
            item["lx"], item["ly"] = x1 + 2, p["y"] - 5
        else:  # otherwise the stop sits below the node
            y2 = p["y"] + STEP
            item["d"] = f"M{p['x']},{p['y'] + H // 2} V{y2 - 12}"
            stubs.append({"name": "END", "x": p["x"], "y": y2, "w": 56, "h": 24, "owner": f})
            item["lx"], item["ly"] = p["x"] + 8, p["y"] + H // 2 + 20
    elif row[t] < row[f]:  # loop back to an earlier node, along a lane on the left
        k, text = spec["lanes"][f]
        lane = CX - W // 2 - 30 * k
        sy, ty = nodes[f]["y"], nodes[t]["y"] + (k - 2) * 7
        item["d"] = f"M{CX - W // 2},{sy} H{lane} V{ty} H{CX - W // 2}"
        item["lx"], item["ly"], item["rot"], item["label"] = lane - 5, (sy + ty) // 2, True, text
    elif (f, t) in skip_rank:  # forward jump over other main nodes: down a lane on the right, back in at the target
        k = skip_rank[(f, t)]
        lane = CX + W // 2 + 22 * k
        sy = nodes[f]["y"]
        ty = nodes[t]["y"] + (into[t].index((f, t)) - (len(into[t]) - 1) / 2) * 7
        item["d"] = f"M{CX + W // 2},{sy} H{lane} V{ty} H{CX + W // 2}"
        item["lx"], item["ly"] = CX + W // 2 + 8, sy - 5
    elif f in main and t in spec["side"]:  # branch off to a side node: right, then down
        item["d"] = f"M{CX + W // 2},{nodes[f]['y']} H{SIDE_X} V{nodes[t]['y'] - H // 2}"
        item["lx"], item["ly"] = CX + W // 2 + 8, nodes[f]["y"] - 5
    elif f in spec["side"] and t in main:  # rejoin the main column from a side node
        s, m = nodes[f], nodes[t]
        if s["y"] == m["y"]:
            item["d"] = f"M{SIDE_X - W // 2},{s['y']} H{CX + W // 2}"
            item["lx"], item["ly"] = CX + W // 2 + 8, s["y"] - 5
        else:
            item["d"] = f"M{SIDE_X},{s['y'] + H // 2} V{m['y']} H{CX + W // 2}"
            item["lx"], item["ly"] = SIDE_X + 8, s["y"] + H // 2 + 16
    else:  # main to main, next row
        y1, y2 = nodes[f]["y"] + H // 2, nodes[t]["y"] - H // 2
        item["d"] = f"M{CX},{y1} V{y2}"
        item["lx"], item["ly"] = CX + 8, (y1 + y2) // 2 + 3
    edges.append(item)

last = max(p["y"] for p in nodes.values()) + STEP + 24
data["layout"] = {"nodes": nodes, "edges": edges, "stubs": stubs,
                  "width": SIDE_X + W // 2 + 24 if spec["side"] else CX + W // 2 + max(150, 22 * len(skips) + 160), "height": last}
html = open(os.path.join(HERE, "template.html"), encoding="utf-8").read()
html = html.replace("__DOC_TITLE__", data["meta"]["doc_title"]).replace("__SEARCH__", data["meta"]["search"])
html = html.replace("Graph of the release planner blueprint", "Graph of the blueprint")
payload = json.dumps(data, default=str).replace("<", "\\u003c")
html = html.replace("__DATA__", payload)
out = os.path.join(HERE, f"{scenario}.html")
open(out, "w", encoding="utf-8").write(html)
print("built", out, os.path.getsize(out) // 1024, "KB; graph", data["layout"]["width"], "x", data["layout"]["height"])
