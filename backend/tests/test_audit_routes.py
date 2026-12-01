"""F3 (revisão de regressão) — IDOR nas rotas de auditoria: terceiro usuário
→ 404 pt-BR "Grafo não encontrado" (get_graph_or_404); dono → 200."""

import contextlib
import uuid

from fastapi.testclient import TestClient

from app.main import app

OTHER_USER_PASSWORD = "SecurePass7"


@contextlib.contextmanager
def _other_user_session():
    username = f"aud{uuid.uuid4().hex[:8]}"
    client = TestClient(app)
    with client:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "username": username,
                "email": f"{username}@archia.test",
                "password": OTHER_USER_PASSWORD,
                "phone": "+5511900005555",
                "birth_date": "1990-05-05",
            },
        )
        assert reg.status_code in (200, 201), reg.text
        login = client.post("/api/v1/auth/login", json={"username": username, "password": OTHER_USER_PASSWORD})
        assert login.status_code == 200, login.text
        yield client


def test_audit_idor_third_party_404_pt_br(client):
    gid = client.post("/api/v1/graphs", json={"name": "A", "nodes": [], "edges": []}).json()["id"]
    with _other_user_session() as other:
        listing = other.get(f"/api/v1/audit/{gid}")
        assert listing.status_code == 404
        assert listing.json()["detail"] == "Grafo não encontrado"
        count = other.get(f"/api/v1/audit/{gid}/count")
        assert count.status_code == 404
        assert count.json()["detail"] == "Grafo não encontrado"
    # Dono continua com acesso.
    assert client.get(f"/api/v1/audit/{gid}").status_code == 200
    assert client.get(f"/api/v1/audit/{gid}/count").status_code == 200
