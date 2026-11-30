import type { Edge, Node } from "@xyflow/react";
import type { CanvasNodeData } from "./types";
import { isArchData } from "./types";

/**
 * R15 — CSV de componentes (menu "CSV de componentes").
 *
 * Mesmo padrão de CSV do cost-view.ts (`buildCostCsv`): separador `;`,
 * BOM UTF-8 e campos com `;`/aspas/quebra de linha citados com aspas
 * duplas (aspas internas dobradas).
 *
 * Uma linha por card de arquitetura (`ArchNodeData`); blocos e zonas não
 * entram — a zona de pertencimento sai na coluna `zone` (label do node
 * pai via `parentId`; pai ausente no grafo → `parentId` bruto; sem
 * pai → coluna vazia). `notas` usa o mesmo HTML-strip + colapso de
 * espaços de `toArchitectureMarkdown`.
 */

const CSV_SEPARATOR = ";";
/** BOM UTF-8 explícito (mesmo comportamento do CSV_BOM em cost-view.ts). */
const CSV_BOM = "﻿";
const CSV_HEADER = "id;label;kind;catalogId;tech;zone;piiSensitivity;notas";

/** Mesma regra de quoting de cost-view.ts: `;`, aspas ou quebra de linha → campo citado. */
function escapeCsvField(value: string): string {
  if (/[;"\r\n]/.test(value)) {
    return `"${value.replace(/"/g, '""')}"`;
  }
  return value;
}

/** HTML-strip + colapso de espaços — mesma regra das notas no MD. */
function plainText(html: string | undefined): string {
  if (!html) return "";
  return html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
}

export function buildComponentsCsv(nodes: Node<CanvasNodeData>[], _edges: Edge[]): string {
  const labelById = new Map<string, string>();
  for (const n of nodes) {
    labelById.set(n.id, n.data.label?.trim() || n.id);
  }

  const lines: string[] = [CSV_HEADER];
  for (const n of nodes) {
    if (!isArchData(n.data)) continue;
    const zone = n.parentId ? (labelById.get(n.parentId) ?? n.parentId) : "";
    lines.push(
      [
        n.id,
        n.data.label,
        n.data.kind,
        n.data.catalogId,
        n.data.tech,
        zone,
        n.data.piiSensitivity ?? "",
        plainText(n.data.notes),
      ]
        .map(escapeCsvField)
        .join(CSV_SEPARATOR),
    );
  }
  return CSV_BOM + lines.join("\n");
}
