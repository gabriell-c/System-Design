"""Feature "Doc viva + IaC" (A1) — live_doc (R1–R5) + iac_generator (R7) + rotas wiki (R6).

TDD: tests de service (puros, sem client) e de rota. Os asserts de rota
`GET /graphs/{id}/doc` SAÍRAM de `test_resilience.py` (rota movida para
`routes/wiki.py` — MESMO caminho, PATH API invariante). `test_resilience.py`
mantém o teste de service `test_live_doc_anchors` (contrato estável).

Contratos testados aqui (plan "Doc viva + IaC"):
- R1: markdown SEM `{#`; âncoras de componente em HTML puro `<a id="node-x">`;
  fluxos não auto-linkam `#edge-{eid}` (só pontas ancoradas); `anchors`
  continua node→`node-{id}`.
- R2: `owner_team` kwarg → linha única de Owner na seção Contexto; kind
  ausente → "componente".
- R3: NFR rico (espelho export.ts feature 9): p99 c/ fallback
  `slo_latency_p99_ms ?? latency_p99_ms`, ambientes por flag, data_governance.
- R4: comentários abertos (resolvidos fora; autor pré-@; sem seção vazia).
- R5: `pii_count` + nota PII na seção Contexto.
- R7: `generate_iac` — files em TEXT (HCL/TS), S3 sem `acl` deprecada,
  `var.vpc_id` (fim do fantasma), dedup `_2`/`_3`, `unmapped` explícito,
  README-scaffold.md com warning pt-BR; CDK com imports só dos construtos
  gerados e `k8s_version` entre aspas.
- R6: rotas /doc e /iac — 200 shape, 401, IDOR 404, 422 pt-BR (format),
  429 (wiki 60/60s; iac 30/60s).
"""

import contextlib
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.iac_generator import IAC_WARNING, generate_iac
from app.services.live_doc import build_live_doc

# ---------------------------------------------------------------------------
# Fixtures de grafo (shape idêntico ao _chain_graph de test_resilience.py)
# ---------------------------------------------------------------------------


def _wiki_nodes():
    return [
        {"id": "api", "data": {"kind": "backend", "label": "API", "tech": "FastAPI", "catalogId": "be-fastapi"}},
        {"id": "db", "data": {"label": "DB", "catalogId": "db-postgres"}},
        {"id": "zone", "data": {"kind": "zone", "label": "Zona"}},
    ]


def _wiki_edges():
    return [
        {"id": "e1", "source": "api", "target": "db", "data": {"label": "dados", "flowKind": "data"}},
        {"id": "e2", "source": "api", "target": "ghost", "data": {"flowKind": "sync"}},
    ]


# ---------------------------------------------------------------------------
# R1 — GFM-saf: sem `{#}`, âncoras HTML, fluxos só com pontas, contrato anchors
# ---------------------------------------------------------------------------


def test_live_doc_no_junk_anchors():
    """R1: NENHUMA ocorrência de `{#` (âncoras Setext viram lixo visível em GFM)."""
    doc = build_live_doc("Test", _wiki_nodes(), _wiki_edges())
    assert "{#" not in doc["markdown"]


def test_live_doc_html_component_anchors():
    """R1: âncora de componente = HTML puro ANTES do heading; zona/block fora."""
    doc = build_live_doc("Test", _wiki_nodes(), _wiki_edges())
    md = doc["markdown"]
    assert '<a id="node-api"></a>' in md
    assert '<a id="node-db"></a>' in md
    assert "node-zone" not in md


def test_live_doc_flows_link_endpoints_only():
    """R1: linha de fluxo NÃO contém `#edge-`; ponta com âncora vira link,
    ponta sem âncora fica texto puro."""
    doc = build_live_doc("Test", _wiki_nodes(), _wiki_edges())
    md = doc["markdown"]
    assert "#edge-" not in md
    assert "- dados: [api](#node-api) → [db](#node-db)" in md
    assert "- sync: [api](#node-api) → ghost" in md


