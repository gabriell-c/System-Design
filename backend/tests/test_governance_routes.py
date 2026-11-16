"""R2/R3/R13 — rotas de governança & compliance (`app/routes/governance.py`).

Cobre as 8 rotas: GET consistency/policy/raci/adrs, POST adrs, GET slo e
POST benchmark (grafo). Dono 200 com shape exato; terceiro → 404 (IDOR,
pt-BR "Projeto/Grafo não encontrado"); anônimo → 401; POST adrs: upsert
por key (o que subiu, desce), 422 pt-BR (título >200, >50 ADRs,
consequences >20 itens, item >500), 400 lista vazia; benchmark clamp
50..2000; 429 + Retry-After (limiter `governance` 30/60s); e filesystem
NÃO tocado (sem diretório novo de ADRs no working tree para o projeto).
"""

import contextlib
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app

# Shape exato das respostas (contratos R2/R13).
CONSISTENCY_TOP_KEYS = {"ok", "issues", "graph_count"}
POLICY_TOP_KEYS = {"ok", "findings"}
RACI_TOP_KEYS = {"roles", "rows"}
RACI_ROW_KEYS = {"component", "accountable", "responsible", "consulted", "informed", "graph_id", "graph_name"}
ADRS_TOP_KEYS = {"adrs", "count"}
ADR_RECORD_KEYS = {"id", "key", "slug", "title", "status", "context", "decision", "consequences"}
POST_ADRS_TOP_KEYS = {"count", "ids"}
SLO_TOP_KEYS = {"services", "error_budget"}

# Um nó de catálogo → linha RACI real (não fallback) e sem findings de PII.
GOV_NODES = [
    {"id": "n1", "data": {"kind": "backend", "label": "API", "catalogId": "be-fastapi"}},
]

# ADR de referência para os testes de POST/GET adrs.
ONE_ADR = {"id": "ADR-001", "title": "Usar FastAPI", "status": "accepted",
           "context": "API", "decision": "FastAPI", "consequences": ["async"]}


def _create_project(client: TestClient, name: str = "GovProj") -> str:
    resp = client.post("/api/v1/projects", json={"name": name, "context": "gov"})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _create_graph(client: TestClient, project_id: str | None = None, name: str = "GovGraph") -> str:
    body: dict = {"name": name, "nodes": GOV_NODES, "edges": []}
    if project_id:
        body["project_id"] = project_id
    resp = client.post("/api/v1/graphs", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


# ---------------------------------------------------------------------------
# 2º usuário (não-dono) — mesmo padrão de tests/test_threat_routes.py.
# ---------------------------------------------------------------------------

_OTHER_USER_PASSWORD = "SecurePass7"
_OTHER_USER_BIRTH = "1990-07-07"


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
                "password": _OTHER_USER_PASSWORD,
                "phone": "+5511900007777",
                "birth_date": _OTHER_USER_BIRTH,
            },
        )
        assert reg.status_code in (200, 201), reg.text
        login = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": _OTHER_USER_PASSWORD},
        )
        assert login.status_code == 200, login.text
        yield client


# ---------------------------------------------------------------------------
# GET consistency / policy / raci — shape exato + 404 pt-BR + 401.
# ---------------------------------------------------------------------------


def test_consistency_200_shape(client):
    pid = _create_project(client)
    _create_graph(client, pid)
    resp = client.get(f"/api/v1/projects/{pid}/consistency")
    assert resp.status_code == 200
    payload = resp.json()
    assert set(payload.keys()) == CONSISTENCY_TOP_KEYS
    # Projeto nasce com diagramas auto-criados + o grafo do teste:
    # `graph_count` conta todos; issues é lista (nó de catálogo só no meu
    # grafo → a auto-criação vazio gera issue real, sem assertar o conteúdo).
    assert isinstance(payload["issues"], list)
    assert payload["graph_count"] >= 2


def test_policy_200_shape(client):
    pid = _create_project(client)
    _create_graph(client, pid)
    resp = client.get(f"/api/v1/projects/{pid}/policy")
    assert resp.status_code == 200
    payload = resp.json()
    assert set(payload.keys()) == POLICY_TOP_KEYS
    assert isinstance(payload["findings"], list)
    assert payload["ok"] == (len(payload["findings"]) == 0)


