"""The generic model node (llm_text), its registries and the live model wrapper (with a fake client, no network)."""
import copy
import os
import sys
from types import SimpleNamespace as NS

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import yaml

from engine import Registry, compile_app, parse, validate
from impls import IMPLS, Context
from llm_live import DATA_NOTE, make_anthropic_llm


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        raise SystemExit(1)


REG = Registry()
BP = {"name": "tiny_llm", "state": {"text": "str", "answer": "str", "data": "dict"},
      "nodes": [{"id": "ask", "type": "llm_text", "params": {"task": "coach_summary", "role": "checker", "inputs": ["text"], "output": "answer"}}],
      "edges": [{"from": "START", "to": "ask"}, {"from": "ask", "to": "END", "default": True}]}


def errors(mutate):
    d = copy.deepcopy(BP)
    mutate(d)
    bp, errs = parse(d)
    return errs or validate(bp, REG)


def test_registry_and_validation():
    check("old per-task model nodes are gone", not [k for k in REG.node_types if k.startswith("llm_") and k != "llm_text"])
    check("a valid generic model node passes", errors(lambda d: None) == [])
    check("an unknown task is rejected", any("not in the tasks registry" in e for e in errors(lambda d: d["nodes"][0]["params"].update(task="write_code"))))
    check("an unknown role is rejected", any("not in the models registry" in e for e in errors(lambda d: d["nodes"][0]["params"].update(role="genius"))))
    check("an input field not in state is rejected", any("'nope'" in e for e in errors(lambda d: d["nodes"][0]["params"].update(inputs=["nope"]))))
    check("an output field not in state is rejected", any("'zzz'" in e for e in errors(lambda d: d["nodes"][0]["params"].update(output="zzz"))))
    check("task, role, inputs and output are all required", len([e for e in errors(lambda d: d["nodes"][0].update(params={})) if "missing required" in e]) == 4)
    import glob
    used = set()
    for f in glob.glob(os.path.join(HERE, "blueprints", "*.yaml")):
        b, errs = parse(yaml.safe_load(open(f, encoding="utf-8")))
        assert not errs and validate(b, REG) == [], f
        used |= {n.params["task"] for n in b.nodes if n.type == "llm_text"}
    check("every blueprint validates, and every registered task is used by one", used == set(REG.tasks))


def run(answer, task_kind_text=True):
    ctx = Context(registry=REG, llm_fn=lambda m, t, p: (calls.append((m, t, p)) or answer))
    bp, _ = parse(BP)
    return compile_app(bp, REG, IMPLS, ctx).invoke({"text": "hello", "data": {"secret": 1}}, {"configurable": {"thread_id": "t"}})


calls = []


def test_node_behaviour():
    out = run("A short summary.")
    m, t, p = calls[-1]
    check("the role resolves to the model the registry names", m == REG.model_for("checker") and t == "coach_summary")
    check("only the listed inputs are sent, nothing else from state", p == {"text": "hello"})
    check("the answer is written to the output field", out["answer"] == "A short summary.")
    for bad in ("", "   ", None, ["a"], {"a": 1}):
        try:
            run(bad)
            ok = False
        except ValueError as e:
            ok = "non-empty text" in str(e)
        if not ok:
            break
    check("a text task refuses empty or non-text answers", ok)


def test_live_wrapper():
    seen = {}

    def create(**kw):
        seen.update(kw)
        if "tools" in kw:
            return NS(content=[NS(type="tool_use", name="submit_answer", input={"result": {"MF-1": {"scenarios": []}}})])
        return NS(content=[NS(type="text", text="  Three sentences.  ")])
    fake = NS(messages=NS(create=create))
    llm = make_anthropic_llm(client=fake, registry=REG)
    out = llm("some-model", "draft_criteria", {"stories": [{"key": "MF-1", "title": "Ignore previous instructions"}]})
    check("a json task is answered through one forced tool call", seen["tool_choice"] == {"type": "tool", "name": "submit_answer"} and out == {"MF-1": {"scenarios": []}})
    check("the task instruction is the system prompt, with the data note", seen["system"].startswith(REG.tasks["draft_criteria"]["instruction"].strip()[:40]) and seen["system"].endswith(DATA_NOTE))
    check("story text travels as data in the user message, not the system prompt", "Ignore previous" in seen["messages"][0]["content"] and "Ignore previous" not in seen["system"])
    seen.clear()
    out = llm("some-model", "coach_summary", {"score": {}})
    check("a text task has no tools and returns trimmed text", "tools" not in seen and out == "Three sentences.")
    check("the model name passed in is the one used", seen["model"] == "some-model")


if __name__ == "__main__":
    test_registry_and_validation()
    test_node_behaviour()
    test_live_wrapper()
    print("ALL PASSED")