def test_live_doc_flow_protocol_suffix():
    nodes = [{"id": "a", "data": {"label": "A"}}]
    edges = [{"id": "e", "source": "a", "target": "a2", "data": {"flowKind": "http", "protocol": "TCP"}}]
    md = build_live_doc("T", nodes, edges)["markdown"]
    assert "- http: [a](#node-a) → a2 `TCP`" in md


def test_live_doc_anchors_contract_stable():
    """Contrato (estável p/ front): `anchors` só nodes → `node-{id}`; edges
    não entram (fluxos não têm âncora própria)."""
    doc = build_live_doc("Test", _wiki_nodes(), _wiki_edges())
    assert doc["anchors"] == {"api": "node-api", "db": "node-db"}
    assert doc["updated_at"]


def test_live_doc_gfm_section_anchors():
    """R1: headings de seção usam auto-anchor GFM — o índice linka `#contexto`."""
    md = build_live_doc("Test", _wiki_nodes(), _wiki_edges())["markdown"]
    assert "(#contexto)" in md
    assert "(#nfrs)" in md


# ---------------------------------------------------------------------------
# R2 — owner único no grafo + kind default "componente"
# ---------------------------------------------------------------------------


def test_live_doc_owner_team_in_context():
    doc = build_live_doc("Test", _wiki_nodes(), _wiki_edges(), owner_team="platform")
    md = doc["markdown"]
    assert "- **Owner:** platform" in md
    # Linha de owner vive na seção Contexto (entre o heading e a próxima seção).
    assert md.index("## Contexto") < md.index("- **Owner:** platform") < md.index("## Componentes")


def test_live_doc_no_owner_line_when_absent():
    doc = build_live_doc("Test", _wiki_nodes(), _wiki_edges())
    assert "Owner:" not in doc["markdown"]


def test_live_doc_per_node_owner_dead_read_removed():
    """R2: a leitura morta por nó saiu — `data.owner_team` do nó não vira linha."""
    nodes = [{"id": "x", "data": {"label": "X", "owner_team": "squad-x"}}]
    md = build_live_doc("T", nodes, [])["markdown"]
    assert "squad-x" not in md


def test_live_doc_kind_defaults_to_componente():
    nodes = [{"id": "db", "data": {"label": "DB"}}]  # sem `kind`
    md = build_live_doc("T", nodes, [])["markdown"]
    assert "- **Tipo:** componente" in md


# ---------------------------------------------------------------------------
# R3 — NFR rico (espelho do export.ts da feature 9)
# ---------------------------------------------------------------------------


def test_live_doc_rich_nfr():
    nfr = {
        "deadline_weeks": 8,
        "team_size": 4,
        "slo_latency_p99_ms": 250,
        "latency_p99_ms": 900,
        "environments": {
            "has_dev": False,
            "has_staging": True,
            "has_prod": True,
            "has_ci_cd": False,
            "has_backups": True,
            "has_monitoring_plan": False,
        },
        "data_governance": ["LGPD"],
    }
    md = build_live_doc("T", [], [], nfr=nfr)["markdown"]
    assert "- Prazo: 8 semanas" in md
    assert "- Time: 4" in md
    assert "- Latência p99 (SLO): 250 ms" in md  # slo tem precedência (??)
    assert "- Ambientes: staging, prod, backups" in md
    assert "- Governança: LGPD" in md
    assert "_NFRs não preenchidos._" not in md


def test_live_doc_p99_fallback_latency_when_no_slo():
    md = build_live_doc("T", [], [], nfr={"latency_p99_ms": 900})["markdown"]
    assert "- Latência p99 (SLO): 900 ms" in md


def test_live_doc_nfr_empty_flag_check():
    """R3: 'vazio' decidido por flag — sem `lines.index` (que quebrava)."""
    md = build_live_doc("T", [], [], nfr={})["markdown"]
    assert "_NFRs não preenchidos._" in md
    md2 = build_live_doc("T", [], [], nfr={"users_per_day": 1000})["markdown"]
    assert "_NFRs não preenchidos._" not in md2


# ---------------------------------------------------------------------------
# R4 — comentários abertos (resolvidos fora; autor pré-@; sem seção vazia)
# ---------------------------------------------------------------------------


