from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from . import nodes
from .state import AgentState


def build_graph(checkpointer=None):
    g = StateGraph(AgentState)

    g.add_node("fetch_frs", nodes.fetch_frs)
    g.add_node("validate_template", nodes.validate_template)
    g.add_node("gap_report", nodes.gap_report)
    g.add_node("draft_stories", nodes.draft_stories)
    g.add_node("write_stories", nodes.write_stories)
    g.add_node("invest_check", nodes.invest_check)
    g.add_node("rank_and_deps", nodes.rank_and_deps)
    g.add_node("estimate", nodes.estimate)
    g.add_node("split_large", nodes.split_large)
    g.add_node("scrum_master", nodes.scrum_master)
    g.add_node("human_approval", nodes.human_approval)
    g.add_node("export", nodes.export)

    g.add_edge(START, "fetch_frs")
    g.add_edge("fetch_frs", "validate_template")
    g.add_conditional_edges("validate_template", nodes.route_after_validation)  # gate 1
    g.add_edge("gap_report", END)
    g.add_edge("draft_stories", "write_stories")
    g.add_edge("write_stories", "invest_check")
    g.add_conditional_edges("invest_check", nodes.route_after_invest)  # INVEST loop
    g.add_edge("rank_and_deps", "estimate")
    g.add_conditional_edges("estimate", nodes.route_after_estimate)  # split loop
    g.add_edge("split_large", "rank_and_deps")
    g.add_edge("scrum_master", "human_approval")
    g.add_conditional_edges("human_approval", nodes.route_after_approval)  # gate 2
    g.add_edge("export", END)

    # human_approval uses interrupt(), which needs a checkpointer
    return g.compile(checkpointer=checkpointer or MemorySaver())
