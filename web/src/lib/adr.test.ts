import assert from "node:assert/strict";
import test from "node:test";
import { register } from "node:module";

// src/lib → web/test/ts-ext-hooks.mjs (2 níveis acima).
register(new URL("../../test/ts-ext-hooks.mjs", import.meta.url));

/**
 * R10 (plano governance) — lógica pura de buildAdrs (sem JSX, importável
 * sob strip-types; mesmo padrão do network-view.test.ts: alias `@/`
 * resolvido pelo ts-ext-hooks).
 */

const ADR_SPEC = "@/lib/adr";
const NFR_SPEC = "@/lib/nfr";
const CATALOG_SPEC = "@/lib/catalog";

type NodeFixture = import("@xyflow/react").Node<import("@/lib/types").CanvasNodeData>;

function makeNodes(list: Array<[string, string]>): NodeFixture[] {
  return list.map(
    ([kind, label], i) =>
      ({
        id: `node-${i + 1}`,
        data: { kind, label, catalogId: `cat-${i}`, tech: "tech", config: {} },
      }) as unknown as NodeFixture,
  );
}

test("key: slug estável do título — não muda com a ordem nem com cards extras", async () => {
  const { buildAdrs } = await import(ADR_SPEC);
  const { emptyNfr } = await import(NFR_SPEC);
  const nfr = emptyNfr();

  const solo = buildAdrs(makeNodes([["backend", "API"]]), nfr, "ctx");
  const comExtra = buildAdrs(makeNodes([["frontend", "Site"], ["backend", "API"]]), nfr, "ctx");

  const a = solo.find((x) => x.title === "Escolha de Backend");
  const b = comExtra.find((x) => x.title === "Escolha de Backend");
  assert.ok(a && b, "a ADR de backend existe nos dois cenários");
  assert.equal(a!.key, "escolha-de-backend", "key = slug do título (pt-BR → a-z0-9/-)");
  assert.equal(b!.key, a!.key, "a key é estável ao adicionar cards de outro kind");
  assert.notEqual(a!.id, b!.id, "o id sequencial muda — por isso o upsert usa a key");
});

test("kinds de ADR = Object.keys(KIND_META) menos LAYOUT_KINDS (kind novo entra de graça)", async () => {
  const { LAYOUT_KINDS, buildAdrs } = await import(ADR_SPEC);
  const { KIND_META } = await import(CATALOG_SPEC);
  const { emptyNfr } = await import(NFR_SPEC);
  const nfr = emptyNfr();

  assert.deepEqual(
    [...LAYOUT_KINDS].sort(),
    ["cidr", "note", "swimlane", "tenant_boundary", "zone"],
    "LAYOUT_KINDS fixa os 5 kinds de layout/estrutura",
  );

  const expected = Object.keys(KIND_META).filter((k) => !LAYOUT_KINDS.has(k)).sort();
  assert.ok(expected.includes("network") && expected.includes("deploy") && expected.includes("security"),
    "o loop cobre todos os kinds do catálogo (inclusive 'network', fora da lista antiga hardcodeada)");

  // "network" está em KIND_META (não na lista hardcodeada antiga) → gera ADR.
  const withNetwork = buildAdrs(makeNodes([["network", "TGW"]]), nfr, "");
  assert.ok(withNetwork.some((a) => a.key === "escolha-de-network"), "kind do catálogo gera ADR");

  // "zone" é layout: não gera ADR (só a ADR de fallback do canvas vazio).
  const onlyZone = buildAdrs(makeNodes([["zone", "Zona privada"]]), nfr, "");
  assert.ok(!onlyZone.some((a) => a.key === "escolha-de-zona"), "kind de layout não gera ADR");
  assert.ok(onlyZone.some((a) => a.title === "Arquitetura ainda em branco"));
});

test("nfr.data_governance não vazio → nova ADR 'Governança de dados' (chips com consumidor)", async () => {
  const { buildAdrs } = await import(ADR_SPEC);
  const { emptyNfr } = await import(NFR_SPEC);

  const nfr = { ...emptyNfr(), data_governance: ["donos por entidade", "retenção 90 dias"] };
  const adrs = buildAdrs(makeNodes([]), nfr, "");
  const dg = adrs.find((a) => a.title === "Governança de dados");
  assert.ok(dg, "a ADR existe quando há chips de data_governance");
  assert.equal(dg!.decision, "donos por entidade, retenção 90 dias", "decisão = chips juntados");
  assert.deepEqual(dg!.consequences, ["Registrar donos, retenção e bases legais antes do go-live."]);
  assert.ok(dg!.key.length > 0, "a ADR tem key estável");

  // vazio → a ADR não existe.
  const none = buildAdrs(makeNodes([]), emptyNfr(), "");
  assert.ok(!none.some((a) => a.title === "Governança de dados"));
});

test("context acima de 280 é truncado com '…' (curto não ganha sufixo)", async () => {
  const { buildAdrs, adrSlug } = await import(ADR_SPEC);
  const { emptyNfr } = await import(NFR_SPEC);
  const nfr = emptyNfr();

  const long = "x".repeat(300);
  const short = "y".repeat(100);
  const a = buildAdrs(makeNodes([]), nfr, long)[0];
  const b = buildAdrs(makeNodes([]), nfr, short)[0];

  assert.ok(a.context.startsWith(`${long.slice(0, 280)}…`), "longo: 280 chars + '…'");
  assert.ok(!a.context.includes(long), "longo: o texto completo não sobra");
  assert.ok(b.context.startsWith(short), "curto: sem truncamento");
  assert.ok(!b.context.includes("…"), "curto: sem '…'");

  // Regras do slug (mesma do backend: sub → strip '-' → 60 → fallback "adr").
  assert.equal(adrSlug(""), "adr", "vazio → fallback");
  assert.equal(adrSlug("!!!"), "adr", "só ruído → fallback");
  assert.equal(adrSlug("a".repeat(70)), "a".repeat(60), "máx. 60");
  assert.equal(adrSlug("Governança de dados"), "governan-a-de-dados", "acentos saem na regra a-z0-9");
});
