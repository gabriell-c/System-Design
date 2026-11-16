"""P0.4.1 / P0.4.3 — Matriz RACI agregada dos grafos do projeto.

`build_raci_matrix(graphs)` é pura sobre os grafos: `graphs` é uma lista de
dicts `{graph_id, graph_name, owner_team, nodes, raci_teams}` (todas as
chaves opcionais / None-safe). Accountable e responsible vêm de
`owner_team ∪ raci_teams` (o primeiro não vazio = accountable; responsible
é o MESMO time — não há mais sufixos `-dev`/`-oncall` inventados).
As células Consulted/Informed usam constantes nomeadas: defaults quando
times não configurados.
"""

from __future__ import annotations

from typing import Any

DEFAULT_ROLES: tuple[str, ...] = ("Accountable", "Responsible", "Consulted", "Informed")

# Defaults quando times não configurados.
DEFAULT_RACI_ACCOUNTABLE = "platform-team"
DEFAULT_RACI_CONSULTED = "security-team"
DEFAULT_RACI_INFORMED = "product"

# Zonas de infra: células "infra-flavored", também via constantes nomeadas.
ZONE_RACI_ZONE_KINDS = {"vpc", "region", "security_boundary"}
DEFAULT_RACI_ZONE_ACCOUNTABLE = "infra-lead"
DEFAULT_RACI_ZONE_CONSULTED = "network-team"
DEFAULT_RACI_ZONE_INFORMED = "all-squads"

# Zonas de layout não viram linha de componente.
LAYOUT_NODE_KINDS = {"zone", "swimlane", "note", "cidr", "tenant_boundary"}

MAX_RACI_ROWS = 40
ZONE_COMPONENT_PREFIX = "Zona · "
MULTI_GRAPH_SEPARATOR = " · "
FALLBACK_COMPONENT = "Pacote de arquitetura"
DEFAULT_COMPONENT_LABEL = "Component"


def build_raci_matrix(graphs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Matriz RACI agregada de um projeto (um conjunto de linhas por grafo).

    Com mais de 1 grafo, o componente ganha o prefixo
    `"{graph_name} · {label}"`; TODAS as linhas carregam `graph_id` /
    `graph_name`. Teto de {MAX_RACI_ROWS} linhas; projeto vazio → linha
    fallback "{FALLBACK_COMPONENT}".
    """
    graphs = list(graphs or [])
    rows: list[dict[str, Any]] = []
    for graph in graphs:
        if not isinstance(graph, dict):
            continue
        rows.extend(_rows_for_graph(graph, multi_graph=len(graphs) > 1))
    if not rows:
        first = graphs[0] if graphs and isinstance(graphs[0], dict) else None
        rows.append(
            _fallback_row(
                (first or {}).get("graph_id"),
                (first or {}).get("graph_name"),
            )
        )
    return {"roles": list(DEFAULT_ROLES), "rows": rows[:MAX_RACI_ROWS]}


def _first_team(graph: dict[str, Any]) -> str:
    """`owner_team ∪ raci_teams`: o primeiro não vazio; senão o default nomeado."""
    candidates: list[Any] = [graph.get("owner_team")]
    teams = graph.get("raci_teams")
    if isinstance(teams, (list, tuple)):
        candidates.extend(teams)
    for team in candidates:
        value = str(team or "").strip()
        if value:
            return value
    return DEFAULT_RACI_ACCOUNTABLE


def _team_row(component: str, team: str, graph_id: Any, graph_name: Any) -> dict[str, Any]:
    return {
        "component": component,
        "accountable": team,
        "responsible": team,  # mesmo time — fim dos sufixos -dev/-oncall
        "consulted": DEFAULT_RACI_CONSULTED,
        "informed": DEFAULT_RACI_INFORMED,
        "graph_id": graph_id,
        "graph_name": graph_name,
    }


def _zone_row(component: str, graph_id: Any, graph_name: Any) -> dict[str, Any]:
    return {
        "component": ZONE_COMPONENT_PREFIX + component,
        "accountable": DEFAULT_RACI_ZONE_ACCOUNTABLE,
        "responsible": DEFAULT_RACI_ZONE_ACCOUNTABLE,
        "consulted": DEFAULT_RACI_ZONE_CONSULTED,
        "informed": DEFAULT_RACI_ZONE_INFORMED,
        "graph_id": graph_id,
        "graph_name": graph_name,
    }


def _fallback_row(graph_id: Any, graph_name: Any) -> dict[str, Any]:
    return _team_row(FALLBACK_COMPONENT, DEFAULT_RACI_ACCOUNTABLE, graph_id, graph_name)


def _rows_for_graph(graph: dict[str, Any], multi_graph: bool) -> list[dict[str, Any]]:
    raw_nodes = graph.get("nodes")
    nodes = raw_nodes if isinstance(raw_nodes, list) else []
    team = _first_team(graph)
    graph_id = graph.get("graph_id")
    graph_name = graph.get("graph_name")
    out: list[dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        kind = data.get("kind")
        label = str(data.get("label") or node.get("id") or DEFAULT_COMPONENT_LABEL)
        name = str(graph_name or "").strip()
        component = f"{name}{MULTI_GRAPH_SEPARATOR}{label}" if multi_graph and name else label
        if kind == "block":
            out.append(_team_row(component, team, graph_id, graph_name))
        elif kind == "zone" and data.get("zoneKind") in ZONE_RACI_ZONE_KINDS:
            out.append(_zone_row(component, graph_id, graph_name))
        elif kind not in LAYOUT_NODE_KINDS and data.get("catalogId"):
            out.append(_team_row(component, team, graph_id, graph_name))
    return out