def _open_comment_fixture():
    return [
        {"author": "ana@archia.test", "text": "ver SLA", "created_at": "2026-01-01T00:00:00Z", "resolved": False},
        {"author": "bob", "text": "revisar", "created_at": "2026-01-02T00:00:00Z", "resolved": False},
        {"author": "carla@archia.test", "text": "fechado", "created_at": "2026-01-03T00:00:00Z", "resolved": True},
    ]


def test_live_doc_open_comments_section():
    doc = build_live_doc("T", [], [], open_comments=_open_comment_fixture())
    md = doc["markdown"]
    assert "## Comentários abertos" in md
    assert "- **ana**: ver SLA" in md
    assert "- **bob**: revisar" in md
    assert "carla" not in md  # resolvido fica fora


def test_live_doc_no_comments_section_when_empty():
    md = build_live_doc("T", [], [])["markdown"]
    assert "Comentários abertos" not in md


# ---------------------------------------------------------------------------
# R5 — PII no doc
# ---------------------------------------------------------------------------


def _pii_nodes():
    return [
        {"id": "a", "data": {"label": "A", "piiSensitivity": "high"}},
        {"id": "b", "data": {"label": "B", "piiSensitivity": "none"}},
        {"id": "c", "data": {"label": "C"}},
        {"id": "d", "data": {"label": "D", "piiSensitivity": "NONE"}},
    ]


def test_live_doc_pii_count_and_note():
    doc = build_live_doc("T", _pii_nodes(), [])
    assert doc["pii_count"] == 1
    md = doc["markdown"]
    assert "Este documento contém 1 dado(s) PII marcado(s) — revise antes de compartilhar." in md


def test_live_doc_pii_count_default_zero():
    assert build_live_doc("T", _wiki_nodes(), _wiki_edges())["pii_count"] == 0


# ---------------------------------------------------------------------------
# R7 — iac_generator: generate_iac (files em TEXT, unmapped, dedup, warning)
# ---------------------------------------------------------------------------


def _tf_nodes():
    return [
        {"id": "assets", "data": {"kind": "storage", "label": "Assets", "catalogId": "cloud-aws-s3"}},
        {"id": "sgweb", "data": {"kind": "security", "label": "SG Web", "catalogId": "sec-sg"}},
        {"id": "cb", "data": {"kind": "pattern", "label": "Circuit Breaker", "catalogId": "pat-circuit-breaker"}},
    ]


def test_iac_tf_result_shape():
    result = generate_iac(_tf_nodes(), [], "tf")
    assert set(result) == {"format", "files", "unmapped", "notes", "warning"}
    assert result["format"] == "tf"
    assert set(result["files"]) == {"main.tf", "variables.tf", "README-scaffold.md"}
    assert result["warning"] == IAC_WARNING


def test_iac_tf_s3_public_access_block_no_acl():
    main = generate_iac(_tf_nodes(), [], "tf")["files"]["main.tf"]
    assert 'resource "aws_s3_bucket" "assets"' in main
    assert "public_access_block_config" in main
    assert "block_public_acls = true" in main
    assert "acl =" not in main  # fim do `acl = "private"` deprecado


def test_iac_tf_sg_uses_var_vpc_id():
    files = generate_iac(_tf_nodes(), [], "tf")["files"]
    assert "vpc_id = var.vpc_id" in files["main.tf"]
    assert 'variable "vpc_id"' in files["variables.tf"]


def test_iac_tf_name_dedup_suffixes():
    nodes = [
        {"id": "1", "data": {"label": "Api", "catalogId": "cloud-aws-s3"}},
        {"id": "2", "data": {"label": "Api", "catalogId": "cloud-aws-s3"}},
        {"id": "3", "data": {"label": "Api", "catalogId": "cloud-aws-s3"}},
    ]
    main = generate_iac(nodes, [], "tf")["files"]["main.tf"]
    assert 'resource "aws_s3_bucket" "api"' in main
    assert 'resource "aws_s3_bucket" "api_2"' in main
    assert 'resource "aws_s3_bucket" "api_3"' in main


