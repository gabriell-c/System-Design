import assert from "node:assert/strict";
import test from "node:test";
import { register } from "node:module";

// src/lib → web/test/ts-ext-hooks.mjs (2 níveis acima).
register(new URL("../../test/ts-ext-hooks.mjs", import.meta.url));

/**
 * R11 (plano governance) — recomendações TOGAF 100% pt-BR (sem "subdados",
 * sem "Add infraestrutura/zone nodes.", sem "stakeholders"/"roadmap").
 * Sem JSX, importável sob strip-types.
 */

const TOGAF_SPEC = "@/lib/togaf-adm";

type TogafNode = { data: { kind: string } };

test("typos corrigidos: 'sistemas/dados' e 'Adicione nós de infraestrutura/zonas.'", async () => {
  const { togafSummary } = await import(TOGAF_SPEC);
  // Canvas vazio → gaps em todas as fases com recomendação (a, b, c, d, e).
  const all = togafSummary([]);
  assert.ok(all.recommendation.includes("Arquitetura de sistemas/dados incompleta."),
    "fase_c: 'sistemas/dados' (antes 'sistemas/subdados')");
  assert.ok(!/subdados/i.test(all.recommendation));
  assert.ok(all.recommendation.includes("Adicione nós de infraestrutura/zonas."),
    "fase_d em pt-BR (antes 'Add infraestrutura/zone nodes.')");
  assert.ok(!/Add infraestrutura/i.test(all.recommendation));
});

test("só gap de fase_d → única recomendação pt-BR (sem inglês)", async () => {
  const { togafSummary } = await import(TOGAF_SPEC);
  // identity cobre a/b/c; deploy cobre e/f/g → único gap com texto é fase_d.
  const nodes: TogafNode[] = [
    { data: { kind: "identity" } },
    { data: { kind: "deploy" } },
  ];
  const rec = togafSummary(nodes).recommendation;
  assert.equal(rec, "Adicione nós de infraestrutura/zonas. ");
});

test("nenhuma palavra em inglês nas recomendações (cenários representativos)", async () => {
  const { togafSummary } = await import(TOGAF_SPEC);
  const enWords = /\b(stakeholders?|roadmap|nodes|Add|OK|coverage|gap|phases)\b/i;
  const scenarios: TogafNode[][] = [
    [],
    [{ data: { kind: "identity" } }, { data: { kind: "deploy" } }],
    [{ data: { kind: "backend" } }],
    [
      { data: { kind: "security" } },
      { data: { kind: "cloud" } },
      { data: { kind: "observability" } },
    ],
  ];
  for (const s of scenarios) {
    const { recommendation } = togafSummary(s);
    assert.ok(!enWords.test(recommendation), `palavra em inglês encontrada em: "${recommendation}"`);
  }
});