def test_raci_200_shape(client):
    pid = _create_project(client)
    gid = _create_graph(client, pid)
    resp = client.get(f"/api/v1/projects/{pid}/raci")
    assert resp.status_code == 200
    payload = resp.json()
    assert set(payload.keys()) == RACI_TOP_KEYS
    assert payload["roles"] == ["Accountable", "Responsible", "Consulted", "Informed"]
    assert len(payload["rows"]) == 1
    row = payload["rows"][0]
    assert set(row.keys()) == RACI_ROW_KEYS
    # R6: linhas carregam graph_id/graph_name (o front linka a linha ao grafo).
    assert row["graph_id"] == gid
    assert row["graph_name"] == "GovGraph"
    # Sem sufixos inventados: accountable == responsible (mesmo time).
    assert row["accountable"] == row["responsible"]


# ---------------------------------------------------------------------------
# POST /projects/{id}/adrs — R13: upsert por key, round-trip, 422/400.
# ---------------------------------------------------------------------------


def test_post_adrs_200_roundtrip_and_upsert(client):
    pid = _create_project(client)
    url = f"/api/v1/projects/{pid}/adrs"
    resp = client.post(url, json={"adrs": [ONE_ADR]})
    assert resp.status_code == 200
    payload = resp.json()
    assert set(payload.keys()) == POST_ADRS_TOP_KEYS
    # Sem caminho de filesystem na resposta — só slugs.
    assert payload == {"count": 1, "ids": ["adr-001"]}

    got = client.get(url).json()
    assert set(got.keys()) == ADRS_TOP_KEYS
    assert got["count"] == 1
    record = got["adrs"][0]
    assert set(record.keys()) == ADR_RECORD_KEYS
    # "O que subiu, desce": id submetido volta intacto.
    assert record["id"] == "ADR-001"
    assert record["key"] == "adr-001"
    assert record["consequences"] == ["async"]

    # Upsert por key: re-salvar com a MESMA `key` atualiza (não duplica).
    # Semântica do contrato: `key` presente → slug/id efetivo vira a key —
    # o id submetido ("ADR-002") não sobrescreve a key estável; a evidência
    # do upsert é o registro único com o título atualizado.
    resp2 = client.post(url, json={"adrs": [
        {"id": "ADR-002", "key": "adr-001", "title": "Usar FastAPI v2"},
    ]})
    assert resp2.status_code == 200
    assert resp2.json() == {"count": 1, "ids": ["adr-001"]}
    got2 = client.get(url).json()
    assert got2["count"] == 1
    assert got2["adrs"][0]["key"] == "adr-001"
    assert got2["adrs"][0]["title"] == "Usar FastAPI v2"


def test_post_adrs_422_validation(client):
    pid = _create_project(client)
    url = f"/api/v1/projects/{pid}/adrs"
    # title > 200 → 422 (Pydantic).
    assert client.post(url, json={"adrs": [{"title": "x" * 201}]}).status_code == 422
    # 51 ADRs → 422 pt-BR (handler, máx. 50 por requisição).
    resp = client.post(url, json={"adrs": [{"id": f"A-{i}"} for i in range(51)]})
    assert resp.status_code == 422
    assert "máx. 50 ADRs por requisição" in resp.json()["detail"]
    # consequences com 21 itens → 422 (Field(max_length=20)).
    assert client.post(url, json={"adrs": [{"id": "A", "consequences": ["c"] * 21}]}).status_code == 422
    # item de consequence > 500 chars → 422 pt-BR (model_validator).
    resp = client.post(url, json={"adrs": [{"id": "A", "consequences": ["x" * 501]}]})
    assert resp.status_code == 422


def test_post_adrs_400_empty_list(client):
    pid = _create_project(client)
    resp = client.post(f"/api/v1/projects/{pid}/adrs", json={"adrs": []})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Nenhum ADR informado"


def test_post_adrs_boundaries_200(client):
    pid = _create_project(client)
    url = f"/api/v1/projects/{pid}/adrs"
    # Limites exatos passam: 50 ADRs, 20 consequences de 500 chars, title 200.
    ok_body = {"adrs": [
        {"id": f"A-{i}", "title": "y" * 200, "consequences": ["z" * 500] * 20}
        for i in range(50)
    ]}
    resp = client.post(url, json=ok_body)
    assert resp.status_code == 200
    assert resp.json()["count"] == 50


