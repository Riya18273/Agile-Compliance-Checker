"""Usage:  python run.py --title "Payments FRS" [--velocity 30] [--space TPE]
Pauses at the approval gate, then asks you to approve in the terminal."""
import argparse
import uuid

from langgraph.types import Command

from agent.graph import build_graph


def main():
    from agent import env
    env.load_env()   # local .env file; real environment variables win
    ap = argparse.ArgumentParser()
    ap.add_argument("--space", default="TPE")
    ap.add_argument("--title")
    ap.add_argument("--page-id")
    ap.add_argument("--velocity", type=int, default=30)
    ap.add_argument("--team", default="default", help="uses rules/<team>.yaml for split threshold and point scale")
    a = ap.parse_args()
    if not (a.title or a.page_id):
        ap.error("give --title or --page-id")

    graph = build_graph()
    cfg = {"configurable": {"thread_id": str(uuid.uuid4())}}
    state = {"space": a.space, "page_title": a.title, "page_id": a.page_id, "velocity": a.velocity,
             "team": a.team}

    result = graph.invoke(state, cfg)
    if "__interrupt__" in result:
        payload = result["__interrupt__"][0].value
        print(payload["sm_report"])
        print(f"\n{payload['stories']} stories, {len(payload['sprints'])} sprints")
        ok = input("Approve and export? [y/N] ").strip().lower() == "y"
        fb = "" if ok else input("Feedback: ")
        result = graph.invoke(Command(resume={"approved": ok, "feedback": fb}), cfg)

    if result.get("gap_report"):
        print(result["gap_report"])
    elif result.get("output_path"):
        print("Exported:", result["output_path"])
    else:
        print("Not approved. Feedback:", result.get("feedback"))
    if result.get("audit_path"):
        print("Audit:   ", result["audit_path"])


if __name__ == "__main__":
    main()
