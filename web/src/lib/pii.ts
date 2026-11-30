/**
 * R6 — Fonte única da regra PII em exports/compartilhamento.
 *
 * Mesma regra da feature 8 (link de compartilhamento da TopBar): um nó é
 * PII quando `data.piiSensitivity` é um valor truthy e !== "none".
 * A2: TopBar (share) e ExportMenu (qualquer formato) usam `countPiiNodes`
 * como a única fonte desta regra.
 */

/** Sensibilidade que equivale a "sem PII". */
const PII_NONE = "none";

/**
 * Conta quantos nós carregam dados PII: `data.piiSensitivity` truthy e
 * !== "none". Aceita `unknown[]` e ignora entradas não-objeto com
 * segurança (funciona com `Node[]` do canvas e com arrays JSON de import).
 */
export function countPiiNodes(nodes: unknown[]): number {
  let count = 0;
  for (const item of nodes) {
    if (item === null || typeof item !== "object") continue;
    const sensitivity = (item as { data?: { piiSensitivity?: unknown } }).data?.piiSensitivity;
    if (sensitivity && sensitivity !== PII_NONE) count += 1;
  }
  return count;
}
