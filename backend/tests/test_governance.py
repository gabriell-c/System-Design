"""Tests for governance, policy, SLO, benchmark services, ADR store (R1–R6).

Reescrita TDD da review P0.4.2: walk-up de zonas (ciclo não lança),
"layer" não é zona privada, 6 catálogos persistentes, db-sg por aresta/zona/
regras próprias, PII medium → warning, compliance declarado → escalada +
finding info, RACI agregada sem times inventados e ADRs no banco (upsert
por slug, fim de docs/adr no working tree).
"""

import pytest

from app.database import Base, SessionLocal, engine
from app.models.adr import AdrRecord
from app.models.graph import Project
from app.models.user import User
from app.schemas.graph import ProjectNfr
from app.services.adr_store import list_project_adrs, save_project_adrs
from app.services.benchmark import run_graph_benchmark
from app.services.diagram_consistency import analyze_project_consistency
from app.services.governance import (
    DEFAULT_RACI_ZONE_ACCOUNTABLE,
    MAX_RACI_ROWS,
    build_raci_matrix,
)
from app.services.policy import PERSISTENT_DB_CATALOG_IDS, evaluate_policies
from app.services.slo import compute_service_slos, error_budget_burn_rate

# ---------------------------------------------------------------- fixtures


@pytest.fixture()
def db():
    """Sessão com schema criado + 1 usuário/projeto (FKs ON no SQLite de teste)."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    session = SessionLocal()
    user = User(username="governance-tester", email="governance@archia.test", password_hash="x")
    session.add(user)
    session.flush()
    session.add(Project(id="proj-adr", owner_id=user.id, name="Projeto ADR"))
    session.add(Project(id="proj-adr-2", owner_id=user.id, name="Projeto ADR 2"))
    session.commit()
    yield session
    session.close()


# ------------------------------------------------------------- helpers p/ nodes


def _zone(node_id: str, zone_kind: str, parent_id: str | None = None) -> dict:
    node = {"id": node_id, "data": {"kind": "zone", "zoneKind": zone_kind, "label": zone_kind}}
    if parent_id:
        node["parentId"] = parent_id
    return node


def _db(
    node_id: str = "db1",
    catalog_id: str = "db-postgres",
    pii: str | None = None,
    rules: list | None = None,
    parent_id: str | None = None,
) -> dict:
    data: dict = {"kind": "database", "catalogId": catalog_id, "label": node_id}
    if pii:
        data["piiSensitivity"] = pii
    if rules:
        data["securityGroupRules"] = rules
    node = {"id": node_id, "data": data}
    if parent_id:
        node["parentId"] = parent_id
    return node


def _finding(findings: list[dict], policy_id: str) -> dict | None:
    return next((f for f in findings if f["policy_id"] == policy_id), None)


# ---------------------------------------------------------------- PII (R4.d/e)


def test_pii_high_in_public_zone_is_critical():
    nodes = [_zone("z-pub", "subnet_public"), _db(parent_id="z-pub", pii="high")]
    finding = _finding(evaluate_policies(nodes, []), "pii-private-kms")
    assert finding is not None
    assert finding["severity"] == "critical"
    assert finding["node_id"] == "db1"


def test_pii_nested_public_inside_boundary_walks_up_to_public():
    nodes = [
        _zone("z-bound", "security_boundary"),
        _zone("z-pub", "subnet_public", parent_id="z-bound"),
        _db(parent_id="z-pub", pii="restricted"),
    ]
    finding = _finding(evaluate_policies(nodes, []), "pii-private-kms")
    assert finding is not None
    assert finding["severity"] == "critical"


def test_pii_inside_security_boundary_is_silent():
    nodes = [_zone("z-bound", "security_boundary"), _db(parent_id="z-bound", pii="high")]
    assert _finding(evaluate_policies(nodes, []), "pii-private-kms") is None


def test_pii_inside_generic_layer_zone_is_flagged():
    # "layer" saiu de PRIVATE_ZONE_KINDS: não conta como zona privada.
    nodes = [_zone("z-layer", "layer"), _db(parent_id="z-layer", pii="high")]
    assert _finding(evaluate_policies(nodes, []), "pii-private-kms") is not None


def test_pii_medium_outside_private_zone_is_warning():
    nodes = [_zone("z-pub", "subnet_public"), _db(parent_id="z-pub", pii="medium")]
    finding = _finding(evaluate_policies(nodes, []), "pii-private-kms")
    assert finding is not None
    assert finding["severity"] == "warning"


def test_compliance_declared_escates_pii_and_adds_single_info_finding():
    nodes = [
        _zone("z-pub", "subnet_public"),
        _db(node_id="db1", parent_id="z-pub", pii="medium"),
        _db(node_id="db2", parent_id="z-pub", pii="high"),
    ]
    nfr = {"compliance": ["LGPD", "BACEN"]}
    findings = evaluate_policies(nodes, [], nfr=nfr)
    pii = [f for f in findings if f["policy_id"] == "pii-private-kms"]
    assert len(pii) == 2
    assert all(f["severity"] == "critical" for f in pii)  # medium escalou
    infos = [f for f in findings if f["policy_id"] == "compliance-declared"]
    assert len(infos) == 1
    assert infos[0]["severity"] == "info"
    assert "LGPD" in infos[0]["detail"] and "BACEN" in infos[0]["detail"]


def test_compliance_accepted_as_project_nfr_model():
    nodes = [_zone("z-pub", "subnet_public"), _db(parent_id="z-pub", pii="medium")]
    nfr = ProjectNfr(compliance=["LGPD"])
    findings = evaluate_policies(nodes, [], nfr=nfr)
    assert _finding(findings, "pii-private-kms")["severity"] == "critical"
    assert _finding(findings, "compliance-declared") is not None


def test_no_compliance_no_escalation_no_info_finding():
    nodes = [_zone("z-pub", "subnet_public"), _db(parent_id="z-pub", pii="medium")]
    findings = evaluate_policies(nodes, [], nfr={"compliance": []})
    assert _finding(findings, "pii-private-kms")["severity"] == "warning"
    assert _finding(findings, "compliance-declared") is None


# ------------------------------------------------------------- db-sg (R4.e)


def test_db_with_direct_sg_edge_is_satisfied():
    nodes = [_db(), {"id": "sg1", "data": {"kind": "security", "catalogId": "sec-sg", "label": "SG"}}]
    edges = [{"source": "db1", "target": "sg1"}]
    assert _finding(evaluate_policies(nodes, edges), "db-requires-sg") is None


def test_db_with_sg_in_same_zone_is_satisfied():
    nodes = [
        _zone("z-priv", "subnet_private"),
        _db(catalog_id="", parent_id="z-priv"),
        {"id": "sg1", "parentId": "z-priv", "type": "securityGroup", "data": {"catalogId": "sec-sg"}},
    ]
    assert _finding(evaluate_policies(nodes, []), "db-requires-sg") is None


def test_db_with_own_security_group_rules_is_satisfied():
    nodes = [_db(rules=[{"port": 5432, "cidr": "10.0.0.0/8"}])]
    assert _finding(evaluate_policies(nodes, []), "db-requires-sg") is None


def test_db_in_zone_without_sg_is_warning():
    nodes = [_zone("z-pub", "subnet_public"), _db(catalog_id="", parent_id="z-pub")]
    finding = _finding(evaluate_policies(nodes, []), "db-requires-sg")
    assert finding is not None
    assert finding["severity"] == "warning"
    assert finding["node_id"] == "db1"


# ------------------------------------------------------- no-public-rds (R4.f)


def test_no_public_rds_covers_all_six_persistent_db_ids():
    for index, catalog_id in enumerate(sorted(PERSISTENT_DB_CATALOG_IDS)):
        nodes = [
            _zone("z-pub", "subnet_public"),
            _db(node_id=f"db{index}", catalog_id=catalog_id, parent_id="z-pub"),
        ]
        finding = _finding(evaluate_policies(nodes, []), "no-public-rds")
        assert finding is not None, catalog_id
        assert finding["severity"] == "critical"


def test_no_public_rds_walks_up_nested_zones():
    nodes = [
        _zone("z-region", "region"),
        _zone("z-pub", "subnet_public", parent_id="z-region"),
        _db(catalog_id="cloud-aws-rds", parent_id="z-pub"),
    ]
    assert _finding(evaluate_policies(nodes, []), "no-public-rds") is not None


def test_rds_in_private_zone_is_silent():
    nodes = [
        _zone("z-priv", "subnet_private"),
        _db(catalog_id="cloud-aws-rds", parent_id="z-priv"),
    ]
    assert _finding(evaluate_policies(nodes, []), "no-public-rds") is None


# ------------------------------------------------- ciclo em parentId (R4.a)


def test_parent_id_cycle_does_not_raise():
    nodes = [
        {"id": "a", "parentId": "b", "data": {"kind": "database", "catalogId": "db-postgres"}},
        {"id": "b", "parentId": "a", "data": {"kind": "database", "catalogId": "db-mysql"}},
    ]
    findings = evaluate_policies(nodes, [])  # ciclo a→b→a: não pode lançar
    assert isinstance(findings, list)
    assert all(set(f) == {"policy_id", "severity", "node_id", "title", "detail"} for f in findings)


def test_self_parent_cycle_does_not_raise():
    nodes = [_db(pii="high")]
    nodes[0]["parentId"] = nodes[0]["id"]
    findings = evaluate_policies(nodes, [])
    assert _finding(findings, "pii-private-kms") is not None  # sem zona → PII flagrado


# ------------------------------------------------------------- RACI (R6)


def _block(label: str = "Checkout") -> dict:
    return {"id": "b1", "data": {"kind": "block", "label": label}}


def test_raci_single_graph_no_component_prefix():
    graphs = [
        {
            "graph_id": "g1",
            "graph_name": "Context",
            "owner_team": "payments-team",
            "nodes": [_block()],
            "raci_teams": [],
        }
    ]
    matrix = build_raci_matrix(graphs)
    row = matrix["rows"][0]
    assert row["component"] == "Checkout"
    assert row["accountable"] == "payments-team"
    assert row["responsible"] == "payments-team"
    assert row["graph_id"] == "g1"
    assert row["graph_name"] == "Context"


def test_raci_multi_graph_prefix_and_graph_fields():
    graphs = [
        {"graph_id": "g1", "graph_name": "Context", "owner_team": None, "nodes": [_block("A")], "raci_teams": []},
        {"graph_id": "g2", "graph_name": "Runtime", "owner_team": None, "nodes": [_block("B")], "raci_teams": []},
    ]
    matrix = build_raci_matrix(graphs)
    by_graph = {row["graph_id"]: row for row in matrix["rows"]}
    assert by_graph["g1"]["component"] == "Context · A"
    assert by_graph["g2"]["component"] == "Runtime · B"
    assert by_graph["g1"]["graph_name"] == "Context"
    assert by_graph["g2"]["graph_name"] == "Runtime"


def test_raci_teams_union_owner_first():
    matrix = build_raci_matrix(
        [
            {
                "graph_id": "g1",
                "graph_name": "Context",
                "owner_team": None,
                "nodes": [_block()],
                "raci_teams": ["data-team", "sre"],
            }
        ]
    )
    assert matrix["rows"][0]["accountable"] == "data-team"


def test_raci_no_invented_suffixes_in_cells():
    matrix = build_raci_matrix(
        [
            {
                "graph_id": "g1",
                "graph_name": "Context",
                "owner_team": "payments-team",
                "nodes": [_block(), {"id": "svc", "data": {"kind": "backend", "catalogId": "cloud-aws-alb"}}],
                "raci_teams": [],
            }
        ]
    )
    for row in matrix["rows"]:
        for cell in ("accountable", "responsible", "consulted", "informed"):
            assert not row[cell].endswith("-dev")
            assert not row[cell].endswith("-oncall")


def test_raci_zone_rows_keep_infra_flavored_named_defaults():
    matrix = build_raci_matrix(
        [
            {
                "graph_id": "g1",
                "graph_name": "Context",
                "owner_team": "payments-team",
                "nodes": [_block(), _zone("z-vpc", "vpc")],
                "raci_teams": [],
            }
        ]
    )
    zone_row = next(r for r in matrix["rows"] if r["component"].startswith("Zona ·"))
    assert zone_row["accountable"] == DEFAULT_RACI_ZONE_ACCOUNTABLE == "infra-lead"
    assert zone_row["responsible"] == DEFAULT_RACI_ZONE_ACCOUNTABLE


def test_raci_cap_at_max_rows():
    graphs = [
        {
            "graph_id": "g1",
            "graph_name": "Context",
            "owner_team": "payments-team",
            "nodes": [{"id": f"b{i}", "data": {"kind": "block", "label": f"S{i}"}} for i in range(50)],
            "raci_teams": [],
        }
    ]
    matrix = build_raci_matrix(graphs)
    assert len(matrix["rows"]) == MAX_RACI_ROWS == 40


def test_raci_empty_project_fallback_row():
    matrix = build_raci_matrix([])
    assert matrix["rows"][0]["component"] == "Pacote de arquitetura"
    assert matrix["roles"] == ["Accountable", "Responsible", "Consulted", "Informed"]


# ------------------------------------------------------------- ADR store (R1)


def test_save_adrs_upserts_by_slug_never_duplicates(db):
    adrs = [
        {
            "id": "ADR-001",
            "title": "Use Postgres",
            "status": "proposto",
            "context": "Need SQL",
            "decision": "RDS",
            "consequences": ["Ops"],
        }
    ]
    slugs = save_project_adrs(db, "proj-adr", adrs)
    assert slugs == ["adr-001"]
    assert db.query(AdrRecord).filter(AdrRecord.project_id == "proj-adr").count() == 1

    # Re-save do MESMO ADR (slug idêntico) atualiza — não duplica.
    adrs[0]["decision"] = "RDS + KMS"
    slugs_again = save_project_adrs(db, "proj-adr", adrs)
    assert slugs_again == slugs
    assert db.query(AdrRecord).filter(AdrRecord.project_id == "proj-adr").count() == 1
    stored = list_project_adrs(db, "proj-adr")
    assert stored[0]["decision"] == "RDS + KMS"
    assert stored[0]["consequences"] == ["Ops"]


def test_list_project_adrs_returns_project_adrs(db):
    save_project_adrs(
        db,
        "proj-adr",
        [
            {"id": "ADR-001", "title": "Use Postgres"},
            {"id": "ADR-002", "title": "KMS obrigatório", "status": "aprovado", "consequences": "A auditoria exige"},
        ],
    )
    save_project_adrs(db, "proj-adr-2", [{"id": "ADR-999", "title": "Outro projeto"}])
    listed = list_project_adrs(db, "proj-adr")
    assert [a["slug"] for a in listed] == ["adr-001", "adr-002"]
    # R13: round-trip "o que subiu, desce" — id devolvido é o enviado.
    assert [a["id"] for a in listed] == ["ADR-001", "ADR-002"]
    assert {a["title"] for a in listed} == {"Use Postgres", "KMS obrigatório"}
    assert listed[1]["status"] == "aprovado"
    assert listed[1]["consequences"] == ["A auditoria exige"]


def test_adr_slug_rules():
    from app.services.adr_store import adr_slug

    assert adr_slug({"id": "ADR-001", "title": "Use Postgres"}) == "adr-001"
    assert adr_slug({"id": "", "title": "Postgres + KMS"}) == "postgres-kms"
    assert adr_slug({"title": "!!!"}) == "adr"


# --------------------------------------------------- serviços vizinhos (mantidos)


def test_diagram_consistency_detects_missing_service():
    graphs = [
        {
            "id": "g1",
            "name": "Context",
            "diagram_kind": "context",
            "nodes": [{"id": "n1", "data": {"label": "Orders API", "catalogId": "svc-orders"}}],
        },
        {
            "id": "g2",
            "name": "Runtime",
            "diagram_kind": "runtime",
            "nodes": [],
        },
    ]
    result = analyze_project_consistency(graphs)
    assert result["ok"] is False
    assert len(result["issues"]) >= 1


def test_slo_and_error_budget():
    nodes = [{"id": "api", "data": {"kind": "backend", "label": "API", "catalogId": "cloud-aws-alb"}}]
    cards = compute_service_slos(nodes, {"slo_availability_pct": 99.95})
    assert cards[0]["slo_availability_pct"] == 99.95
    budget = error_budget_burn_rate({"slo_availability_pct": 99.95})
    assert budget["status"] == "healthy"


def test_benchmark_500_nodes_projection():
    nodes = [{"id": f"n{i}", "data": {"kind": "backend", "label": f"S{i}"}} for i in range(20)]
    edges = [{"source": f"n{i}", "target": f"n{i+1}"} for i in range(19)]
    result = run_graph_benchmark(nodes, edges, target_nodes=500)
    assert "projected_ms_at_target" in result
    assert result["node_count"] == 20
