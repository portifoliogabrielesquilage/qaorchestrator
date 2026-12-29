"""Grafo LangGraph do workflow de QA, independente do provedor de LLM."""

from typing import TYPE_CHECKING, NotRequired, TypedDict

from langgraph.graph import END, StateGraph

if TYPE_CHECKING:
    from app.orchestration.orchestrator import QAOrchestrator


STATE_NODES = (
    "created",
    "inspecting",
    "analyzing_context",
    "awaiting_approval",
    "executing",
    "evaluating_gate",
)


class QAOrchestrationState(TypedDict):
    run_id: str
    request_id: str
    current_state: NotRequired[str]
    halted: NotRequired[bool]


def build_qa_graph(orchestrator: "QAOrchestrator"):
    """Compila o grafo; os checkpoints continuam sendo transições SQLite."""

    def dispatch(state: QAOrchestrationState) -> dict[str, str]:
        return {"current_state": orchestrator.get(state["run_id"])["state"]}

    def route_dispatch(state: QAOrchestrationState) -> str:
        current = state.get("current_state", "")
        return current if current in STATE_NODES else END

    async def handle_state(state: QAOrchestrationState, name: str) -> dict[str, bool]:
        run = orchestrator.get(state["run_id"])
        if run["state"] != name:
            return {"halted": False}
        orchestrator._emit_progress(name, f"Executando etapa '{name}'.")
        handler = getattr(orchestrator, f"_step_{name}")
        return {"halted": not await handler(run, state["request_id"])}

    def make_node(name: str):
        async def node(state: QAOrchestrationState) -> dict[str, bool]:
            return await handle_state(state, name)
        return node

    def route_next(state: QAOrchestrationState) -> str:
        if state.get("halted"):
            return END
        current = orchestrator.get(state["run_id"])["state"]
        return current if current in STATE_NODES else END

    graph = StateGraph(QAOrchestrationState)
    graph.add_node("dispatch", dispatch)
    for name in STATE_NODES:
        graph.add_node(name, make_node(name))
    graph.set_entry_point("dispatch")
    destinations = {name: name for name in STATE_NODES} | {END: END}
    graph.add_conditional_edges("dispatch", route_dispatch, destinations)
    for name in STATE_NODES:
        graph.add_conditional_edges(name, route_next, destinations)
    return graph.compile()
