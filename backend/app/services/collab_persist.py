"""Persistência do estado das salas de colaboração em tempo real (R1/R7 do plano).

As salas P2 mantêm um cache efêmero por grafo (``ws._room_state``); este
módulo é quem devolve esse cache para o banco — a fonte de verdade:

- ``schedule``: debounce de 2s por grafo — a cada state-update aceito o
  timer do grafo é RESETADO; o timer dispara (2s sem push novo) e escreve.
- ``flush``: escrita imediata, obrigatória quando a sala esvazia (último
  peer sai → flush ANTES de descartar o cache efêmero).

Regras:
- só os campos presentes no cache são gravados (chaves
  nodes/edges/excalidraw_elements/name/context/nfr/analysis → colunas
  nodes_json/edges_json/excalidraw_elements_json/name/context_text/nfr_json/
  analysis_json). Campo ausente no cache NUNCA zera o banco; cache vazio
  → no-op (nem commit, nem auditoria).
- cada escrita usa ``SessionLocal()`` dedicado (a sessão da sala não
  atravessa sessões REST), commita e atualiza ``updated_at`` explicitamente.
- cada escrita bem-sucedida grava um ``AuditEntry`` (action "collab-persist")
  na mesma tabela do middleware de auditoria, com ``user_email`` resolvido do
  actor na sessão atual (F4); sentinel ``user-{id}`` quando o e-mail não está
  no banco (usuário removido ou id numérico órfão) e ``unknown`` sem actor.

Guarda de flush stale (F2): ``schedule``/``flush`` recebem ``cache_ts`` (wall
UTC do último state-update aceito). Só persiste se o cache for mais novo que a
linha — se ``Graph.updated_at > cache_ts`` o save REST mais novo venceu e a
escrita é pulada (log ``collab_persist_skip_stale``), fim do
flush-que-reverte-save-REST.

O bypass de etag (colaboração escrevendo na linha do grafo fora da rota
REST) é aceito: o 409 do auto-save concorrente dos peers se resolve via o
LWW existente — ``web/src/hooks/useAutoSave.ts`` (``recoverFromConflict``)
re-carrega e converge.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func

from app.database import SessionLocal, sqlite_write_guard
from app.models.graph import AuditEntry, Graph, new_uuid
from app.models.user import User

logger = logging.getLogger("archia.collab_persist")

# 2s sem novo state-update → escreve no banco (debounce por grafo).
COLLAB_PERSIST_DEBOUNCE_S = 2.0

# chave do cache state-update → coluna de Graph (text = valor bruto; json = dumps).
_CACHE_TO_COLUMN: dict[str, str] = {
    "nodes": "nodes_json",
    "edges": "edges_json",
    "excalidraw_elements": "excalidraw_elements_json",
    "name": "name",
    "context": "context_text",
    "nfr": "nfr_json",
    "analysis": "analysis_json",
}
_TEXT_CACHE_KEYS = frozenset({"name", "context"})
COLLAB_PERSIST_AUDIT_ACTION = "collab-persist"

# graph_id → (cache, actor, cache_ts) aguardando escrita de debounce
_pending: dict[str, tuple[dict[str, Any], str, float]] = {}
# graph_id → handle do timer de debounce
_timers: dict[str, asyncio.TimerHandle] = {}
# R5 — referências fortes das writes em voo (fim do GC de task a meio-fio)
_task_refs: set[asyncio.Task] = set()


def _persist_fields(graph: Graph, cache: dict[str, Any]) -> list[str]:
    """Grava no objeto somente os campos presentes no cache. Retorna as chaves escritas."""
    written: list[str] = []
    for key, value in cache.items():
        column = _CACHE_TO_COLUMN.get(key)
        if column is None:
            # Chave fora do contrato P2: não gravar (log em vez de inventar coluna).
            logger.warning("collab_persist_unknown_key graph=%s key=%s", graph.id, key)
            continue
        if key in _TEXT_CACHE_KEYS:
            setattr(graph, column, value)
        else:
            setattr(graph, column, json.dumps(value, ensure_ascii=False))
        written.append(key)
    return written


def _to_utc_epoch(dt: datetime | None) -> float | None:
    """Converte ``Graph.updated_at`` em epoch UTC (F2, timezone-safe).

    O modelo declara ``DateTime(timezone=True)`` mas o SQLite não armazena
    fuso: tanto ``func.now()`` (UTC naive) quanto ``datetime.now(UTC)``
    (aware, escrito pelas rotas REST) voltam do banco como naive-UTC.
    Datetime naive é tratado como UTC; aware, convertido. None → None."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _persist_now(graph_id: str, cache: dict[str, Any], actor_user_id: str, cache_ts: float) -> None:
    """Escreve os campos presentes do cache na linha Graph + auditoria (R7/F4).

    Cache vazio (ou só chaves desconhecidas) → no-op: nunca se grava vazio
    sobre o banco nem se audita escrita inexistente.

    F2 — flush stale: se ``Graph.updated_at`` (normalizado p/ UTC) for MAIS
    novo que ``cache_ts`` (o save REST venceu), pula a escrita — log
    ``collab_persist_skip_stale`` e sem auditoria/bump de updated_at.

    F4 — actor: resolve o e-mail do empurrador na sessão atual; sentinel
    ``user-{id}`` quando o e-mail não está no banco e ``unknown`` sem actor.
    """
    if not cache:
        return
    db = SessionLocal()
    try:
        graph = db.get(Graph, graph_id)
        if graph is None:
            # Sala viva referenciando grafo removido: drop já cascatou; nada a fazer.
            logger.warning("collab_persist_graph_missing graph=%s", graph_id)
            return
        row_epoch = _to_utc_epoch(graph.updated_at)
        if row_epoch is not None and row_epoch > cache_ts:
            # F2 — save REST mais novo que o cache da sala: persistir reverteria
            # o banco. O LWW do auto-save (recoverFromConflict) converge.
            logger.info(
                "collab_persist_skip_stale graph=%s row_ts=%.3f cache_ts=%.3f",
                graph_id, row_epoch, cache_ts,
            )
            return
        written = _persist_fields(graph, cache)
        if not written:
            return
        graph.updated_at = func.now()
        # F4 — e-mail real do actor (PK só vira sentinel quando não há e-mail).
        actor = None
        if actor_user_id and actor_user_id.isdigit():
            actor = db.get(User, int(actor_user_id))
        user_email = (actor.email if actor else None) or (
            f"user-{actor_user_id}" if actor_user_id else "unknown"
        )
        db.add(
            AuditEntry(
                id=new_uuid(),
                graph_id=graph_id,
                user_email=user_email,
                action=COLLAB_PERSIST_AUDIT_ACTION,
                entity_type="graph",
                entity_id=graph_id,
                new_state=json.dumps(written, ensure_ascii=False),
            )
        )
        # SQLite (StaticPool) serializa a write com as rotas REST — mesmo padrão do repo.
        with sqlite_write_guard():
            db.commit()
    except Exception:
        # Falha de persistência não pode derrubar a sala: o estado converge no
        # próximo flush/save REST (LWW). Log completo e rollback explícito.
        logger.exception("collab_persist_failed graph=%s", graph_id)
        db.rollback()
    finally:
        db.close()