def test_iac_tf_unmapped_lists_out_of_catalog():
    """R7e: TODO nó com catalogId fora do mapa entra em `unmapped`
    (fim do `continue` silencioso) + 1 linha de nota por categoria."""
    result = generate_iac(_tf_nodes(), [], "tf")
    assert result["unmapped"] == [{"catalog_id": "pat-circuit-breaker", "label": "Circuit Breaker"}]
    assert any("fora do catálogo" in note for note in result["notes"])


def test_iac_tf_unmapped_empty_when_all_mapped():
    nodes = [{"id": "s", "data": {"label": "Assets", "catalogId": "cloud-aws-s3"}}]
    assert generate_iac(nodes, [], "tf")["unmapped"] == []


def test_iac_tf_readme_scaffold_warning_ptbr():
    readme = generate_iac(_tf_nodes(), [], "tf")["files"]["README-scaffold.md"]
    assert IAC_WARNING in readme
    assert "pat-circuit-breaker" in readme


def test_iac_cdk_s3_only_imports_used_constructs():
    """R7a: imports TS válidos SOMENTE dos construtos gerados — grafo só-S3
    não importa eks/lambda (fim do set/imports mortos do código antigo)."""
    nodes = [{"id": "s", "data": {"label": "Assets", "catalogId": "cloud-aws-s3"}}]
    result = generate_iac(nodes, [], "cdk")
    assert set(result["files"]) == {"stack.ts"}
    ts = result["files"]["stack.ts"]
    assert 'import * as s3 from "aws-cdk-lib/aws-s3";' in ts
    assert "aws-cdk-lib/aws-eks" not in ts
    assert "aws-cdk-lib/aws-lambda" not in ts
    assert "extends cdk.Stack" in ts
    assert 'new s3.Bucket(this, "Assets"' in ts
    assert result["unmapped"] == []


def test_iac_cdk_eks_version_quoted_and_vpc_const():
    """R7a: `k8s_version` entre aspas (TS string) e `vpc` como variável do
    construtor (fim do `vpc` indefinido do código antigo)."""
    nodes = [{"id": "k", "data": {"label": "EKS", "catalogId": "cloud-aws-eks", "config": {"k8s_version": "1.30"}}}]
    ts = generate_iac(nodes, [], "cdk")["files"]["stack.ts"]
    assert 'eks.Version.of("1.30")' in ts
    assert 'import * as ec2 from "aws-cdk-lib/aws-ec2";' in ts
    assert 'const vpc = new ec2.Vpc(this, "Vpc", {});' in ts
    assert "new eks.Cluster(this, " in ts


def test_iac_cdk_default_k8s_version():
    nodes = [{"id": "k", "data": {"label": "EKS", "catalogId": "cloud-aws-eks"}}]
    ts = generate_iac(nodes, [], "cdk")["files"]["stack.ts"]
    assert 'eks.Version.of("1.28")' in ts


def test_iac_cdk_unmapped_when_no_construct():
    """Recursos sem construto CDK curado (ex.: RDS) são `unmapped` no cdk."""
    nodes = [{"id": "d", "data": {"label": "DB", "catalogId": "db-postgres"}}]
    result = generate_iac(nodes, [], "cdk")
    assert result["unmapped"] == [{"catalog_id": "db-postgres", "label": "DB"}]


def test_iac_invalid_format_raises():
    with pytest.raises(ValueError):
        generate_iac([], [], "pulumi")


# ---------------------------------------------------------------------------
# R6 — rotas wiki: /doc e /iac
# ---------------------------------------------------------------------------

_OTHER_USER_PASSWORD = "SecurePass1"
_OTHER_USER_BIRTH = "1990-01-01"


@contextlib.contextmanager
def _other_user_session():
    """Segundo usuário (não-dono) num TestClient próprio — mesmo padrão de
    tests/test_resilience.py::_other_user_session (IDOR)."""
    username = f"u{uuid.uuid4().hex[:8]}"
    client = TestClient(app)
    with client:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "username": username,
                "email": f"{username}@archia.test",
                "password": _OTHER_USER_PASSWORD,
                "phone": "+5511900001111",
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


