"""R10/R11 — share de GRAFO IDOR-safe + share de PROJETO morta (removida).

Cobre o contrato d do plano:

- create/revoke de share de grafo: dono → 200/204; terceiro → 404 pt-BR
  (IDOR — sem vazar existência); anônimo → 401.
- revoke idempotente (token None → segue None, 204 nas duas vezes).
- GET /api/v1/share/{token} (público): 200 shape ok; token desconhecido →
  404 pt-BR; token curto (<8 chars) → 400; 31ª chamada na janela → 429 com
  `Retry-After: 60` (limiter IP `rate_limit_share`, bucket `share:{ip}`).
- R11: `GET /api/v1/projects/{id}/share-url` REMOVIDA (404 na rota antiga)
  e o update do projeto NUNCA mais emite `share_token` (is_public toggle).

Fixtures de 2º usuário seguem o padrão de tests/test_threat_routes.py.
"""

import contextlib
import uuid

from fastapi.testclient import TestClient

from app.main import app

OTHER_USER_PASSWORD = "SecurePass9"
OTHER_USER_BIRTH = "1990-03-03"


@contextlib.contextmanager
def _other_user_session():
    username = f"u{uuid.uuid4().hex[:8]}"
    client = TestClient(app)
    with client:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "username": username,
                "email": f"{username}@archia.test",
                "password": OTHER_USER_PASSWORD,
                "phone": "+5511900004444",
                "birth_date": OTHER_USER_BIRTH,
            },
        )
        assert reg.status_code in (200, 201), reg.text
        login = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": OTHER_USER_PASSWORD},
        )
        assert login.status_code == 200, login.text
        yield client


