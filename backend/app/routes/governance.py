"""Governança & compliance — 8 rotas do módulo (tag "governance").

R2 (IDOR-safe): TODAS as rotas fazem o check de ownership ANTES de qualquer
trabalho — project routes (`consistency`, `policy`, `raci`, `adrs` GET/POST)
via `get_project_or_404` (POST adrs `write=True`); `graph_slo`/
`graph_benchmark` via `get_graph_or_404` (benchmark `write=True` — roda
workload). Alheio é 404 ("Projeto/Grafo não encontrado" em pt-BR), nunca
200 nem 403 (não vazar existência).

R3 (rate limit): `rate_limit_governance` (30 req/60s por IP+usuário, bucket
`governance:`) em todas as 8 rotas — policy/consistência escaneiam todos
os grafos do projeto e benchmark roda workload. 429 → `Retry-After`.

R13 (wire adrs): `POST /projects/{id}/adrs` body `{adrs: AdrIn[]}`
validado (id ≤64, key ≤64 opcional, title ≤200, status ≤40 default
"proposto", context/decision ≤2000, consequences list[str] ≤20 itens
×500; máx. 50 ADRs/requisição) → `{count, ids}` (slugs, upsert por
key/id via adr_store — FIM da escrita em filesystem).
`GET /projects/{id}/adrs` → `{adrs, count}` ("o que subiu, desce": o id
subtido volta). O endpoint antigo de export de ADRs foi REMOVIDO.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User
from app.rate_limit import rate_limit_governance, user_rate_limit_key
from app.routes._graph_helpers import (
    _nfr_out,
    _parse_json_list,
    get_graph_or_404,
    get_project_or_404,
)
from app.routes.auth import get_current_user
from app.schemas.graph import ProjectNfr
from app.services.adr_store import list_project_adrs, save_project_adrs
from app.services.benchmark import run_graph_benchmark
from app.services.diagram_consistency import analyze_project_consistency
from app.services.governance import build_raci_matrix
from app.services.policy import evaluate_policies
from app.services.slo import compute_service_slos, error_budget_burn_rate

router = APIRouter(prefix="/api/v1", tags=["governance"])

# Limites do wire R13 (constantes nomeadas, sem magic numbers).
ADR_MAX_PER_REQUEST = 50
ADR_CONSEQUENCE_MAX_ITEMS = 20
ADR_CONSEQUENCE_MAX_LEN = 500


class AdrIn(BaseModel):
    """Um ADR submetido (R13). `key` opcional: slug estável do ADR —
    re-salvar com a mesma `key` atualiza o registro, não duplica."""

    id: str = Field(default="", max_length=64)
    key: str | None = Field(default=None, max_length=64)
    title: str = Field(default="", max_length=200)
    status: str = Field(default="proposto", max_length=40)
    context: str = Field(default="", max_length=2000)
    decision: str = Field(default="", max_length=2000)
    consequences: list[str] = Field(default_factory=list, max_length=ADR_CONSEQUENCE_MAX_ITEMS)

    @model_validator(mode="after")
    def _check_consequence_lengths(self) -> AdrIn:
        # Per-item ≤500 (o Field(max_length) acima só limita o NÚMERO de itens).
        for item in self.consequences:
            if len(item) > ADR_CONSEQUENCE_MAX_LEN:
                raise ValueError(
                    f"consequences: item com mais de {ADR_CONSEQUENCE_MAX_LEN} caracteres"
                )
        return self


class AdrBatchIn(BaseModel):
    """Body de POST /projects/{id}/adrs: `{adrs: AdrIn[]}` (R13)."""

    adrs: list[AdrIn] = Field(default_factory=list)


def _normalized_adr_items(payload: AdrBatchIn) -> list[dict]:
    """Upsert por key (nota do web agent): o slug deriva de `key` quando
    presente — `effective = {**item, "id": item.key or item.id}`. Os valores
    submetidos originais persistem via coluna `adr_id` do store."""
    items: list[dict] = []
    for adr in payload.adrs:
        item = adr.model_dump()
        items.append({**item, "id": item.get("key") or item.get("id") or ""})
    return items


@router.get("/projects/{project_id}/consistency")
def project_consistency(
    project_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Consistência entre diagramas do projeto (P0.1.6) — IDOR-safe + limiter."""
    rate_limit_governance(request, user_rate_limit_key(current_user))
    project = get_project_or_404(db, current_user, project_id)
    payload = [
        {
            "id": g.id,
            "name": g.name,
            "diagram_kind": getattr(g, "diagram_kind", None),
            "nodes": _parse_json_list(g.nodes_json),
        }
        for g in project.diagrams
    ]
    return analyze_project_consistency(payload)


