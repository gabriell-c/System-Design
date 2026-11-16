"""P0.4.2 — Policy as code (regras da organização).

`evaluate_policies(nodes, edges, nfr=None)` resolve a zona de cada nó com
walk-up iterativo na cadeia `parentId` (seen-set guarda ciclos: uma cadeia
cíclica NÃO lança) — a PRIMEIRA zona na cadeia decide. PII detectado por
catálogo persistente OU flag `piiSensitivity`. Quando o projeto declara
frameworks em `nfr.compliance`, findings de PII escalam para critical e um
finding info `compliance-declared` (1×) lista os frameworks.

Findings mantêm o shape `{policy_id, severity, node_id, title, detail}`.
"""

from __future__ import annotations

from typing import Any

# Catálogos persistentes (determinam PII por catálogo + cobertura das
# políticas de database). Fim do substring "db-".
PERSISTENT_DB_CATALOG_IDS = {
    "cloud-aws-rds",
    "db-postgres",
    "db-mysql",
    "db-mongodb",
    "db-redshift",
    "db-dynamodb",
}
# Zona privada real: subnet privada ou boundary de segurança.
# "layer" genérico NÃO é zona privada (SAIU em P0.4.2-review).
PRIVATE_ZONE_KINDS = {"subnet_private", "security_boundary"}
PUBLIC_SUBNET_ZONE = "subnet_public"

# Detecção de Security Group (catálogo, kind ou tipo de nó).
SG_CATALOG_ID = "sec-sg"
SG_KIND = "security"
SG_NODE_TYPE = "securityGroup"

# PII por sensibilidade: high/restricted → critical; medium → warning.
PII_SENSITIVITY_MEDIUM = "medium"
PII_SENSITIVITY_HIGH = {"high", "restricted"}
PII_SENSITIVITIES = PII_SENSITIVITY_HIGH | {PII_SENSITIVITY_MEDIUM}

# policy_ids (chaves estáveis consumidas pela rota/UI).
POLICY_PII_PRIVATE_KMS = "pii-private-kms"
POLICY_DB_REQUIRES_SG = "db-requires-sg"
POLICY_NO_PUBLIC_RDS = "no-public-rds"
POLICY_COMPLIANCE_DECLARED = "compliance-declared"

SEVERITY_CRITICAL = "critical"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"


def _node_data(node: dict[str, Any]) -> dict[str, Any]:
    data = node.get("data")
    return data if isinstance(data, dict) else {}


def _catalog_id(node: dict[str, Any]) -> str:
    return str(_node_data(node).get("catalogId") or "")


def _label(node: dict[str, Any]) -> str:
    return str(_node_data(node).get("label") or _catalog_id(node) or node.get("id") or "Component")


def _is_sg_node(node: dict[str, Any]) -> bool:
    data = _node_data(node)
    return (
        _catalog_id(node) == SG_CATALOG_ID or data.get("kind") == SG_KIND or node.get("type") == SG_NODE_TYPE
    )


