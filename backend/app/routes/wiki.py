"""R6 — Rota própria de wiki viva + IaC (tag "wiki").

GET `/graphs/{id}/doc` (MESMO caminho, movida de `routes/resilience.py` — o
PATH API é invariante para o front): Markdown GFM-saf com NFR rico,
owner_team, comentários abertos e nota de PII (R1–R5 do plan "Doc viva +
IaC").
GET `/graphs/{id}/iac?format=tf|cdk`: scaffold IaC honesto (R7) — `files`
em TEXT (HCL/TS), `unmapped` explícito, `notes` e `warning` pt-BR.

Ownership (IDOR-safe): as duas rotas passam por `get_graph_or_404` ANTES
de qualquer trabalho; `rate_limit_X` precede (mesma ordem de threat.py).
`format` fora de `IAC_FORMATS` → 422 pt-BR por validação manual — um
`Literal` do Pydantic responderia 422 em inglês e o app não tem handler
global de i18n de validação.

S3 (documentado, sem mudança de código): os autores de comentários na
live doc aparecem apenas como o local-part do e-mail (pré-@, ex.:
`ana` em `ana@archia.test`); viewers read-only veem esses nomes na
seção "Comentários abertos" — limitação conhecida e aceita.

Rate limit (R6): `rate_limit_wiki` (60/60s, bucket `wiki:`) para /doc e
`rate_limit_iac` (30/60s, bucket `iac:`) para /iac — buckets próprios:
exaurir a wiki não trava resiliência (30/60s no bucket `resilience:`) e
vice-versa.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.graph import Comment
from app.models.user import User
from app.rate_limit import rate_limit_iac, rate_limit_wiki, user_rate_limit_key
from app.routes._graph_helpers import _nfr_out, _parse_json_list, get_graph_or_404
from app.routes.auth import get_current_user
from app.schemas.simulation import LiveDocOut
from app.services.iac_generator import IAC_FORMATS, generate_iac
from app.services.live_doc import build_live_doc

router = APIRouter(prefix="/api/v1", tags=["wiki"])

# R4: teto da seção "Comentários abertos" do doc (ordem criada).
OPEN_COMMENT_LIMIT = 50


class IacUnmappedOut(BaseModel):
    """Item de `unmapped` em GET /graphs/{id}/iac (contrato R10)."""

    catalog_id: str
    label: str


class IacOut(BaseModel):
    """GET /graphs/{id}/iac?format=tf|cdk (contrato R10 — espelho TS `IacResult`).

    `files` é filename → HCL/TS em TEXT (R7a: fim do dict-falso)."""

    format: str
    files: dict[str, str]
    unmapped: list[IacUnmappedOut]
    notes: list[str]
    warning: str


def _open_comment_dicts(db: Session, graph_id: str) -> list[dict[str, Any]]:
    """Comentários ABERTOS do grafo (limit 50, ordem criada) → dicts prontos
    para `build_live_doc` (o service não toca em DB — R4). `resolved` vai
    junto (sempre False aqui; o service filtra de novo, defesa em profundidade)."""
    rows = (
        db.execute(
            select(Comment)
            .where(Comment.graph_id == graph_id, Comment.resolved.is_(False))
            .order_by(Comment.created_at)
            .limit(OPEN_COMMENT_LIMIT)
        )
        .scalars()
        .all()
    )
    return [
        {
            "author": comment.author,
            "text": comment.text,
            "created_at": comment.created_at.isoformat() if comment.created_at else "",
            "resolved": bool(comment.resolved),
        }
        for comment in rows
    ]


@router.get("/graphs/{graph_id}/doc", response_model=LiveDocOut)
def live_doc_graph(
    graph_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> LiveDocOut:
    """GET /graphs/{id}/doc (movida de resilience.py — R6, PATH invariante)."""
    rate_limit_wiki(request, user_rate_limit_key(current_user))
    graph = get_graph_or_404(db, current_user, graph_id)
    nodes, edges = _parse_json_list(graph.nodes_json), _parse_json_list(graph.edges_json)
    nfr = _nfr_out(graph)
    return build_live_doc(
        graph.name,
        nodes,
        edges,
        context=graph.context_text or "",
        nfr=nfr.model_dump() if nfr is not None else {},
        owner_team=graph.owner_team,
        open_comments=_open_comment_dicts(db, graph.id),
    )


@router.get("/graphs/{graph_id}/iac", response_model=IacOut)
def iac_graph(
    graph_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    format: str = "tf",
) -> IacOut:
    """GET /graphs/{id}/iac?format=tf|cdk — scaffold IaC (R7)."""
    rate_limit_iac(request, user_rate_limit_key(current_user))
    graph = get_graph_or_404(db, current_user, graph_id)
    if format not in IAC_FORMATS:
        raise HTTPException(status_code=422, detail=f"'format' deve ser 'tf' ou 'cdk' (recebido: '{format}')")
    nodes, edges = _parse_json_list(graph.nodes_json), _parse_json_list(graph.edges_json)
    return generate_iac(nodes, edges, format)
