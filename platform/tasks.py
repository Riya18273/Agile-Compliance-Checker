"""What each model task receives. `prepare` turns the node's input fields into the payload sent to the model.
Only the fields a blueprint lists as inputs are sent, so a task can never see more than it was given."""
from __future__ import annotations


def _ac_review(inputs: dict) -> dict:
    by = {d["key"]: d for d in inputs.get("issues") or []}
    return {"items": [{"key": k, "summary": by[k]["summary"], "criteria": by[k]["ac_text"] or by[k]["description"]}
                      for k in inputs.get("ac_review_queue") or [] if k in by]}


def _draft_criteria(inputs: dict) -> dict:
    by, epics = {d["key"]: d for d in inputs.get("issues") or []}, inputs.get("epics") or {}
    stories = []
    for k in inputs.get("draft_queue") or []:
        i = by[k]
        e = epics.get(i.get("epic") or "", {})
        stories.append({"key": k, "title": i["summary"], "description": i["description"],
                        "epic": {"key": i.get("epic"), "title": e.get("summary", ""), "description": e.get("description", "")}})
    return {"stories": stories, "min_scenarios": inputs.get("min_scenarios", 2)}


def _invest_judgment(inputs: dict) -> dict:
    by = {d["key"]: d for d in inputs.get("issues") or []}
    return {"stories": [{"key": k, "title": by[k]["summary"], "description": by[k]["description"]}
                        for k in inputs.get("judge_queue") or [] if k in by]}


PREPARE = {"ac_review": _ac_review, "draft_criteria": _draft_criteria, "invest_judgment": _invest_judgment}


def prepare(task: str, inputs: dict) -> dict:
    return PREPARE.get(task, lambda x: x)(inputs)