def _wiki_graph(client, **extra) -> str:
    payload = {"name": "Wiki", "nodes": _wiki_nodes(), "edges": _wiki_edges()}
    payload.update(extra)
    graph = client.post("/api/v1/graphs", json=payload).json()
    return graph["id"]


def test_doc_route_200_shape(client):
    gid = _wiki_graph(client, owner_team="platform", nfr={"deadline_weeks": 8})
    resp = client.get(f"/api/v1/graphs/{gid}/doc")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"markdown", "anchors", "updated_at", "pii_count"}
    assert body["anchors"]["api"] == "node-api"
    assert body["pii_count"] == 0
    assert "- **Owner:** platform" in body["markdown"]
    assert "- Prazo: 8 semanas" in body["markdown"]


def test_doc_route_pii_count(client):
    nodes = _wiki_nodes() + [
        {"id": "pii", "data": {"label": "Dados", "catalogId": "db-dynamodb", "piiSensitivity": "high"}},
    ]
    gid = _wiki_graph(client, nodes=nodes)
    body = client.get(f"/api/v1/graphs/{gid}/doc").json()
    assert body["pii_count"] == 1
    assert "dado(s) PII marcado(s)" in body["markdown"]


def test_doc_route_open_comments_roundtrip(client):
    """R4 end-to-end: comentário aberto aparece na seção; resolvido some."""
    gid = _wiki_graph(client)
    created = client.post(f"/api/v1/graphs/{gid}/comments", json={"text": "ver o SLA"})
    assert created.status_code == 200
    cid = created.json()["id"]

    md = client.get(f"/api/v1/graphs/{gid}/doc").json()["markdown"]
    assert "## Comentários abertos" in md
    assert "ver o SLA" in md

    assert client.patch(f"/api/v1/graphs/{gid}/comments/{cid}", json={"resolved": True}).status_code == 200
    md2 = client.get(f"/api/v1/graphs/{gid}/doc").json()["markdown"]
    assert "Comentários abertos" not in md2


def test_doc_route_401_anonymous(anonymous_client):
    gid = uuid.uuid4().hex[:36]
    assert anonymous_client.get(f"/api/v1/graphs/{gid}/doc").status_code == 401
    assert anonymous_client.get(f"/api/v1/graphs/{gid}/iac").status_code == 401


def test_doc_route_idor_404(client):
    """IDOR (movido de test_resilience.py): grafo de terceiro → 404, nunca 200."""
    gid = _wiki_graph(client)
    with _other_user_session() as other:
        assert other.get(f"/api/v1/graphs/{gid}/doc").status_code == 404
        assert other.get(f"/api/v1/graphs/{gid}/iac").status_code == 404
    # O dono continua com acesso (caso legítimo intacto).
    assert client.get(f"/api/v1/graphs/{gid}/doc").status_code == 200


def test_doc_route_429_wiki_limiter_61st(client):
    """R6: limiter wiki 60/60s — a 61ª chamada de /doc cai em 429."""
    gid = _wiki_graph(client)
    for _ in range(60):
        assert client.get(f"/api/v1/graphs/{gid}/doc").status_code == 200
    last = client.get(f"/api/v1/graphs/{gid}/doc")
    assert last.status_code == 429
    assert last.headers.get("retry-after") == "60"


def test_iac_route_200_tf(client):
    gid = _wiki_graph(client)
    resp = client.get(f"/api/v1/graphs/{gid}/iac")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"format", "files", "unmapped", "notes", "warning"}
    assert body["format"] == "tf"
    assert set(body["files"]) == {"main.tf", "variables.tf", "README-scaffold.md"}
    assert isinstance(body["unmapped"], list)
    assert isinstance(body["notes"], list)
    assert "Scaffold automático" in body["warning"]


def test_iac_route_200_cdk(client):
    gid = _wiki_graph(client)
    body = client.get(f"/api/v1/graphs/{gid}/iac", params={"format": "cdk"}).json()
    assert set(body["files"]) == {"stack.ts"}
    assert 'import * as cdk from "aws-cdk-lib";' in body["files"]["stack.ts"]


