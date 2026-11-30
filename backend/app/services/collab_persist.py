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
- cada escrita bem-sucedida grava um ``AuditEntry`` (action "collab-persist",
  actor = último empurrador, R7) na mesma tabela do middleware de auditoria.

O bypass de etag (colaboração escrevendo na linha do grafo fora da rota
REST) é aceito: o 409 do auto-save concorrente dos peers se resolve via o
LWW existente — ``web/src/hooks/useAutoSave.ts`` (``recoverFromConflict``)
re-carrega e converge.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from sqlalchemy import func

from app.database import SessionLocal, sqlite_write_guard
from app.models.graph import AuditEntry, Graph, new_uuid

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

# graph_id → (cache, actor) aguardando escrita de debounce
_pending: dict[str, tuple[dict[str, Any], str]] = {}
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


def _persist_now(graph_id: str, cache: dict[str, Any], actor_user_id: str) -> None:
    """Escreve os campos presentes do cache na linha Graph + auditoria (R7).

    Cache vazio (ou só chaves desconhecidas) → no-op: nunca se grava vazio
    sobre o banco nem se audita escrita inexistente.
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
        written = _persist_fields(graph, cache)
        if not written:
            return
        graph.updated_at = func.now()
        db.add(
            AuditEntry(
                id=new_uuid(),
                graph_id=graph_id,
                user_email=actor_user_id or "unknown",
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


def schedule(graph_id: str, cache: dict[str, Any], actor_user_id: str) -> None:
    """Agenda a escrita de debounce (2s por grafo; nova chamada reseta o timer).

    Chamado pela rota ws em cada state-update aceito, com o cache da sala e o
    id do pusher. Sem event loop (contexto síncrono) a escrita é imediata.
    """
    handle = _timers.pop(graph_id, None)
    if handle is not None:
        handle.cancel()
    _pending[graph_id] = (cache, actor_user_id)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # Sem loop (ex.: chamada síncrona em teste): sem debounce, escreve já.
        _pending.pop(graph_id, None)
        _persist_now(graph_id, cache, actor_user_id)
        return
    _timers[graph_id] = loop.call_later(COLLAB_PERSIST_DEBOUNCE_S, _on_timer_fire, graph_id)


def _on_timer_fire(graph_id: str) -> None:
    """Debounce expirou: roda a write em thread (trabalho síncrono de DB)
    com referência forte (R5); flush já limpo → no-op."""
    _timers.pop(graph_id, None)
    entry = _pending.get(graph_id)
    if entry is None:
        return
    cache, actor = entry
    task = asyncio.get_running_loop().create_task(
        asyncio.to_thread(_persist_now, graph_id, cache, actor)
    )
    _task_refs.add(task)
    task.add_done_callback(_task_refs.discard)


def flush(graph_id: str, cache: dict[str, Any], actor_user_id: str) -> None:
    """Escrita imediata (flush obrigatório quando a sala esvazia).

    Limpa timer/debounce pendentes do grafo (evita write dupla) e escreve.
    Função síncrona: a rota ws chama via ``asyncio.to_thread`` para não
    bloquear o event loop.
    """
    handle = _timers.pop(graph_id, None)
    if handle is not None:
        handle.cancel()
    _pending.pop(graph_id, None)
    _persist_now(graph_id, cache, actor_user_id)
