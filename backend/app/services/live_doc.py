"""P3.3.4 — Wiki viva: Markdown GFM-saf com âncoras estáveis e links para nós.

R1–R5 (plan "Doc viva + IaC"):
- R1: NENHUMA `{#anchor}` (âncora Setext é lixo visível em GFM). Âncora de
  componente é HTML puro `<a id="node-{id}"></a>` ANTES do heading
  (compatível GFM/Pandoc, mantém o contrato `anchors` node→`node-{id}` que o
  front/testes usam). Headings de seção usam auto-anchor GFM
  (`#contexto` etc., títulos únicos). Links de fluxo NÃO auto-linkam mais
  `#edge-{eid}` (âncora inexistente): a linha linka SOMENTE as pontas, quando
  a ponta tem âncora — senão, texto puro.
- R2: `owner_team` é kwarg (a rota passa `graph.owner_team`) → linha única
  "- **Owner:** {team}" na seção Contexto (a leitura morta por nó saiu);
  kind ausente → "componente" (fim do "service" morto).
- R3: NFR rico espelhando o export.ts da feature 9 — p99 com fallback
  `slo_latency_p99_ms ?? latency_p99_ms`, ambientes por flag, data_governance;
  "vazio" decidido por flag (fim do `lines.index` frágil).
- R4: `open_comments` prontas da rota (o service NÃO toca em DB — puro e
  testável); filtragem por `resolved` e autor pré-@ espelham o export.ts.
- R5: `pii_count` = nós com `data.piiSensitivity` truthy e != "none";
  nota na seção Contexto quando > 0 (campo aditivo em `LiveDocOut`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

DEFAULT_KIND = "componente"
_PII_SENSITIVITY_KEY = "piiSensitivity"
_PII_INSENSITIVE_VALUE = "none"
_PII_NOTE = "Este documento contém {count} dado(s) PII marcado(s) — revise antes de compartilhar."

# Flags de ambiente → rótulo da linha "Ambientes" (mesma ordem do export.ts).
_ENV_FLAG_LABELS: tuple[tuple[str, str], ...] = (
    ("has_dev", "dev"),
    ("has_staging", "staging"),
    ("has_prod", "prod"),
    ("has_ci_cd", "CI/CD"),
    ("has_backups", "backups"),
    ("has_monitoring_plan", "monitoramento"),
)


def _node_data(node: dict) -> dict[str, Any]:
    data = node.get("data") or {}
    return data if isinstance(data, dict) else {}


def _author_label(author: Any) -> str:
    """E-mail → prefixo pré-@ (regra da feature 9); texto puro passa inteiro."""
    text = str(author or "anonymous").strip()
    return text.split("@")[0] if "@" in text else text


def _open_comments(comments: list[dict] | None) -> list[dict]:
    """Só comentários NÃO-resolvidos — espelho do `filter(!resolved)` do
    export.ts. A rota já traz só os abertos; o filtro é defesa em profundidade."""
    if not comments:
        return []
    return [comment for comment in comments if isinstance(comment, dict) and not comment.get("resolved")]


def _pii_count(nodes: list[dict]) -> int:
    """R5: nós com `piiSensitivity` truthy e != "none" (case-insensitive)."""
    count = 0
    for node in nodes:
        value = _node_data(node).get(_PII_SENSITIVITY_KEY)
        if value and str(value).lower() != _PII_INSENSITIVE_VALUE:
            count += 1
    return count


def _nfr_lines(nfr: dict[str, Any]) -> list[str]:
    """Linhas da seção NFRs — 'vazio' decidido por flag (R3).

    Espelha o export.ts da feature 9: p99 com fallback
    `slo_latency_p99_ms ?? latency_p99_ms` (nullish — SLO zero é valor
    legítimo, não usa falsy check), ambientes por flag do `nfr.environments`.
    """
    lines: list[str] = []
    if nfr.get("users_per_day") is not None:
        lines.append(f"- Usuários/dia: {nfr['users_per_day']}")
    if nfr.get("budget_usd_month") is not None:
        lines.append(f"- Orçamento (US$/mês): {nfr['budget_usd_month']}")
    availability = nfr.get("slo_availability_pct")
    if availability is None:
        availability = nfr.get("availability_pct")
    if availability is not None:
        lines.append(f"- Disponibilidade (SLO): {availability}%")
    p99 = nfr.get("slo_latency_p99_ms")
    if p99 is None:
        p99 = nfr.get("latency_p99_ms")
    if p99 is not None:
        lines.append(f"- Latência p99 (SLO): {p99} ms")
    if nfr.get("team_size") is not None:
        lines.append(f"- Time: {nfr['team_size']}")
    if nfr.get("deadline_weeks") is not None:
        lines.append(f"- Prazo: {nfr['deadline_weeks']} semanas")
    if nfr.get("compliance"):
        lines.append(f"- Compliance: {', '.join(nfr['compliance'])}")
    environments = nfr.get("environments")
    if isinstance(environments, dict):
        flags = [label for flag, label in _ENV_FLAG_LABELS if environments.get(flag)]
        if flags:
            lines.append(f"- Ambientes: {', '.join(flags)}")
    for governance in nfr.get("data_governance") or []:
        lines.append(f"- Governança: {governance}")
    return lines


def build_live_doc(
    name: str,
    nodes: list[dict],
    edges: list[dict],
    *,
    context: str = "",
    nfr: dict | None = None,
    owner_team: str | None = None,
    open_comments: list[dict] | None = None,
) -> dict[str, Any]:
    """Gera Markdown GFM-saf + contrato `anchors` (R1–R5).

    A rota (routes/wiki.py) consulta `Comment` abertos do grafo (limit 50,
    ordem criada) e monta `open_comments` como dicts `{author, text,
    created_at, resolved}` — o service permanece puro (sem DB).
    """
    nfr = nfr or {}
    comments = _open_comments(open_comments)
    pii = _pii_count(nodes)

    lines: list[str] = [f"# {name or 'Arquitetura'}", "", "<!-- archia-live-doc -->", "", "## Índice", ""]
    lines += [
        "- [Contexto](#contexto)",
        "- [Componentes](#componentes)",
        "- [Fluxos](#fluxos)",
        "- [NFRs](#nfrs)",
    ]
    if comments:
        lines.append("- [Comentários abertos](#comentários-abertos)")
    lines += ["", "## Contexto", ""]
    lines.append(context.strip() or "_Sem contexto declarado._")
    if owner_team:
        lines.append(f"- **Owner:** {owner_team}")
    if pii > 0:
        lines.append(_PII_NOTE.format(count=pii))
    lines.append("")

    lines += ["## Componentes", ""]
    anchors: dict[str, str] = {}
    for node in nodes:
        data = _node_data(node)
        if data.get("kind") in {"zone", "block"}:
            continue
        nid = str(node.get("id"))
        label = str(data.get("label") or nid)
        anchor = f"node-{nid}"
        anchors[nid] = anchor
        lines.append(f'<a id="{anchor}"></a>')
        lines.append("")
        lines.append(f"### {label}")
        lines.append("")
        lines.append(f"- **ID:** `{nid}`")
        lines.append(f"- **Tipo:** {data.get('kind') or DEFAULT_KIND}")
        if data.get("tech"):
            lines.append(f"- **Tech:** {data['tech']}")
        if data.get("catalogId"):
            lines.append(f"- **Catálogo:** `{data['catalogId']}`")
        lines.append("")

    lines += ["## Fluxos", ""]
    if edges:
        for edge in edges:
            edge_data = edge.get("data")
            edge_data = edge_data if isinstance(edge_data, dict) else {}
            src = str(edge.get("source") or "")
            tgt = str(edge.get("target") or "")
            label = edge_data.get("label") or edge_data.get("flowKind") or "fluxo"
            src_part = f"[{src}](#{anchors[src]})" if src in anchors else src
            tgt_part = f"[{tgt}](#{anchors[tgt]})" if tgt in anchors else tgt
            line = f"- {label}: {src_part} → {tgt_part}"
            if edge_data.get("protocol"):
                line += f" `{edge_data['protocol']}`"
            lines.append(line)
    else:
        lines.append("_Sem fluxos declarados._")
    lines.append("")

    lines += ["## NFRs", ""]
    nfr_section = _nfr_lines(nfr)
    if nfr_section:
        lines.extend(nfr_section)
    else:
        lines.append("_NFRs não preenchidos._")
    lines.append("")

    if comments:
        lines += ["## Comentários abertos", ""]
        for comment in comments:
            author = _author_label(comment.get("author"))
            lines.append(f"- **{author}**: {comment.get('text', '')}")
        lines.append("")

    return {
        "markdown": "\n".join(lines),
        "anchors": anchors,
        "updated_at": datetime.now(UTC).isoformat(),
        "pii_count": pii,
    }