def schedule(graph_id: str, cache: dict[str, Any], actor_user_id: str, cache_ts: float) -> None:
    """Agenda a escrita de debounce (2s por grafo; nova chamada reseta o timer).

    Chamado pela rota ws em cada state-update aceito, com o cache da sala, o
    id do pusher e ``cache_ts`` (wall-UTC do aceite). Só persiste se o cache
    for mais novo que a linha do banco (F2 — fim do flush-que-reverte-
    save-REST): a guarda roda no ``_persist_now``. Sem event loop
    (contexto síncrono) a escrita é imediata.
    """
    handle = _timers.pop(graph_id, None)
    if handle is not None:
        handle.cancel()
    _pending[graph_id] = (cache, actor_user_id, cache_ts)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # Sem loop (ex.: chamada síncrona em teste): sem debounce, escreve já.
        _pending.pop(graph_id, None)
        _persist_now(graph_id, cache, actor_user_id, cache_ts)
        return
    _timers[graph_id] = loop.call_later(COLLAB_PERSIST_DEBOUNCE_S, _on_timer_fire, graph_id)


def _on_timer_fire(graph_id: str) -> None:
    """Debounce expirou: roda a write em thread (trabalho síncrono de DB)
    com referência forte (R5); flush já limpo → no-op."""
    _timers.pop(graph_id, None)
    entry = _pending.get(graph_id)
    if entry is None:
        return
    cache, actor, cache_ts = entry
    task = asyncio.get_running_loop().create_task(
        asyncio.to_thread(_persist_now, graph_id, cache, actor, cache_ts)
    )
    _task_refs.add(task)
    task.add_done_callback(_task_refs.discard)


def flush(graph_id: str, cache: dict[str, Any], actor_user_id: str, cache_ts: float) -> None:
    """Escrita imediata (flush obrigatório quando a sala esvazia).

    Limpa timer/debounce pendentes do grafo (evita write dupla) e escreve,
    sujeito à guarda F2 (só persiste se o cache for mais novo que a linha —
    um save REST mais novo não é reverter). ``cache_ts`` é o wall-UTC do
    último state-update aceito. Função síncrona: a rota ws chama via
    ``asyncio.to_thread`` para não bloquear o event loop.
    """
    handle = _timers.pop(graph_id, None)
    if handle is not None:
        handle.cancel()
    _pending.pop(graph_id, None)
    _persist_now(graph_id, cache, actor_user_id, cache_ts)