def _create_graph(client: TestClient) -> str:
    resp = client.post(
        "/api/v1/graphs",
        json={
            "name": "Share A3",
            "context": "",
            "nodes": [{"id": "n1", "data": {"kind": "free-rectangle", "label": "A"}}],
            "edges": [],
        },
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


# ---------------------------------------------------------------------------
# R10 — IDOR em create/revoke (write=True via get_graph_or_404).
# ---------------------------------------------------------------------------


def test_create_and_revoke_owner_ok(client):
    gid = _create_graph(client)
    created = client.post(f"/api/v1/share/graphs/{gid}")
    assert created.status_code == 200, created.text
    token = created.json()["share_token"]
    assert token and created.json()["read_only"] is True

    revoked = client.delete(f"/api/v1/share/graphs/{gid}")
    assert revoked.status_code == 204
    # Token morto depois do revoke.
    assert client.get(f"/api/v1/share/{token}").status_code == 404


def test_create_revoke_third_party_404_no_existence_leak(client):
    gid = _create_graph(client)
    with _other_user_session() as other:
        assert other.post(f"/api/v1/share/graphs/{gid}").status_code == 404
        body = other.delete(f"/api/v1/share/graphs/{gid}")
        assert body.status_code == 404
        # 404 genérico pt-BR — não vaza que o grafo existe (IDOR-safe).
        assert other.post(f"/api/v1/share/graphs/{gid}").json()["detail"] == "Grafo não encontrado"
    # Dono continua tendo acesso (a falha do terceiro não afetou o dono).
    assert client.post(f"/api/v1/share/graphs/{gid}").status_code == 200


def test_create_revoke_anonymous_401(anonymous_client):
    gid = uuid.uuid4().hex[:36]
    assert anonymous_client.post(f"/api/v1/share/graphs/{gid}").status_code == 401
    assert anonymous_client.delete(f"/api/v1/share/graphs/{gid}").status_code == 401


def test_revoke_is_idempotent(client):
    gid = _create_graph(client)
    client.post(f"/api/v1/share/graphs/{gid}")
    assert client.delete(f"/api/v1/share/graphs/{gid}").status_code == 204
    # Token já None → segue None, ainda 204 (sem erro).
    assert client.delete(f"/api/v1/share/graphs/{gid}").status_code == 204


# ---------------------------------------------------------------------------
# R10 — GET /api/v1/share/{token} (público + limiter IP).
# ---------------------------------------------------------------------------


def test_get_shared_graph_200_shape(client):
    gid = _create_graph(client)
    token = client.post(f"/api/v1/share/graphs/{gid}").json()["share_token"]
    resp = client.get(f"/api/v1/share/{token}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == gid
    assert body["read_only"] is True
    assert isinstance(body["nodes"], list) and body["nodes"][0]["id"] == "n1"
    assert isinstance(body["edges"], list)


def test_get_unknown_token_404_ptbr(anonymous_client):
    resp = anonymous_client.get("/api/v1/share/nao-existe-token-123")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Grafo compartilhado não encontrado"


def test_get_short_token_400(anonymous_client):
    resp = anonymous_client.get("/api/v1/share/abc")
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Token inválido"


def test_get_rate_limit_429_retry_after(client):
    """Limiter IP `share:` (30/60s) — 31ª chamada na janela → 429 + Retry-After: 60.

    GET é público (sem auth); o TestClient sempre sai do mesmo IP (127.0.0.1),
    então as 30 chamadas alimentam o bucket `share:{ip}`.
    """
    gid = _create_graph(client)
    token = client.post(f"/api/v1/share/graphs/{gid}").json()["share_token"]
    url = f"/api/v1/share/{token}"
    for _ in range(30):
        assert client.get(url).status_code == 200
    denied = client.get(url)
    assert denied.status_code == 429
    assert denied.headers.get("retry-after") == "60"
    assert denied.json()["detail"].startswith("Too many attempts")


# ---------------------------------------------------------------------------
# R11 — share de PROJETO morta: rota removida + token nunca mais escrito.
# ---------------------------------------------------------------------------


def _create_project(client: TestClient, is_public: bool) -> dict:
    resp = client.post(
        "/api/v1/projects",
        json={"name": "Proj A3", "is_public": is_public, "project_kind": "free"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_project_share_url_route_removed(client):
    project = _create_project(client, is_public=True)
    # Rota antiga sumiu do OpenAPI: GET → 404 de rota inexistente.
    resp = client.get(f"/api/v1/projects/{project['id']}/share-url")
    assert resp.status_code == 404
    spec = app.openapi()
    assert "/api/v1/projects/{project_id}/share-url" not in spec["paths"]


def test_project_create_public_does_not_mint_share_token(client):
    project = _create_project(client, is_public=True)
    assert project["is_public"] is True
    # R11 — coluna fica (inofensiva), mas o backend NUNCA mais grava token.
    assert project["share_token"] is None
    private = _create_project(client, is_public=False)
    assert private["share_token"] is None


def test_project_update_is_public_toggle_no_token(client):
    project = _create_project(client, is_public=False)
    pid = project["id"]
    for flag in (True, False, True):
        resp = client.put(f"/api/v1/projects/{pid}", json={"is_public": flag})
        assert resp.status_code == 200, resp.text
        assert resp.json()["is_public"] is flag
        assert resp.json()["share_token"] is None


def test_senior_role_can_create_and_revoke_share_of_other_user_graph(client):
    """T4 — papel senior (can_edit_graph via _graph_helpers) cria/revoga
    share de grafo de outro dono: 200/204."""
    gid = _create_graph(client)
    with _other_user_session() as other:
        me = other.get("/api/v1/auth/me").json()
        from app.database import SessionLocal
        from app.models.user import User

        with SessionLocal() as db:
            u = db.get(User, int(me["id"]))
            u.role = "senior"
            db.commit()
        created = other.post(f"/api/v1/share/graphs/{gid}")
        assert created.status_code == 200, created.text
        token = created.json()["share_token"]
        assert token
        revoked = other.delete(f"/api/v1/share/graphs/{gid}")
        assert revoked.status_code == 204
        # Token morto — até o dono não recria sem novo POST.
        assert client.get(f"/api/v1/share/{token}").status_code == 404