def test_iac_route_invalid_format_422_ptbr(client):
    gid = _wiki_graph(client)
    resp = client.get(f"/api/v1/graphs/{gid}/iac", params={"format": "xyz"})
    assert resp.status_code == 422
    assert "deve ser 'tf' ou 'cdk'" in resp.json()["detail"]


def test_iac_route_429_iac_limiter_31st(client):
    """R6: limiter iac 30/60s — a 31ª geração cai em 429."""
    gid = _wiki_graph(client)
    for _ in range(30):
        assert client.get(f"/api/v1/graphs/{gid}/iac").status_code == 200
    last = client.get(f"/api/v1/graphs/{gid}/iac")
    assert last.status_code == 429
    assert last.headers.get("retry-after") == "60"



def test_iac_and_live_doc_500_nodes_shape():
    """T3 (regressão) — grafo de 500 nós (teto REST): shape coerente e
    sem explodir (dedup de sufixos + contagem exata de unmapped)."""
    from app.services.iac_generator import TF_CATALOG_MAP

    nodes = []
    catalogs = []
    for i in range(500):
        catalog = "cloud-aws-s3" if i % 3 == 0 else ("be-fastapi" if i % 3 == 1 else "pat-custom-x")
        catalogs.append(catalog)
        label = f"Svc{i % 40}"  # 40 labels repetidos → dedup de sufixos
        nodes.append({"id": str(i), "data": {"label": label, "catalogId": catalog, "kind": "backend"}})
    result = generate_iac(nodes, [], "tf")
    assert result["format"] == "tf"
    assert result["files"]["main.tf"]
    # unmapped exato: só catalogIds fora do TF_CATALOG_MAP
    expected = [c for c in catalogs if c not in TF_CATALOG_MAP]
    assert len(result["unmapped"]) == len(expected)
    assert "pat-custom-x" in {u["catalog_id"] for u in result["unmapped"]}
    main = result["files"]["main.tf"]
    assert "svc0_" in main  # sufixo de dedup para o label repetido
    doc = build_live_doc("big", nodes, [])
    assert len(doc["anchors"]) == 500
    assert doc["pii_count"] == 0


def test_iac_escapes_user_labels_and_config_values():
    """F5 (regressão S1) — valores do usuário com aspas/newline NÃO quebram
    o scaffold: newline vira a sequência literal de 2 chars `\\n`; o label
    com aspas nunca aparece cru dentro de um literal HCL/TS."""
    nodes = [
        {"id": "1", "data": {"label": 'App "X"', "catalogId": "cloud-aws-s3"}},
        {"id": "2", "data": {"label": "Lm", "catalogId": "cloud-aws-lambda", "config": {"handler": "a\nb"}}},
    ]
    main = generate_iac(nodes, [], "tf")["files"]["main.tf"]
    handler_line = next(l for l in main.splitlines() if "handler" in l)
    # `a\nb` com backslash+n literais (o _hcl_str faz a troca) e todo o
    # literal continua em UMA linha (fim de newline cru dentro do HCL):
    assert r"a\nb" in handler_line
    assert handler_line.strip().startswith('handler = "a') and handler_line.strip().endswith('b"')
    # label com aspas: slug do nome do recurso é seguro (sem `"` crua no nome)
    s3_line = next(l for l in main.splitlines() if "aws_s3_bucket" in l and "resource" in l)
    assert '"' not in s3_line.split('"')[1]  # o nome do recurso não contém aspas
    ts = generate_iac(nodes, [], "cdk")["files"]["stack.ts"]
    handler_ts = next(l for l in ts.splitlines() if "handler" in l)
    assert r"a\nb" in handler_ts  # mesmo escape no TS


def test_iac_tf_lambda_runtime_nonempty_fallback():
    """F5 — runtime vazio/ausente não gera constante vazia (ex.:
    `lambda.Runtime.`): o _cfg_str aplica o default nomeado."""
    nodes = [
        {"id": "l", "data": {"label": "L", "catalogId": "cloud-aws-lambda", "config": {"runtime": ""}}},
    ]
    main = generate_iac(nodes, [], "tf")["files"]["main.tf"]
    import re

    m = re.search(r'runtime = "([^"]*)"', main)
    assert m is not None and m.group(1) != ""

