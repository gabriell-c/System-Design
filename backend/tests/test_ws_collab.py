"""Colaboração em tempo real — specs de aceitação do backend (plano R1–R9).

Cobre: persistência da sala no DB (debounce de 2s + flush no room-empty +
auditoria "collab-persist"), aviso state-dropped (tamanho e rate limit,
throttle de 5s), rate limit de state-update por socket (token bucket 20/s),
heartbeat app-level (ping/pong + sweeper + isenção de legado), referência
forte de tasks (R5) e os cortes R8/R9 de comentários (422/404 pt-BR,
mentions apertados, autor = e-mail).

Fixtures de WebSocket seguem o padrão de test_p1_security.py (SENIOR +
usuário de leitura via GraphAccess).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.database import SessionLocal
from app.main import app
from app.models.graph import AuditEntry, Graph, GraphAccess, new_uuid
from app.services import collab_persist

BIRTH = "1990-01-01"


@contextlib.contextmanager
def _user_session(prefix: str = "u"):
    """Usuário comum (não-senior) num TestClient em contexto (mesmo padrão de p1:
    o portal precisa estar aberto para websocket_connect + login de cookie)."""
    username = f"{prefix}{uuid.uuid4().hex[:8]}"
    c = TestClient(app)
    with c:
        reg = c.post(
            "/api/v1/auth/register",
            json={
                "username": username,
                "email": f"{username}@collab.test",
                "password": "SecurePass1",
                "phone": "+5511900001111",
                "birth_date": BIRTH,
            },
        )
        assert reg.status_code in (200, 201), reg.text
        login = c.post("/api/v1/auth/login", json={"username": username, "password": "SecurePass1"})
        assert login.status_code == 200, login.text
        yield c


def _drain_until(ws, mtype: str, attempts: int = 20) -> dict:
    """Lê mensagens da sala até chegar uma do tipo esperado (presence/eventos
    e pings se intercalam)."""
    for _ in range(attempts):
        msg = ws.receive_json()
        if msg.get("type") == mtype:
            return msg
    raise AssertionError(f"mensagem do tipo {mtype!r} não chegou na sala")


def _grant_read(peer_client: TestClient, gid: str) -> None:
    me = peer_client.get("/api/v1/auth/me").json()
    with SessionLocal() as db:
        db.add(GraphAccess(id=new_uuid(), graph_id=gid, team=me["email"], role="read"))
        db.commit()


def _grant_write(peer_client: TestClient, gid: str) -> None:
    """ACL write: peer escreve — desde o write-gate (F1) só quem tem
    can_edit_graph empurra state-update aceito pela sala. Valores válidos
    de GraphAccess.role: read|write|admin."""
    me = peer_client.get("/api/v1/auth/me").json()
    with SessionLocal() as db:
        db.add(GraphAccess(id=new_uuid(), graph_id=gid, team=me["email"], role="write"))
        db.commit()


def _graph(client: TestClient, nodes=None, edges=None) -> str:
    return client.post(
        "/api/v1/graphs", json={"name": "collab", "nodes": nodes or [], "edges": edges or []}
    ).json()["id"]


def _graph_row(gid: str) -> dict:
    with SessionLocal() as db:
        g = db.get(Graph, gid)
        return {
            "nodes": json.loads(g.nodes_json),
            "edges": json.loads(g.edges_json),
            "context": g.context_text,
            "nfr": json.loads(g.nfr_json),
            "name": g.name,
        }


def _collab_audit(gid: str) -> list:
    with SessionLocal() as db:
        return db.query(AuditEntry).filter(
            AuditEntry.graph_id == gid, AuditEntry.action == "collab-persist"
        ).all()


def _run_sweep_once() -> None:
    """Dispara uma varredura R4 no main loop (varredura controlada, determinística)."""
    import app.routes.ws as ws_mod

    if ws_mod._main_loop is None:
        pytest.fail("sem main loop aberto para a varredura")
    fut = asyncio.run_coroutine_threadsafe(ws_mod._sweep_once(), ws_mod._main_loop)
    fut.result(timeout=10)


@pytest.fixture(autouse=True)
def _clean_ws(monkeypatch):
    """Salas/cache/dict de pusher/health zerados por teste (padrão p1) +
    estado de debounce do collab_persist isolado."""
    import app.routes.ws as ws_mod

    monkeypatch.setattr(ws_mod, "_rooms", {})
    monkeypatch.setattr(ws_mod, "_presence", {})
    monkeypatch.setattr(ws_mod, "_room_state", {})
    monkeypatch.setattr(ws_mod, "_room_last_pusher", {})
    monkeypatch.setattr(ws_mod, "_socket_health", {})
    monkeypatch.setattr(collab_persist, "_pending", {})
    monkeypatch.setattr(collab_persist, "_timers", {})
    monkeypatch.setattr(collab_persist, "_task_refs", set())


def _loop_alive(task: asyncio.Task) -> bool:
    """Task ainda pode completar (loop vivo) — task de loop fechado some."""
    loop = getattr(task, "_loop", None)
    return loop is not None and loop.is_running()


@pytest.fixture(autouse=True)
def _drain_collab_tasks(client):
    """Espera as writes de persistência em voo terminarem ANTES do portal do
    TestClient morrer — um flush em voo na porta do próximo drop_all
    (SQLite in-memory) viraria flake."""
    yield
    import app.routes.ws as ws_mod

    deadline = time.monotonic() + 5.0
    live: list[asyncio.Task] = []
    while time.monotonic() < deadline:
        live = [
            t for t in ws_mod._pending_tasks
            if not t.done() and t.get_name() != "ws-sweeper" and _loop_alive(t)
        ]
        live += [t for t in collab_persist._task_refs if not t.done() and _loop_alive(t)]
        if not live:
            return
        time.sleep(0.05)
    pytest.fail(f"tasks de colaboração pendentes após 5s: {live}")


class _FakeClock:
    """Relógio monotônico controlável: congelado durante o burst (o bucket de
    rate limit NÃO refila → exatamente 20 passam); `release` libera o tempo
    real para a sequência do teste."""

    def __init__(self) -> None:
        self._frozen = 1000.0
        self._frozen_active = True

    def monotonic(self) -> float:
        if self._frozen_active:
            return self._frozen
        return time.monotonic()

    def time(self) -> float:
        # Wall-clock real: usado pelo `_room_state_ts` da guarda F2 (flush
        # stale compara com `Graph.updated_at`); o bucket de rate limit usa
        # apenas `monotonic` (o que fica congelado).
        return time.time()

    def release(self) -> None:
        self._frozen_active = False


class TestCollabPersistence:
    """R1/R7 — state-update → debounce persiste só campos presentes; flush
    obrigatório no room-empty; cache vazio não escreve; AuditEntry com o
    pusher como actor."""

    def test_state_update_persisted_via_debounce(self, client, monkeypatch):
        gid = _graph(client, nodes=[{"id": "n0"}], edges=[{"id": "e0"}])
        row_before = _graph_row(gid)
        with _user_session("frank") as peer:
            _grant_write(peer, gid)
            frank_email = peer.get("/api/v1/auth/me").json()["email"]
            monkeypatch.setattr(collab_persist, "COLLAB_PERSIST_DEBOUNCE_S", 0.05)
            ws_senior = client.websocket_connect("/api/v1/ws/collab")
            with ws_senior:
                ws_senior.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_senior.receive_json()
                ws_peer = peer.websocket_connect("/api/v1/ws/collab")
                with ws_peer:
                    ws_peer.send_json({"type": "hello", "graph_id": gid})
                    for _ in range(3):
                        ws_peer.receive_json()
                    # Só `nodes` vai no diff — o resto do cache é ausente.
                    ws_peer.send_json({"type": "state-update", "graph_id": gid, "nodes": [{"id": "f1"}]})
                    time.sleep(0.3)  # debounce dispara no loop do portal
                    row = _graph_row(gid)
                    assert row["nodes"] == [{"id": "f1"}]  # campo presente gravado
                    assert row["edges"] == row_before["edges"]  # ausente → intacto
                    assert row["context"] == row_before["context"]
                    assert row["nfr"] == row_before["nfr"]
                    # R7/F4 — auditoria com o e-mail do pusher (frank) como actor
                    # (sentinel user-{id} só quando o e-mail não está no banco).
                    entries = _collab_audit(gid)
                    assert entries, "esperava AuditEntry collab-persist"
                    assert all(e.user_email == frank_email for e in entries)

    def test_flush_persists_when_room_becomes_empty(self, client, monkeypatch):
        """Debounce alto → a write só acontece no flush do room-empty."""
        monkeypatch.setattr(collab_persist, "COLLAB_PERSIST_DEBOUNCE_S", 3600.0)
        gid = _graph(client)
        with _user_session("frank") as peer:
            _grant_write(peer, gid)
            ws_senior = client.websocket_connect("/api/v1/ws/collab")
            with ws_senior:
                ws_senior.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_senior.receive_json()
                ws_peer = peer.websocket_connect("/api/v1/ws/collab")
                with ws_peer:
                    ws_peer.send_json({"type": "hello", "graph_id": gid})
                    for _ in range(3):
                        ws_peer.receive_json()
                    ws_peer.send_json({"type": "state-update", "graph_id": gid, "nodes": [{"id": "f1"}]})
                    time.sleep(0.2)  # timer de 3600s: banco ainda NÃO mudou
                    assert _graph_row(gid)["nodes"] == []
                # sala esvaziou → flush (to_thread) persiste antes do pop do cache
            time.sleep(0.2)
            assert _graph_row(gid)["nodes"] == [{"id": "f1"}]
            assert _collab_audit(gid), "flush sem auditoria"

    def test_empty_cache_is_no_db_write(self, client):
        """Sala aberta SEM state-update → flush de cache vazio não escreve nada."""
        gid = _graph(client, nodes=[{"id": "n0"}])
        row_before = _graph_row(gid)
        with _user_session("frank") as peer:
            _grant_read(peer, gid)
            ws_senior = client.websocket_connect("/api/v1/ws/collab")
            with ws_senior:
                ws_senior.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_senior.receive_json()
                ws_peer = peer.websocket_connect("/api/v1/ws/collab")
                with ws_peer:
                    ws_peer.send_json({"type": "hello", "graph_id": gid})
                    time.sleep(0.2)
            time.sleep(0.2)
        row = _graph_row(gid)
        assert row == row_before
        assert _collab_audit(gid) == []


class TestStateDropped:
    """R2 — push >64KB descartado avisa o remetente (throttle 1/5s), conexão
    segue aberta; drops por rate limit (R3) seguem a mesma regra."""

    def test_oversize_drop_notifies_sender_once(self, client):
        import app.routes.ws as ws_mod

        gid = _graph(client)
        with _user_session("frank") as peer:
            _grant_write(peer, gid)
            ws_senior = client.websocket_connect("/api/v1/ws/collab")
            with ws_senior:
                ws_senior.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_senior.receive_json()
                ws_peer = peer.websocket_connect("/api/v1/ws/collab")
                with ws_peer:
                    ws_peer.send_json({"type": "hello", "graph_id": gid})
                    for _ in range(3):
                        ws_peer.receive_json()
                    padding = "x" * (ws_mod.MAX_WS_MESSAGE_BYTES + 1)
                    big = json.dumps({"type": "state-update", "graph_id": gid, "nodes": [padding]})
                    ws_senior.send_text(big)
                    ws_senior.send_text(big)  # 2º drop dentro de 5s → sem 2º aviso
                    dropped = _drain_until(ws_senior, "state-dropped")
                    assert dropped["bytes"] > ws_mod.MAX_WS_MESSAGE_BYTES
                    # socket segue aberto: um push pequeno é bridgado normalmente
                    ws_peer.send_json({"type": "state-update", "graph_id": gid, "nodes": [{"id": "small"}]})
                    msg = _drain_until(ws_senior, "state-update")
                    assert msg["nodes"] == [{"id": "small"}]

    def test_rate_limit_drops_and_notifies_once(self, client, monkeypatch):
        """25 state-updates rápidos → exatamente 20 passam (bucket 20), o resto
        é descartado; ao máximo 1 aviso state-dropped na janela (throttle)."""
        import app.routes.ws as ws_mod

        clock = _FakeClock()
        monkeypatch.setattr(ws_mod, "time", clock)
        gid = _graph(client)
        with _user_session("frank") as peer:
            _grant_write(peer, gid)
            ws_senior = client.websocket_connect("/api/v1/ws/collab")
            with ws_senior:
                ws_senior.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_senior.receive_json()
                ws_peer = peer.websocket_connect("/api/v1/ws/collab")
                with ws_peer:
                    ws_peer.send_json({"type": "hello", "graph_id": gid})
                    for _ in range(3):
                        ws_peer.receive_json()
                    for i in range(25):
                        ws_senior.send_json(
                            {"type": "state-update", "graph_id": gid, "nodes": [{"id": f"r{i}"}], "edges": []}
                        )
                    # frank recebeu exatamente r0..r19 (o budget inteiro)
                    for i in range(20):
                        msg = ws_peer.receive_json()
                        assert msg["type"] == "state-update", msg
                        assert msg["nodes"] == [{"id": f"r{i}"}]
                    # marcador: tempo liberado → bucket refila → passa
                    clock.release()
                    ws_senior.send_json({"type": "state-update", "graph_id": gid, "nodes": [{"id": "marker"}]})
                    msg = ws_peer.receive_json()
                    assert msg["type"] == "state-update"
                    assert msg["nodes"] == [{"id": "marker"}]
                    # senior viu 1 único state-dropped (throttle: drops 22-25 calados)
                    dropped = _drain_until(ws_senior, "state-dropped")
                    assert dropped["type"] == "state-dropped"
                    # se houvesse 2º aviso, ele chegaria ANTES da reply de frank
                    ws_peer.send_json({"type": "state-update", "graph_id": gid, "nodes": [{"id": "frank-reply"}]})
                    msg = ws_senior.receive_json()
                    assert msg["type"] == "state-update"
                    assert msg["nodes"] == [{"id": "frank-reply"}]


class TestHeartbeat:
    """R4 — ping a cada intervalo; pong atualiza o tracker; sweeper fecha
    socket sem pong; socket nunca pingado é isento por 2 ciclos."""

    def test_ping_arrives_and_pong_keeps_socket_open(self, client, monkeypatch):
        import app.routes.ws as ws_mod

        monkeypatch.setattr(ws_mod, "WS_PING_INTERVAL_S", 0.05)
        monkeypatch.setattr(ws_mod, "WS_PONG_TIMEOUT_S", 0.5)
        gid = _graph(client)
        with _user_session("frank") as peer:
            _grant_write(peer, gid)
            ws_senior = client.websocket_connect("/api/v1/ws/collab")
            with ws_senior:
                ws_senior.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_senior.receive_json()
                ws_peer = peer.websocket_connect("/api/v1/ws/collab")
                with ws_peer:
                    ws_peer.send_json({"type": "hello", "graph_id": gid})
                    for _ in range(3):
                        ws_peer.receive_json()
                    # cada socket recebe ping dentro do intervalo
                    for ws in (ws_senior, ws_peer):
                        pongs = 0
                        while pongs < 4:
                            msg = ws.receive_json()
                            if msg.get("type") == "ping":
                                ws.send_json({"type": "pong"})
                                pongs += 1
                    # ~2× o timeout se passou com pings+pongs → ambos seguem vivos
                    ws_senior.send_json({"type": "state-update", "graph_id": gid, "nodes": [{"id": "alive-s"}]})
                    ws_peer.send_json({"type": "state-update", "graph_id": gid, "nodes": [{"id": "alive-f"}]})
                    assert _drain_until(ws_peer, "state-update")["nodes"] == [{"id": "alive-s"}]
                    assert _drain_until(ws_senior, "state-update")["nodes"] == [{"id": "alive-f"}]

    def test_sweeper_closes_dead_socket_and_presence_update(self, client, monkeypatch):
        import app.routes.ws as ws_mod

        monkeypatch.setattr(ws_mod, "WS_PING_INTERVAL_S", 0.05)
        monkeypatch.setattr(ws_mod, "WS_PONG_TIMEOUT_S", 0.2)
        gid = _graph(client)
        frank_user_id = "00000000-0000-0000-0000-000000000000"  # substituído abaixo
        with _user_session("frank") as peer:
            _grant_read(peer, gid)
            frank_user_id = str(peer.get("/api/v1/auth/me").json()["id"])
            ws_senior = client.websocket_connect("/api/v1/ws/collab")
            with ws_senior:
                ws_senior.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_senior.receive_json()
                ws_peer = peer.websocket_connect("/api/v1/ws/collab")
                with ws_peer:
                    ws_peer.send_json({"type": "hello", "graph_id": gid})
                    for _ in range(3):
                        ws_peer.receive_json()
                    # frank ponga cada ping (vivo); senior cala (morre)
                    pongs = 0
                    while pongs < 5:
                        msg = ws_peer.receive_json()
                        if msg.get("type") == "ping":
                            ws_peer.send_json({"type": "pong"})
                            pongs += 1
                    _run_sweep_once()  # senior: sem pong na janela → close 1000
                    code: int | None = None
                    for _ in range(30):
                        try:
                            senior_msg = ws_senior.receive_json()
                        except WebSocketDisconnect as exc:
                            code = exc.code
                            break
                        if senior_msg.get("type") == "ping":
                            continue
                    assert code == 1000
                    # presença de frank atualizada sem o senior
                    msg = _drain_until(ws_peer, "presence-update")
                    assert [p["user_id"] for p in msg["peers"]] == [frank_user_id]

    def test_never_pinged_socket_exempt_for_two_sweeps(self, client, monkeypatch):
        import app.routes.ws as ws_mod

        monkeypatch.setattr(ws_mod, "WS_PING_INTERVAL_S", 60.0)  # ping nunca chega no teste
        monkeypatch.setattr(ws_mod, "WS_PONG_TIMEOUT_S", 0.05)
        gid = _graph(client)
        with _user_session("frank") as peer:
            _grant_write(peer, gid)
            ws_senior = client.websocket_connect("/api/v1/ws/collab")
            with ws_senior:
                ws_senior.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_senior.receive_json()
                ws_peer = peer.websocket_connect("/api/v1/ws/collab")
                with ws_peer:
                    ws_peer.send_json({"type": "hello", "graph_id": gid})
                    for _ in range(3):
                        ws_peer.receive_json()
                    _run_sweep_once()  # ciclo 1 (isenção)
                    _run_sweep_once()  # ciclo 2 (isenção): sala viva
                    ws_peer.send_json({"type": "state-update", "graph_id": gid, "nodes": [{"id": "x"}]})
                    assert _drain_until(ws_senior, "state-update")["nodes"] == [{"id": "x"}]
                    _run_sweep_once()  # ciclo 3: isenção expirou → close 1000
                    with pytest.raises(WebSocketDisconnect) as exc:
                        while True:
                            ws_senior.receive_text()
                    assert exc.value.code == 1000


class TestTaskStrongRef:
    """R5 — broadcast de comentário cria task com referência forte; o set
    descarta no done (sem task viva esquecida)."""

    def test_comment_broadcast_task_tracked_and_discarded(self, client):
        import app.routes.ws as ws_mod

        gid = _graph(client)
        with _user_session("frank") as peer:
            _grant_read(peer, gid)
            ws_peer = peer.websocket_connect("/api/v1/ws/collab")
            with ws_peer:
                ws_peer.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_peer.receive_json()
                resp = client.post(f"/api/v1/graphs/{gid}/comments", json={"text": "olá"})
                assert resp.status_code == 200
                msg = _drain_until(ws_peer, "comment.created")
                assert msg["comment"]["text"] == "olá"
                time.sleep(0.1)
                live = [
                    t
                    for t in ws_mod._pending_tasks
                    if not t.done() and t.get_name() not in ("ws-sweeper", "ws-heartbeat")
                ]
                assert not live, f"tasks pendentes: {live}"


class TestMentions:
    """R8 — @a não conta; @ab, @palavra e @e-mail contam; dedup preserva ordem."""

    def test_extract_mentions_tightened(self):
        from app.services.comments import extract_mentions

        assert extract_mentions("@a") == []
        assert extract_mentions("@ab @ab @pedro@x.io @pedro@x.io") == ["ab", "pedro@x.io"]
        assert extract_mentions("sem mention aqui") == []
        assert extract_mentions("oi @pedro") == ["pedro"]

    def test_create_comment_stores_tightened_mentions(self, client):
        gid = _graph(client)
        resp = client.post(
            f"/api/v1/graphs/{gid}/comments",
            json={"text": "chama @a, @ab e @pedro@x.io de novo @pedro@x.io"},
        )
        assert resp.status_code == 200
        assert resp.json()["mentions"] == ["ab", "pedro@x.io"]


class TestCommentsR9:
    """R9 — texto >2000 vira 422 pt-BR; 2000 ok; 404 pt-BR; autor = e-mail
    (branch morto `if user else` ausente)."""

    def test_text_over_2000_chars_rejected_422_pt_br(self, client):
        gid = _graph(client)
        resp = client.post(f"/api/v1/graphs/{gid}/comments", json={"text": "x" * 2001})
        assert resp.status_code == 422
        err = next(
            e for e in resp.json()["detail"] if e.get("loc", [None])[-1] == "text"
        )
        assert "2000" in err["msg"] and "caracteres" in err["msg"]

    def test_text_2000_chars_accepted(self, client):
        gid = _graph(client)
        resp = client.post(f"/api/v1/graphs/{gid}/comments", json={"text": "y" * 2000})
        assert resp.status_code == 200
        assert len(resp.json()["text"]) == 2000

    def test_missing_comment_404_pt_br(self, client):
        gid = _graph(client)
        missing = "00000000-0000-0000-0000-000000000001"
        patch = client.patch(f"/api/v1/graphs/{gid}/comments/{missing}", json={"text": "t"})
        assert patch.status_code == 404
        assert patch.json()["detail"] == "Comentário não encontrado"
        delete = client.delete(f"/api/v1/graphs/{gid}/comments/{missing}")
        assert delete.status_code == 404
        assert delete.json()["detail"] == "Comentário não encontrado"

    def test_comment_author_is_email_not_anonymous(self, client):
        gid = _graph(client)
        me = client.get("/api/v1/auth/me").json()
        resp = client.post(f"/api/v1/graphs/{gid}/comments", json={"text": "autoria"})
        assert resp.json()["author"] == me["email"]
        assert resp.json()["author"] != "anonymous"


class TestWriteGate:
    """F1 (regressão R1) — viewer (ACL read) entra na sala P2, mas seu
    state-update é no-op: nada é bridgeado ao pusher, nada persiste no DB
    (nem no debounce, nem no flush do room-empty)."""

    def test_read_only_push_not_persisted(self, client, monkeypatch):
        monkeypatch.setattr(collab_persist, "COLLAB_PERSIST_DEBOUNCE_S", 0.05)
        gid = _graph(client, nodes=[{"id": "n0"}], edges=[{"id": "e0"}])
        row_before = _graph_row(gid)
        with _user_session("eve") as peer:
            _grant_read(peer, gid)  # SOMENTE leitura
            ws_senior = client.websocket_connect("/api/v1/ws/collab")
            with ws_senior:
                ws_senior.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_senior.receive_json()
                ws_peer = peer.websocket_connect("/api/v1/ws/collab")
                with ws_peer:
                    ws_peer.send_json({"type": "hello", "graph_id": gid})
                    for _ in range(3):
                        ws_peer.receive_json()
                    # viewer empurra — o write-gate (can_edit_graph) deve
                    # descartar: nem bridge, nem cache, nem persistência.
                    ws_peer.send_json({"type": "state-update", "graph_id": gid, "nodes": [{"id": "evil"}]})
                    time.sleep(0.3)  # janela do debounce
                    assert _graph_row(gid)["nodes"] == [{"id": "n0"}]
                    assert _collab_audit(gid) == []
                # room esvaziou → flush stale/sem-cache: banco continua intacto
            time.sleep(0.3)
        row = _graph_row(gid)
        assert row["nodes"] == row_before["nodes"]
        assert _collab_audit(gid) == []


class TestStaleFlush:
    """F2 (regressão R2) — flush da sala NUNCA reverte um save REST mais
    novo: push em t0, REST save em t0+ε (updated_at da linha > cache_ts),
    flush no room-empty → escrita pulada (skip_stale), DB tem o conteúdo REST."""

    def test_flush_does_not_revert_newer_rest_save(self, client, monkeypatch):
        monkeypatch.setattr(collab_persist, "COLLAB_PERSIST_DEBOUNCE_S", 3600.0)
        gid = _graph(client)
        with _user_session("frank") as peer:
            _grant_write(peer, gid)
            ws_senior = client.websocket_connect("/api/v1/ws/collab")
            with ws_senior:
                ws_senior.send_json({"type": "hello", "graph_id": gid})
                for _ in range(3):
                    ws_senior.receive_json()
                ws_peer = peer.websocket_connect("/api/v1/ws/collab")
                with ws_peer:
                    ws_peer.send_json({"type": "hello", "graph_id": gid})
                    for _ in range(3):
                        ws_peer.receive_json()
                    # t0 — push aceito do writer (frank)
                    ws_peer.send_json({"type": "state-update", "graph_id": gid, "nodes": [{"id": "A"}]})
                    time.sleep(0.2)
                    assert _graph_row(gid)["nodes"] == []  # debounce de 3600s: nada ainda
                    # t0+ε — save REST mais novo (sem If-Match: update direto)
                    r = client.put(
                        f"/api/v1/graphs/{gid}",
                        json={"nodes": [{"id": "B"}], "edges": []},
                    )
                    assert r.status_code == 200
                    assert _graph_row(gid)["nodes"] == [{"id": "B"}]
                # sala esvaziou → flush; cache_ts < updated_at da linha → PULA
            time.sleep(0.3)
        assert _graph_row(gid)["nodes"] == [{"id": "B"}]
        # sem auditoria de collab-persist: a única escrita foi a REST (middleware)
        assert _collab_audit(gid) == []
