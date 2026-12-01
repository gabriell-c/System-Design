"""Sala WebSocket de colaboração (contrato P2 plain-JSON) + rota legado de comentários.

P3.3.1 — o cliente de referência é `web/src/lib/collab.ts` (pacote P2, SEM Yjs).
Dois endpoints compartilham as mesmas salas por grafo (`_rooms`):

`/api/v1/ws/collab` — contrato P2:
- autenticação por cookie de sessão (`archia_session`, cookies de mesma origem
  viajam sozinhos no WebSocket); query param `?token=` Bearer é aceito para
  clientes de API/testes.
- o cliente manda `hello {type, graph_id}` SEM identidade declarada (P1.1
  anti-spoofing): a presença é 100% injetada pelo servidor
  (`user_id`/`user_name` do token autenticado).
- server → client: `hello-ack`, `snapshot` (ao entrar: estado da sala ou do DB),
  `state-update` (bridge dos pares), `presence`/`presence-update`, `ping`
  (heartbeat R4 — o cliente responde `pong`) e `state-dropped` (R2 — push
  descartado por tamanho ou rate limit, throttled 1/5s por socket).
- close codes (P2): 4001 = auth falhou; 4003 = sem acesso ao grafo / sala
  cheia / hello inválido. 4001/4003 são "permanentes" para o cliente (sem
  loop de reconexão); qualquer outro close ele trata como transitório.
  O sweeper de heartbeat fecha socket sem pong com 1000 (transitório:
  cliente reconecta).
- limites (P1.1): 20 peers por sala; mensagem > 64KB é DESCARTADA (log) sem
  fechar a conexão — o push coalescido do P2 carrega o estado completo do
  grafo, que pode legítima exceder 64KB em grafos grandes; fechar com 1009
  viraria loop de reconexão (1009 é "transitório" para o cliente P2).
  Quando um push é descartado (tamanho OU rate limit, R3), o server avisa o
  REMETENTE com `{"type": "state-dropped", "bytes": N}` (throttle 1/5s por
  socket, R2) — a conexão segue aberta e o cliente recorre a "Salvar".
  O teto de 64KB e o protocolo de DIFF de state-update ficam como roadmap
  (estado completo por push é o contrato atual).
- rate limit por socket (R3): token bucket de 20 msg/s de `state-update`
  POR SOCKET (in-memória, não no rate_limit.py); excedente é descartado e
  conta no aviso state-dropped (R2).
- heartbeat (R4): o server manda `{"type": "ping"}` a cada 30s por socket
  (task por socket); o cliente responde `{"type": "pong"}` (não é
  broadcast); um sweeper periódico fecha (1000) socket sem pong há >75s +
  dispara `presence-update`. Socket que NUNCA recebeu ping (legado, ex.:
  cliente antigo em meio a deploy) é isento do sweep nos primeiros 2 ciclos
  (contador por socket; documentado).
- persistência (R1/R7): o cache da sala é gravado no DB com debounce de 2s
  por grafo + flush obrigatório quando a sala esvazia (services/collab_persist),
  com `AuditEntry` action "collab-persist" e actor = último empurrador.
- write-gate (F1): `state-update` é aceito SOMENTE para socket cujo usuário
  tem `can_edit_graph` (dono/senior/ACL write); viewer (read) é no-op
  (presença/snapshot continuam, log `ws_collab_state_readonly`).
- flush stale (F2): a persistência carimba `_room_state_ts` no aceite; só
  escreve se o cache for mais novo que `Graph.updated_at` — um save REST
  mais novo não é reverter (guarda em services/collab_persist).

`/api/v1/ws/graphs/{graph_id}` — rota legado ainda usada por
`CanvasComments.tsx` (eventos `comment.created/updated/deleted`, emitidos
pelas rotas REST via `broadcast_comment_event`). Mesma auth/limites; close
4001/4003 unificado. Protocolo Yjs (ydoc-*) e `cursor` foram removidos: sem
consumidor no front P2. A ponte client→`comment.*` foi REMOVIDA (anti-
spoofing, S4): os eventos de comentário de verdade só chegam da própria
rota REST via `broadcast_comment_event` (server→room); no receive loop o
único tipo tratado é `hello` (re-anúncio de presença), todo o resto é
ignorado. (Sem heartbeat/persistência — só a rota P2 tem.)

SALAS SÃO PROCESS-LOCAIS — deploy multi-worker/multi-instância quebra
colaboração (roadmap: backend compartilhado).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from app.auth.jwt import decode_token
from app.database import SessionLocal
from app.models.graph import Graph
from app.models.user import User
from app.routes._graph_helpers import can_edit_graph, can_view_graph
from app.services import collab_persist

logger = logging.getLogger("archia.ws")

router = APIRouter(tags=["collab"])

# graph_id -> set of websockets (salas compartilhadas entre /collab e a rota legado)
_rooms: dict[str, set[WebSocket]] = {}
# websocket -> payload de presença (identidade 100% do servidor — anti-spoofing)
_presence: dict[WebSocket, dict[str, Any]] = {}
# graph_id -> último state-update aceito (cache efêmero da sala; o DB é a fonte de verdade)
_room_state: dict[str, dict[str, Any]] = {}
# graph_id -> id (str) do último empurrador (actor da auditoria collab-persist, R7)
_room_last_pusher: dict[str, str] = {}
# graph_id -> wall-UTC (time.time) do último state-update aceito (F2 — carimbo
# do cache; a persistência só escreve se for mais nova que Graph.updated_at)
_room_state_ts: dict[str, float] = {}
# websocket -> acompanhamento de R2/R3/R4 (timestampes monotônicos)
_socket_health: dict[WebSocket, _SocketHealth] = {}
# Main asyncio loop (set via app lifespan) para broadcast sync→async
_main_loop: asyncio.AbstractEventLoop | None = None
# R5 — referências fortes de tasks em voo: create_task sem referência é
# coletável pelo GC do CPython a meio-voo (perde o broadcast silenciosamente).
_pending_tasks: set[asyncio.Task] = set()
# R4 — task do sweeper (única; iniciada em set_main_loop)
_sweeper_task: asyncio.Task | None = None
_sweeper_loop: asyncio.AbstractEventLoop | None = None

# P1.1 — limites de sala
MAX_WS_MESSAGE_BYTES = 64 * 1024  # 64KB por mensagem
MAX_PEERS_PER_ROOM = 20
SESSION_COOKIE_NAME = "archia_session"

# R3 — token bucket de state-update POR SOCKET (capacidade = taxa = 20/s)
WS_STATE_MAX_MSG_PER_SEC = 20

# R4 — heartbeat de aplicação (ping a cada 30s; sweep a cada 30s; close >75s)
WS_PING_INTERVAL_S = 30.0
WS_PONG_TIMEOUT_S = 75.0
WS_SWEEP_INTERVAL_S = 30.0
WS_SWEEP_LEGACY_EXEMPTION_CYCLES = 2  # socket nunca pingado: isento do sweep por N ciclos
WS_CLOSE_NORMAL = 1000  # close de heartbeat timeout — "transitório" p/ o cliente P2

# R2 — throttle do aviso state-dropped (1 por 5s por socket)
WS_DROP_NOTIFY_THROTTLE_S = 5.0

# Close codes do contrato P2 (web/src/lib/collab.ts — PERMANENT_CLOSE_CODES)
WS_CLOSE_UNAUTHORIZED = 4001  # auth falhou
WS_CLOSE_FORBIDDEN = 4003  # sem acesso / sala cheia / hello inválido

# Campos que um state-update P2 pode carregar (diff nodes/edges/excalidraw + pass-through)
_STATE_FIELDS = ("nodes", "edges", "excalidraw_elements", "name", "analysis", "context", "nfr")


@dataclass
class _SocketHealth:
    """Acompanhamento por socket de R2 (throttle do aviso), R3 (token bucket)
    e R4 (ping/pong + ciclos de sweep). Todos os horários são monotônicos."""

    join_at: float
    last_pong: float | None = None
    pings_sent: int = 0
    sweeps: int = 0
    last_drop_notify: float = 0.0
    tokens: float = WS_STATE_MAX_MSG_PER_SEC
    last_refill: float = 0.0
    # F1 — write-gate: state-update só é aceito se True (can_edit_graph).
    # Default False = sockets da rota legado e qualquer registro sem write.
    can_write: bool = False


def _spawn(coro: Any, name: str | None = None) -> asyncio.Task:
    """create_task com referência forte (R5): o set `_pending_tasks` mantém a
    task viva até o done_callback descartá-la (GC de task a meio-vio).
    `name` (ex.: "ws-sweeper") só serve para observabilidade/diagnóstico."""
    task = asyncio.create_task(coro)
    if name:
        task.set_name(name)
    _pending_tasks.add(task)
    task.add_done_callback(_pending_tasks.discard)
    return task


def _extract_ws_token(ws: WebSocket) -> str | None:
    """Token do handshake: Bearer no query param `token` ou cookie de sessão."""
    raw = ws.query_params.get("token") or ""
    if raw.lower().startswith("bearer "):
        raw = raw[7:]
    raw = raw.strip()
    if raw:
        return raw
    return ws.cookies.get(SESSION_COOKIE_NAME)


def _authenticate_websocket(ws: WebSocket, db: Session) -> User | None:
    """Resolve o usuário do WS; None se token ausente/inválido/revogado (P1.4)."""
    token = _extract_ws_token(ws)
    if not token:
        return None
    payload = decode_token(token)
    if not payload or payload.get("type", "access") != "access":
        return None
    user = db.get(User, int(payload.get("sub", 0)))
    if user is None:
        return None
    # P1.4 — token_version: token emitido antes de revogar a sessão fica inválido.
    if int(payload.get("tv", 0) or 0) != int(user.token_version or 0):
        return None
    return user


def set_main_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    """Main loop (set via lifespan) para broadcast sync→async + R4 sweeper.

    Só cancela o sweeper anterior quando ele está no MESMO loop (shutdown) —
    loop morto de outra instância/lifespan é abandonado sem cancel cruzado.
    """
    global _main_loop, _sweeper_task, _sweeper_loop
    if _sweeper_task is not None and not _sweeper_task.done() and (
        _sweeper_loop is loop or loop is None
    ):
        _sweeper_task.cancel()
    _main_loop = loop
    _sweeper_loop = loop
    if loop is not None:
        _sweeper_task = _spawn(_sweeper(), "ws-sweeper")


def _json_dict(raw: str) -> dict[str, Any] | None:
    try:
        msg = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return msg if isinstance(msg, dict) else None


def _too_large(raw: str) -> bool:
    return len(raw.encode("utf-8")) > MAX_WS_MESSAGE_BYTES


def _safe_list(raw: str | None) -> list:
    try:
        data = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _safe_obj(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _snapshot_payload(graph: Graph) -> dict[str, Any]:
    """Snapshot P2: último state-update da sala (cache), senão o estado do DB.

    Pass-through fields (analysis/context/nfr) só entram quando definidos —
    o cliente P2 preserva o valor local para chaves ausentes.
    """
    payload: dict[str, Any] = {"type": "snapshot", "graph_id": graph.id}
    cached = _room_state.get(graph.id)
    if cached is not None:
        payload.update({k: v for k, v in cached.items() if v is not None})
        return payload
    payload["nodes"] = _safe_list(graph.nodes_json)
    payload["edges"] = _safe_list(graph.edges_json)
    payload["excalidraw_elements"] = _safe_list(getattr(graph, "excalidraw_elements_json", "[]"))
    payload["name"] = graph.name
    analysis = _safe_obj(graph.analysis_json)
    if analysis is not None:
        payload["analysis"] = analysis
    context = getattr(graph, "context_text", None)
    if context:
        payload["context"] = context
    nfr = _safe_obj(getattr(graph, "nfr_json", None))
    if nfr:
        payload["nfr"] = nfr
    return payload


def _peers(graph_id: str, exclude: WebSocket | None = None) -> list[dict[str, Any]]:
    """Lista completa de pares da sala (o cliente P2 substitui a lista toda)."""
    out: list[dict[str, Any]] = []
    for ws in _rooms.get(graph_id, set()):
        if ws is exclude:
            continue
        p = _presence.get(ws)
        if p:
            out.append(dict(p))
    return out


async def _broadcast(graph_id: str, message: dict[str, Any], exclude: WebSocket | None = None) -> None:
    dead: list[WebSocket] = []
    for ws in list(_rooms.get(graph_id, set())):
        if ws is exclude:
            continue
        try:
            await ws.send_json(message)
        except Exception:  # noqa: BLE001 — socket morto: remove da sala
            dead.append(ws)
    for ws in dead:
        _rooms.get(graph_id, set()).discard(ws)
        _presence.pop(ws, None)
        _socket_health.pop(ws, None)  # N1 — health record do socket morto some (fim do leak)


def broadcast_comment_event(graph_id: str, event: str, comment: dict[str, Any]) -> None:
    """Fire-and-forget comment event to all peers in the graph room (from sync routes).

    R5 — a task de broadcast tem referência forte (`_spawn`): sem isso o GC do
    CPython podia coletar a task a meio-voo e o evento sumiria silenciosamente.
    """
    message = {"type": event, "comment": comment, "graphId": graph_id}
    coro = _broadcast(graph_id, message)
    try:
        _spawn(coro, "ws-broadcast")
        return
    except RuntimeError:
        # Sem loop rodando no contexto atual (rotas síncronas fora do portal):
        # fecha o coroutine que não será agendado aqui (fim do leak/GC warning).
        coro.close()
    if _main_loop is not None and _main_loop.is_running():
        asyncio.run_coroutine_threadsafe(_broadcast(graph_id, message), _main_loop)
        return
    logger.debug("ws_broadcast_skip no_loop graph=%s event=%s", graph_id, event)


def _try_consume_state_update(health: _SocketHealth) -> bool:
    """R3 — token bucket por socket: capacidade = taxa = WS_STATE_MAX_MSG_PER_SEC
    (refil contínuo, teto 20). True se ainda há budget para o state-update."""
    now = time.monotonic()
    health.tokens = min(
        WS_STATE_MAX_MSG_PER_SEC,
        health.tokens + (now - health.last_refill) * WS_STATE_MAX_MSG_PER_SEC,
    )
    health.last_refill = now
    if health.tokens >= 1.0:
        health.tokens -= 1.0
        return True
    return False


async def _notify_state_dropped(ws: WebSocket, health: _SocketHealth, raw: str) -> None:
    """R2 — avisa o REMETENTE do push descartado (tamanho ou rate limit):
    `{"type": "state-dropped", "bytes": N}`. Best-effort (falha de send é
    ignorada), throttled a 1/5s por socket e NUNCA fecha a conexão.
    Protocolo de diff = roadmap (o cliente recorre a Salvar/auto-save)."""
    now = time.monotonic()
    if now - health.last_drop_notify < WS_DROP_NOTIFY_THROTTLE_S:
        return
    health.last_drop_notify = now
    try:
        await ws.send_json({"type": "state-dropped", "bytes": len(raw.encode("utf-8"))})
    except Exception:  # aviso best-effort: socket já morreu
        logger.debug("ws_state_dropped_notify_failed", exc_info=True)


async def _heartbeat(ws: WebSocket, health: _SocketHealth) -> None:
    """R4 — task por socket: manda `{"type": "ping"}` a cada intervalo.
    Falha de send (socket morto) encerra a task; o sweeper faz a limpeza.
    Cancelada no finally da rota."""
    while True:
        await asyncio.sleep(WS_PING_INTERVAL_S)
        try:
            await ws.send_json({"type": "ping"})
            health.pings_sent += 1
        except Exception:  # noqa: BLE001 — socket morto: sai do loop
            break


async def _sweep_once() -> None:
    """R4 — varredura: fecha (1000) socket que recebeu ping e está sem pong na
    janela de timeout (+ presença-update da sala). Reaproveitável por testes.

    Regra: referência de vida = último pong (ou o join, se nunca pongou).
    Socket que NUNCA recebeu ping (legado — ex.: cliente antigo em meio a
    deploy) fica isento por WS_SWEEP_LEGACY_EXEMPTION_CYCLES ciclos; depois
    disso, sem sinal, é fechado junto (heartbeat não o alcança)."""
    now = time.monotonic()
    dead: list[tuple[str, WebSocket]] = []
    for graph_id, room in list(_rooms.items()):
        for ws in list(room):
            health = _socket_health.get(ws)
            if health is None:
                continue  # socket da rota legado: fora do heartbeat
            health.sweeps += 1
            if health.pings_sent == 0:
                if health.sweeps <= WS_SWEEP_LEGACY_EXEMPTION_CYCLES:
                    continue  # isenção de legado (primeiros N ciclos)
                dead.append((graph_id, ws))
                continue
            last_seen = health.last_pong if health.last_pong is not None else health.join_at
            if now - last_seen > WS_PONG_TIMEOUT_S:
                dead.append((graph_id, ws))
    for graph_id, ws in dead:
        await _leave_room(graph_id, ws)  # presence-update + flush se último par
        try:
            await ws.close(code=WS_CLOSE_NORMAL, reason="heartbeat timeout")
        except Exception:  # socket já fechado por disconnect: segue a varredura
            logger.debug("ws_sweep_close_failed graph=%s", graph_id, exc_info=True)


async def _sweeper() -> None:
    """R4 — varredura periódica (rodada no main loop; cancelada no shutdown)."""
    while True:
        await asyncio.sleep(WS_SWEEP_INTERVAL_S)
        await _sweep_once()


async def _leave_room(graph_id: str, ws: WebSocket) -> None:
    """Remove o peer e notifica os restantes (presence-update) — P2: quem sai da
    lista de peers some da UI. Sala vazia faz o flush R1 (DB) ANTES de
    descartar o cache efêmero — e limpa o mapa de pusher."""
    room = _rooms.get(graph_id)
    if room is None:
        return
    room.discard(ws)
    _presence.pop(ws, None)
    _socket_health.pop(ws, None)
    if not room:
        # R1 — flush obrigatório: trabalho síncrono de DB roda em thread
        # (não bloqueia o loop) e com referência forte (R5). F2: o carimbo
        # de aceite decide se a linha (save REST mais novo) vence o cache.
        cache = _room_state.get(graph_id, {})
        actor = _room_last_pusher.get(graph_id, "")
        cache_ts = _room_state_ts.pop(graph_id, 0.0)
        _spawn(
            asyncio.to_thread(collab_persist.flush, graph_id, cache, actor, cache_ts),
            "ws-flush",
        )
        _rooms.pop(graph_id, None)
        _room_state.pop(graph_id, None)
        _room_last_pusher.pop(graph_id, None)
        return
    await _broadcast(graph_id, {"type": "presence-update", "peers": _peers(graph_id)})


def _presence_of(user: User) -> dict[str, Any]:
    """Presença 100% injetada pelo servidor — campos de identidade do cliente
    declarados em qualquer payload são ignorados (anti-spoofing, P1.1)."""
    return {"user_id": str(user.id), "user_name": user.username}


@router.websocket("/api/v1/ws/collab")
async def ws_collab(websocket: WebSocket) -> None:
    """Sala P2 de colaboração — contrato exato em `web/src/lib/collab.ts`."""
    db = SessionLocal()
    joined_graph: str | None = None
    heartbeat_task: asyncio.Task | None = None
    health = _SocketHealth(join_at=time.monotonic(), last_refill=time.monotonic())
    try:
        await websocket.accept()
        user = _authenticate_websocket(websocket, db)
        if user is None:
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="unauthorized")
            return

        # P2: o graph_id chega na primeira mensagem (`hello`), não na URL.
        raw = await websocket.receive_text()
        if _too_large(raw):
            await websocket.close(code=WS_CLOSE_FORBIDDEN, reason="message too large")
            return
        msg = _json_dict(raw)
        graph_id = msg.get("graph_id") if msg is not None else None
        if msg is None or msg.get("type") != "hello" or not isinstance(graph_id, str) or not graph_id:
            await websocket.close(code=WS_CLOSE_FORBIDDEN, reason="expected hello")
            return

        graph = db.get(Graph, graph_id)
        if graph is None or not can_view_graph(db, user, graph):
            await websocket.close(code=WS_CLOSE_FORBIDDEN, reason="forbidden")
            return
        # F1 — write-gate da sala (paridade com update_graph write=True):
        # viewer fica no room (presença/snapshot), mas state-update só para
        # quem edita (dono/senior/ACL write).
        health.can_write = can_edit_graph(db, user, graph)
        room = _rooms.setdefault(graph_id, set())
        if len(room) >= MAX_PEERS_PER_ROOM:
            await websocket.close(code=WS_CLOSE_FORBIDDEN, reason="room full")
            return

        room.add(websocket)
        _presence[websocket] = _presence_of(user)
        _socket_health[websocket] = health
        joined_graph = graph_id
        heartbeat_task = _spawn(_heartbeat(websocket, health), "ws-heartbeat")

        await websocket.send_json({"type": "hello-ack", "graph_id": graph_id})
        await websocket.send_json(_snapshot_payload(graph))
        # Quem entra recebe a lista completa (o cliente P2 substitui a lista em
        # cada evento); os demais pares recebem o anúncio do novo par.
        presence_event = {"type": "presence", "peers": _peers(graph_id)}
        await websocket.send_json(presence_event)
        await _broadcast(graph_id, presence_event, exclude=websocket)

        while True:
            raw = await websocket.receive_text()
            if _too_large(raw):
                # O push coalescido do P2 carrega o estado completo; descarta-se
                # (e loga) em vez de fechar — ver docstring do módulo.
                logger.warning("ws_collab_drop graph=%s bytes=%d", graph_id, len(raw))
                # R2 — o remetente é avisado (throttled); a conexão segue aberta.
                await _notify_state_dropped(websocket, health, raw)
                continue
            msg = _json_dict(raw)
            if msg is None:
                continue
            mtype = msg.get("type")
            if mtype == "state-update":
                # O socket está preso à sala do hello — ids de grafo distintos são ignorados.
                if msg.get("graph_id") not in (None, graph_id):
                    continue
                # F1 — socket read-only (sem can_edit_graph): push é no-op por
                # design (o cliente P2 ignora o silêncio do server) — sem
                # cache/schedule/broadcast/drop-notify. Viewers seguem com
                # presença/snapshot; escrever exige acesso de edit.
                if not health.can_write:
                    logger.info("ws_collab_state_readonly graph=%s user=%s", graph_id, user.id)
                    continue
                diff = {k: msg.get(k) for k in _STATE_FIELDS if msg.get(k) is not None}
                if not diff:
                    continue
                if not _try_consume_state_update(health):
                    # R3 — over budget: descarta e conta no aviso state-dropped (R2).
                    logger.info("ws_collab_rate_drop graph=%s", graph_id)
                    await _notify_state_dropped(websocket, health, raw)
                    continue
                # R1 — cache da sala + persistência de debounce; actor = pusher (R7).
                # F2 — carimbo de aceite (wall-UTC): só persiste se o cache for
                # mais novo que a linha (save REST entre aceite e flush vence).
                _room_state.setdefault(graph_id, {}).update(diff)
                _room_state_ts[graph_id] = time.time()
                _room_last_pusher[graph_id] = str(user.id)
                collab_persist.schedule(
                    graph_id,
                    _room_state[graph_id],
                    _room_last_pusher[graph_id],
                    _room_state_ts[graph_id],
                )
                await _broadcast(
                    graph_id,
                    {"type": "state-update", "graph_id": graph_id, **diff},
                    exclude=websocket,
                )
            elif mtype == "pong":
                # R4 — ack do heartbeat de aplicação: apenas atualiza o
                # tracker; NUNCA é broadcast (não é evento de sala).
                health.last_pong = time.monotonic()
            elif mtype == "hello":
                # Re-hello (idempotente, p.ex. após flap de rede): re-anuncia presença.
                await _broadcast(
                    graph_id,
                    {"type": "presence", "peers": _peers(graph_id)},
                    exclude=websocket,
                )
            # `comment.*` chega às duas rotas via broadcast_comment_event; o
            # cliente P2 ignora tipos desconhecidos (switch default: no-op).
    except WebSocketDisconnect:
        pass
    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
        if joined_graph is not None:
            await _leave_room(joined_graph, websocket)
        db.close()


@router.websocket("/api/v1/ws/graphs/{graph_id}")
async def ws_graph(graph_id: str, websocket: WebSocket) -> None:
    """Rota legado (CanvasComments.tsx): eventos `comment.*` + presença.

    Mesma auth/limites de /ws/collab; o payload de presença é o injetado pelo
    servidor (identidade declarada pelo cliente é ignorada). Fora do escopo
    de R2/R3/R4/R1 — só a rota P2 tem state-update/heartbeat/persistência.
    """
    db = SessionLocal()
    joined = False
    try:
        await websocket.accept()
        user = _authenticate_websocket(websocket, db)
        if user is None:
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="unauthorized")
            return
        graph = db.get(Graph, graph_id)
        if graph is None or not can_view_graph(db, user, graph):
            await websocket.close(code=WS_CLOSE_FORBIDDEN, reason="forbidden")
            return
        room = _rooms.setdefault(graph_id, set())
        if len(room) >= MAX_PEERS_PER_ROOM:
            await websocket.close(code=WS_CLOSE_FORBIDDEN, reason="room full")
            return

        room.add(websocket)
        _presence[websocket] = _presence_of(user)
        joined = True
        await websocket.send_json({"type": "presence", "peers": _peers(graph_id)})
        await _broadcast(graph_id, {"type": "presence", "peers": _peers(graph_id)}, exclude=websocket)

        while True:
            raw = await websocket.receive_text()
            if _too_large(raw):
                logger.warning("ws_graph_drop graph=%s bytes=%d", graph_id, len(raw))
                continue
            msg = _json_dict(raw)
            if msg is None:
                continue
            mtype = str(msg.get("type", ""))
            if mtype == "hello":
                await _broadcast(
                    graph_id,
                    {"type": "presence", "peers": _peers(graph_id)},
                    exclude=websocket,
                )
            # Anti-spoofing (S4): eventos `comment.*` só vêm do servidor
            # (broadcast_comment_event); a bridge de cliente foi removida —
            # qualquer outro tipo recebido é ignorado em silêncio.
    except WebSocketDisconnect:
        pass
    finally:
        if joined:
            await _leave_room(graph_id, websocket)
        db.close()