@router.get("/projects/{project_id}/policy")
def project_policy(
    project_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Policy engine por grafo do projeto — findings com graph_id/graph_name
    (o front clica no nó) + nfr do próprio grafo."""
    rate_limit_governance(request, user_rate_limit_key(current_user))
    project = get_project_or_404(db, current_user, project_id)
    all_findings: list[dict] = []
    for g in project.diagrams:
        nodes = _parse_json_list(g.nodes_json)
        edges = _parse_json_list(g.edges_json)
        nfr = _nfr_out(g)
        for f in evaluate_policies(nodes, edges, nfr.model_dump() if nfr else None):
            f["graph_id"] = g.id
            f["graph_name"] = g.name
            all_findings.append(f)
    return {"ok": len(all_findings) == 0, "findings": all_findings}


@router.get("/projects/{project_id}/raci")
def project_raci(
    project_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Matriz RACI agregada de TODOS os grafos do projeto (R6) — projeto
    vazio cai no fallback de `build_raci_matrix([])`."""
    rate_limit_governance(request, user_rate_limit_key(current_user))
    project = get_project_or_404(db, current_user, project_id)
    payload = [
        {
            "graph_id": g.id,
            "graph_name": g.name,
            "owner_team": getattr(g, "owner_team", None),
            "nodes": _parse_json_list(g.nodes_json),
            "raci_teams": (_nfr_out(g) or ProjectNfr()).raci_teams,
        }
        for g in project.diagrams
    ]
    return build_raci_matrix(payload)


@router.get("/projects/{project_id}/adrs")
def project_adrs(
    project_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """ADRs persistidos no banco do projeto (R1): `{adrs, count}` — o que
    subiu, desce (id submetido volta)."""
    rate_limit_governance(request, user_rate_limit_key(current_user))
    get_project_or_404(db, current_user, project_id)
    adrs = list_project_adrs(db, project_id)
    return {"adrs": adrs, "count": len(adrs)}


@router.post("/projects/{project_id}/adrs")
def save_project_adrs_route(
    project_id: str,
    payload: AdrBatchIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Salva/atualiza ADRs no projeto (R13, upsert por key). `{count, ids}`
    com os slugs — NENHUM caminho de filesystem na resposta."""
    rate_limit_governance(request, user_rate_limit_key(current_user))
    get_project_or_404(db, current_user, project_id, write=True)
    if not payload.adrs:
        raise HTTPException(status_code=400, detail="Nenhum ADR informado")
    if len(payload.adrs) > ADR_MAX_PER_REQUEST:
        raise HTTPException(
            status_code=422,
            detail=f"máx. {ADR_MAX_PER_REQUEST} ADRs por requisição",
        )
    slugs = save_project_adrs(db, project_id, _normalized_adr_items(payload))
    return {"count": len(slugs), "ids": slugs}


@router.get("/graphs/{graph_id}/slo")
def graph_slo(
    graph_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """SLI/SLO por serviço + error budget burn rate do grafo — IDOR-safe."""
    rate_limit_governance(request, user_rate_limit_key(current_user))
    graph = get_graph_or_404(db, current_user, graph_id)
    nodes = _parse_json_list(graph.nodes_json)
    nfr = _nfr_out(graph)
    nfr_dict = nfr.model_dump() if nfr else {}
    return {
        "services": compute_service_slos(nodes, nfr_dict),
        "error_budget": error_budget_burn_rate(nfr_dict),
    }


@router.post("/graphs/{graph_id}/benchmark")
def graph_benchmark(
    graph_id: str,
    request: Request,
    db: Session = Depends(get_db),
    target_nodes: int = 500,
    current_user: User = Depends(get_current_user),
) -> dict:
    """Benchmark de performance (P2.1) — `target_nodes` clamp 50..2000."""
    rate_limit_governance(request, user_rate_limit_key(current_user))
    graph = get_graph_or_404(db, current_user, graph_id, write=True)
    nodes = _parse_json_list(graph.nodes_json)
    edges = _parse_json_list(graph.edges_json)
    return run_graph_benchmark(nodes, edges, target_nodes=min(max(target_nodes, 50), 2000))