def _zone_kind_of_node(node: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> str | None:
    """Sobe a cadeia `parentId` até a zona contida.

    Iterativo com seen-set: um ciclo em `parentId` no canvas não pode
    virar loop infinito/500 (mesmo padrão do network_policy). A primeira
    zona encontrada na cadeia é a que decide.
    """
    current: dict[str, Any] | None = node
    seen: set[str] = set()
    while current is not None:
        data = _node_data(current)
        if data.get("kind") == "zone":
            return str(data.get("zoneKind") or "")
        node_key = str(current.get("id"))
        if node_key in seen:
            return None
        seen.add(node_key)
        parent_id = current.get("parentId")
        current = by_id.get(str(parent_id)) if parent_id else None
    return None


def _declared_compliance(nfr: Any) -> list[str]:
    """Frameworks declarados em `nfr.compliance` (dict, ProjectNfr ou None)."""
    value = None
    if isinstance(nfr, dict):
        value = nfr.get("compliance")
    elif nfr is not None:
        value = getattr(nfr, "compliance", None)
    if not value or not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _pii_severity(sensitivity: str) -> str:
    """medium → warning ("recomendado"); high/restricted (ou PII por catálogo) → critical."""
    if sensitivity == PII_SENSITIVITY_MEDIUM:
        return SEVERITY_WARNING
    return SEVERITY_CRITICAL


def evaluate_policies(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    nfr: Any = None,
) -> list[dict[str, Any]]:
    """Retorna findings com policy_id para violações conhecidas."""
    findings: list[dict[str, Any]] = []
    by_id = {str(n.get("id")): n for n in nodes if n.get("id")}
    frameworks = _declared_compliance(nfr)

    # 1) PII fora de zona privada (walk-up; high/restricted → critical, medium → warning).
    for node in nodes:
        data = _node_data(node)
        sensitivity = str(data.get("piiSensitivity") or "")
        is_pii = _catalog_id(node) in PERSISTENT_DB_CATALOG_IDS or sensitivity in PII_SENSITIVITIES
        if not is_pii:
            continue
        zone = _zone_kind_of_node(node, by_id)
        if zone in PRIVATE_ZONE_KINDS:
            continue
        severity = _pii_severity(sensitivity)
        if frameworks:
            severity = SEVERITY_CRITICAL  # compliance declarado → PII sempre critical
        detail = f"«{_label(node)}» deve ficar em zona privada (subnet_private/security_boundary) + KMS."
        if sensitivity == PII_SENSITIVITY_MEDIUM and not frameworks:
            detail = f"«{_label(node)}» (PII médio) — recomendado: zona privada + KMS."
        findings.append(
            {
                "policy_id": POLICY_PII_PRIVATE_KMS,
                "severity": severity,
                "node_id": node.get("id"),
                "title": "PII fora de zona privada",
                "detail": detail,
            }
        )
    if frameworks:
        findings.append(
            {
                "policy_id": POLICY_COMPLIANCE_DECLARED,
                "severity": SEVERITY_INFO,
                "node_id": None,
                "title": "Compliance declarado",
                "detail": f"Frameworks declarados: {', '.join(frameworks)} — findings de PII escalam para critical.",
            }
        )

    # 2) Database persistente sem SG documentado.
    #    Satisfeito por: aresta direta db↔SG OU SG na MESMA zona (ancestral
    #    comum via walk-up) OU securityGroupRules do próprio nó.
    sg_nodes = [n for n in nodes if _is_sg_node(n)]
    sg_ids = {str(n.get("id")) for n in sg_nodes if n.get("id")}
    sg_zone_kinds = {zone for zone in (_zone_kind_of_node(n, by_id) for n in sg_nodes) if zone}
    for node in nodes:
        data = _node_data(node)
        is_db = data.get("kind") == "database" or _catalog_id(node) in PERSISTENT_DB_CATALOG_IDS
        if not is_db:
            continue
        node_id = str(node.get("id"))
        linked_to_sg = any(
            (str(e.get("source")) == node_id and str(e.get("target")) in sg_ids)
            or (str(e.get("target")) == node_id and str(e.get("source")) in sg_ids)
            for e in edges
        )
        zone = _zone_kind_of_node(node, by_id)
        same_zone = zone is not None and zone in sg_zone_kinds
        if linked_to_sg or same_zone or data.get("securityGroupRules"):
            continue
        findings.append(
            {
                "policy_id": POLICY_DB_REQUIRES_SG,
                "severity": SEVERITY_WARNING,
                "node_id": node.get("id"),
                "title": "Database sem Security Group",
                "detail": "Todo store persistente deve ter SG/NACL documentado.",
            }
        )

    # 3) RDS público: os 6 catálogos persistentes em subnet pública (walk-up).
    for node in nodes:
        if _catalog_id(node) not in PERSISTENT_DB_CATALOG_IDS:
            continue
        if _zone_kind_of_node(node, by_id) == PUBLIC_SUBNET_ZONE:
            findings.append(
                {
                    "policy_id": POLICY_NO_PUBLIC_RDS,
                    "severity": SEVERITY_CRITICAL,
                    "node_id": node.get("id"),
                    "title": "RDS em subnet pública",
                    "detail": "Política da org: sem RDS público.",
                }
            )

    return findings
