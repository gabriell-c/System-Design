"""P1 — Shareable read-only graph links via share_token (IDOR-safe, R10).

create/revoke passam por `get_graph_or_404(write=True)`: terceiro usuário
recebe 404 pt-BR (nunca 200), sem vazar a existência do grafo. O GET
público por token leva rate limiter IP próprio (`rate_limit_share`,
30 req/60s — bucket `share:{ip}` em app/rate_limit.py).

O 500 de "payload do grafo corrompido" é erro de DADO DO USUÁRIO (JSON
inválido no banco), não defeito do servidor — 500 é correto e monitorado
via log estruturado (`logger.error` com o id do grafo).
"""

from __future__ import annotations

import json
import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.graph import Graph
from app.models.user import User
from app.rate_limit import rate_limit_share
from app.routes._graph_helpers import get_graph_or_404
from app.routes.auth import get_current_user

logger = logging.getLogger("archia.share")

router = APIRouter(prefix="/api/v1/share", tags=["share"])


class ShareCreateOut(BaseModel):
    share_token: str
    share_url: str
    read_only: bool = True


class ShareGraphOut(BaseModel):
    id: str
    name: str
    context: str = ""
    nodes: list
    edges: list
    read_only: bool = True


@router.post("/graphs/{graph_id}", response_model=ShareCreateOut)
def create_graph_share(
    graph_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ShareCreateOut:
    """R10 — só quem edita o grafo (dono/ACL/senior) emite link; terceiro → 404."""
    graph = get_graph_or_404(db, current_user, graph_id, write=True)
    token = getattr(graph, "share_token", None)
    if not token:
        token = secrets.token_urlsafe(24)
        graph.share_token = token
        db.commit()
        db.refresh(graph)
    return ShareCreateOut(
        share_token=token,
        share_url=f"/share/{token}",
        read_only=True,
    )


@router.delete("/graphs/{graph_id}", status_code=204, response_class=Response)
def revoke_graph_share(
    graph_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    """R10 — só quem edita o grafo revoga o link; terceiro → 404. Idempotente:
    revogar com token já None mantém None (204)."""
    graph = get_graph_or_404(db, current_user, graph_id, write=True)
    graph.share_token = None
    db.commit()
    return Response(status_code=204)


@router.get("/{token}", response_model=ShareGraphOut)
def get_shared_graph(
    token: str,
    request: Request,
    db: Session = Depends(get_db),
) -> ShareGraphOut:
    """Rota pública (sem auth) — por isso leva o limiter IP `rate_limit_share`
    (30 req/60s; 429 já traz `Retry-After` do `_rate_limit` compartilhado)."""
    rate_limit_share(request)
    if not token or len(token) < 8:
        raise HTTPException(status_code=400, detail="Token inválido")
    graph = db.query(Graph).filter(Graph.share_token == token).first()
    if not graph:
        raise HTTPException(status_code=404, detail="Grafo compartilhado não encontrado")
    try:
        nodes = json.loads(graph.nodes_json or "[]")
        edges = json.loads(graph.edges_json or "[]")
    except json.JSONDecodeError as exc:
        # R10 — corrompimento de DADO DO USUÁRIO no banco, não bug do servidor:
        # 500 é o status correto e fica monitorado por este log estruturado.
        logger.error(
            "Payload do grafo está corrompido (JSON inválido no banco)",
            extra={"graph_id": graph.id, "share_token_len": len(token)},
        )
        raise HTTPException(
            status_code=500,
            detail="Payload do grafo está corrompido — reporte ao dono do projeto",
        ) from exc
    return ShareGraphOut(
        id=graph.id,
        name=graph.name,
        context=graph.context_text or "",
        nodes=nodes if isinstance(nodes, list) else [],
        edges=edges if isinstance(edges, list) else [],
        read_only=True,
    )