# ---------------------------------------------------------------------------
# IDOR (R2): terceiro → 404 em TODAS as 8 rotas, pt-BR; dono mantém acesso.
# ---------------------------------------------------------------------------


def test_governance_cross_user_404_idor(client):
    pid = _create_project(client)
    gid = _create_graph(client, pid)
    with _other_user_session() as other:
        assert other.get(f"/api/v1/projects/{pid}/consistency").status_code == 404
        policy = other.get(f"/api/v1/projects/{pid}/policy")
        assert policy.status_code == 404
        assert policy.json()["detail"] == "Projeto não encontrado"
        assert other.get(f"/api/v1/projects/{pid}/raci").status_code == 404
        assert other.get(f"/api/v1/projects/{pid}/adrs").status_code == 404
        assert other.post(f"/api/v1/projects/{pid}/adrs", json={"adrs": [ONE_ADR]}).status_code == 404
        slo = other.get(f"/api/v1/graphs/{gid}/slo")
        assert slo.status_code == 404
        assert slo.json()["detail"] == "Grafo não encontrado"
        assert other.post(f"/api/v1/graphs/{gid}/benchmark").status_code == 404
    # O dono continua com acesso.
    assert client.get(f"/api/v1/projects/{pid}/policy").status_code == 200
    assert client.get(f"/api/v1/graphs/{gid}/slo").status_code == 200


# ---------------------------------------------------------------------------
# 401 anônimo.
# ---------------------------------------------------------------------------


def test_governance_anonymous_401(anonymous_client):
    pid = uuid.uuid4().hex[:36]
    gid = uuid.uuid4().hex[:36]
    for url in (
        f"/api/v1/projects/{pid}/consistency",
        f"/api/v1/projects/{pid}/policy",
        f"/api/v1/projects/{pid}/raci",
        f"/api/v1/projects/{pid}/adrs",
        f"/api/v1/graphs/{gid}/slo",
    ):
        assert anonymous_client.get(url).status_code == 401
    assert anonymous_client.post(f"/api/v1/projects/{pid}/adrs", json={"adrs": [ONE_ADR]}).status_code == 401
    assert anonymous_client.post(f"/api/v1/graphs/{gid}/benchmark").status_code == 401


# ---------------------------------------------------------------------------
# SLO / benchmark — shape + clamp de target_nodes (50..2000).
# ---------------------------------------------------------------------------


def test_slo_200_shape(client):
    gid = _create_graph(client)
    resp = client.get(f"/api/v1/graphs/{gid}/slo")
    assert resp.status_code == 200
    payload = resp.json()
    assert set(payload.keys()) == SLO_TOP_KEYS
    assert "slo_availability_pct" in payload["error_budget"]


def test_benchmark_200_clamps_target_nodes(client):
    gid = _create_graph(client)
    url = f"/api/v1/graphs/{gid}/benchmark"
    resp = client.post(url, params={"target_nodes": 500})
    assert resp.status_code == 200
    assert resp.json()["target_nodes"] == 500
    assert client.post(url, params={"target_nodes": 5}).json()["target_nodes"] == 50
    assert client.post(url, params={"target_nodes": 99999}).json()["target_nodes"] == 2000


# ---------------------------------------------------------------------------
# 429 + Retry-After — limiter `governance` 30/60s (a 31ª chamada cai).
# ---------------------------------------------------------------------------


def test_policy_rate_limit_429_retry_after(client):
    pid = _create_project(client)
    _create_graph(client, pid)
    url = f"/api/v1/projects/{pid}/policy"
    for _ in range(30):
        assert client.get(url).status_code == 200
    denied = client.get(url)
    assert denied.status_code == 429
    assert denied.headers.get("retry-after") == "60"
    assert denied.json()["detail"].startswith("Too many attempts")


# ---------------------------------------------------------------------------
# R1: ADRs foram para o banco — filesystem NÃO é tocado.
# ---------------------------------------------------------------------------


def test_post_adrs_filesystem_untouched(client):
    pid = _create_project(client)
    resp = client.post(f"/api/v1/projects/{pid}/adrs", json={"adrs": [ONE_ADR]})
    assert resp.status_code == 200
    # Repo root = parents de backend/tests → nenhum dir de ADRs ({pid})
    # novo no working tree (o armazenamento migrou para o banco).
    adr_root = Path(__file__).resolve().parents[2] / "docs" / "adr"
    assert not (adr_root / pid).exists()
