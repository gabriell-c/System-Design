import type { Node } from "@xyflow/react";
import {
  isArchData,
  type AdrEntry,
  type CanvasNodeData,
  type NodeKind,
  type ProjectNfr,
} from "./types";
import { KIND_META } from "./catalog";
import { nfrSummary } from "./nfr";

/**
 * R10 (plano governance) — kinds de layout/estrutura: não expressam decisão
 * de arquitetura e não geram ADR. Um kind novo no catálogo (KIND_META)
 * entra no loop automaticamente; layout nunca entra.
 */
export const LAYOUT_KINDS = new Set<string>([
  "zone",
  "swimlane",
  "note",
  "cidr",
  "tenant_boundary",
]);

/**
 * Slug estável do título (mesma regra do backend: minúsculas,
 * não a-z0-9 → "-", trim "-", máx. 60, fallback "adr"). É a chave do
 * upsert de ADRs no projeto — não o id sequencial ADR-00N.
 */
export function adrSlug(title: string): string {
  const slug = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 60);
  return slug || "adr";
}

function archNodes(nodes: Node<CanvasNodeData>[]) {
  return nodes.filter((n) => isArchData(n.data));
}

/** Gera ADRs leves a partir das escolhas já no canvas (+ NFR). */
export function buildAdrs(
  nodes: Node<CanvasNodeData>[],
  nfr: ProjectNfr,
  context: string,
): AdrEntry[] {
  const cards = archNodes(nodes);
  const byKind = new Map<string, typeof cards>();
  for (const n of cards) {
    if (!isArchData(n.data)) continue;
    const list = byKind.get(n.data.kind) ?? [];
    list.push(n);
    byKind.set(n.data.kind, list);
  }

  const adrs: AdrEntry[] = [];
  let seq = 1;
  // R10 — context acima de 280 é truncado com "…" (antes cortava sem sinal).
  const baseContext = context.trim();
  const ctx = baseContext.length > 280 ? `${baseContext.slice(0, 280)}…` : baseContext;

  const push = (title: string, decision: string, consequences: string[], ctxExtra = "") => {
    adrs.push({
      id: `ADR-${String(seq).padStart(3, "0")}`,
      key: adrSlug(title),
      title,
      status: "proposto",
      context: [ctx, ctxExtra, nfrSummary(nfr)].filter(Boolean).join(" · "),
      decision,
      consequences,
    });
    seq += 1;
  };

  // R10 — kinds vêm do catálogo (kind novo entra de graça), menos LAYOUT_KINDS.
  for (const kind of Object.keys(KIND_META).filter((k) => !LAYOUT_KINDS.has(k))) {
    const list = byKind.get(kind);
    if (!list?.length) continue;
    const labels = list.map((n) => (isArchData(n.data) ? n.data.label : n.id)).join(", ");
    const meta = KIND_META[kind as NodeKind];
    push(
      `Escolha de ${meta.label}`,
      labels,
      [
        `Componentes de ${meta.label.toLowerCase()} ficam explícitos no diagrama.`,
        "Reavaliar se o time/orçamento não sustentarem a complexidade.",
      ],
      `${list.length} card(s)`,
    );
  }

  if (nfr.compliance.length) {
    push(
      "Restrições de compliance",
      nfr.compliance.join(", "),
      [
        "Decisões de auth, logs e retenção devem respeitar esses frameworks.",
        "Documentar bases legais e DPA com fornecedores.",
      ],
    );
  }

  // R10 — nova ADR quando há chips de data_governance (antes sem consumidor).
  const dataGovernance = nfr.data_governance ?? [];
  if (dataGovernance.length) {
    push("Governança de dados", dataGovernance.join(", "), [
      "Registrar donos, retenção e bases legais antes do go-live.",
    ]);
  }

  if (nfr.environments.has_prod) {
    const path = [
      nfr.environments.has_dev ? "dev" : null,
      nfr.environments.has_staging ? "staging" : null,
      "prod",
      nfr.environments.has_ci_cd ? "CI/CD" : "deploy manual",
      nfr.environments.has_backups ? "backups" : "sem backup marcado",
    ]
      .filter(Boolean)
      .join(" → ");
    push("Caminho até produção", path, [
      "Promoção entre ambientes precisa de checklist (migração, feature flag, rollback).",
      nfr.environments.has_monitoring_plan
        ? "Monitoramento previsto antes do go-live."
        : "Definir alertas antes de abrir tráfego real.",
    ]);
  }

  if (adrs.length === 0) {
    push(
      "Arquitetura ainda em branco",
      "Nenhuma tecnologia escolhida",
      ["Use um template ou a paleta para registrar a primeira decisão."],
    );
  }

  return adrs;
}
