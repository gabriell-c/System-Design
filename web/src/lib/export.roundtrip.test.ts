import assert from "node:assert/strict";
import test from "node:test";
import {
  legacyCanonicalPayload,
  parseImportPayload,
  sha256Hex,
  toArchitectureMarkdown,
  toExportPayload,
} from "./export.ts";

test("export roundtrip preserves nodes and edges", async () => {
  const nodes = [
    {
      id: "n1",
      type: "arch",
      position: { x: 10, y: 20 },
      data: {
        kind: "backend" as const,
        label: "FastAPI",
        catalogId: "be-fastapi",
        tech: "FastAPI",
        config: { framework: "FastAPI" },
      },
    },
  ];
  const edges = [{ id: "e1", source: "n1", target: "n1" }];
  const exported = await toExportPayload("Demo", nodes, edges, null);
  assert.ok(exported.checksum && exported.checksum.length === 64);
  const parsed = await parseImportPayload(JSON.parse(JSON.stringify(exported)));
  assert.equal(parsed.name, "Demo");
  assert.equal(parsed.nodes.length, 1);
  assert.equal(parsed.edges.length, 1);
});

test("parseImportPayload rejects unknown format", async () => {
  await assert.rejects(() => parseImportPayload({ format: "other" }), /não é um export/);
});

test("parseImportPayload rejects corrupted checksum", async () => {
  const exported = await toExportPayload("Demo", [], [], null);
  exported.checksum = "0".repeat(64);
  await assert.rejects(
    () => parseImportPayload(exported),
    /checksum não corresponde/,
  );
});

// S2/F6 — checksum da versão ANTERIOR (regra legacy: top-level sort): o
// payload precisa de objetos aninhados para as regras divergirem.
const legacyNodes = [
  {
    id: "n1",
    type: "arch",
    position: { x: 10, y: 20 },
    data: {
      kind: "backend" as const,
      label: "FastAPI",
      catalogId: "be-fastapi",
      tech: "FastAPI",
      config: { framework: "FastAPI" },
    },
  },
];

test("F6 — legacy-rule checksum is accepted (migrated import)", async () => {
  const edges = [{ id: "e1", source: "n1", target: "n1" }];
  const { checksum: deepChecksum, ...base } = await toExportPayload("Legacy", legacyNodes, edges, null);
  const legacyChecksum = await sha256Hex(legacyCanonicalPayload(base));
  // Caso real da migração: as regras divergem (ordem das chaves aninhadas).
  assert.notEqual(legacyChecksum, deepChecksum);
  const parsed = await parseImportPayload(JSON.parse(JSON.stringify({ ...base, checksum: legacyChecksum })));
  assert.equal(parsed.name, "Legacy");
  assert.equal(parsed.nodes.length, 1);
  assert.equal(parsed.edges.length, 1);
  assert.equal(parsed.checksum, legacyChecksum);
});

test("F6 — checksum wrong under BOTH rules throws the pt-BR hint", async () => {
  const edges = [{ id: "e1", source: "n1", target: "n1" }];
  const { ...base } = await toExportPayload("Corrompido", legacyNodes, edges, null);
  const other = await toExportPayload("Outro", [], [], null);
  // Checksum de OUTRO payload: não confere em deep-sort nem em legacy.
  await assert.rejects(
    () => parseImportPayload({ ...base, checksum: other.checksum }),
    /Arquivo corrompido: checksum não corresponde.*remova o campo checksum/,
  );
});

test("legacy import without version/checksum is accepted (R2)", async () => {
  const parsed = await parseImportPayload({
    format: "system-design-saas.graph",
    name: "Legacy",
    nodes: [],
    edges: [],
  });
  assert.equal(parsed.name, "Legacy");
  assert.equal(parsed.version, 1);
  assert.equal(parsed.checksum, undefined);
});

test("import with version 2 is rejected in pt-BR (R2)", async () => {
  await assert.rejects(
    () =>
      parseImportPayload({
        format: "system-design-saas.graph",
        version: 2,
        nodes: [],
        edges: [],
      }),
    /Versão do export não suportada por esta versão do Archia\./,
  );
});

test("toArchitectureMarkdown includes components, edges and NFRs", () => {
  const nodes = [
    {
      id: "b1",
      type: "block",
      position: { x: 0, y: 0 },
      data: {
        kind: "block" as const,
        label: "Backend",
        domain: "backend" as const,
        description: "APIs",
      },
    },
    {
      id: "n1",
      type: "arch",
      position: { x: 40, y: 40 },
      parentId: "b1",
      data: {
        kind: "backend" as const,
        label: "FastAPI",
        catalogId: "be-fastapi",
        tech: "FastAPI",
        config: {},
      },
    },
    {
      id: "n2",
      type: "arch",
      position: { x: 200, y: 40 },
      data: {
        kind: "database" as const,
        label: "Postgres",
        catalogId: "db-pg",
        tech: "PostgreSQL",
        config: {},
      },
    },
  ];
  const edges = [{ id: "e1", source: "n1", target: "n2" }];
  const nfr = {
    users_per_day: 1000,
    budget_usd_month: null,
    availability_pct: null,
    latency_p99_ms: null,
    compliance: ["LGPD"],
    team_size: null,
    deadline_weeks: null,
    environments: {
      has_dev: true,
      has_staging: false,
      has_prod: false,
      has_ci_cd: false,
      has_backups: false,
      has_monitoring_plan: false,
    },
  };
  const md = toArchitectureMarkdown("Loja", nodes, edges, {
    context: "Checkout B2C",
    nfr,
    exportedAt: "2026-08-10T12:00:00.000Z",
  });
  assert.match(md, /^# Loja/m);
  assert.match(md, /## Contexto/);
  assert.match(md, /Checkout B2C/);
  assert.match(md, /## NFRs/);
  assert.match(md, /LGPD/);
  assert.match(md, /## Componentes/);
  assert.match(md, /FastAPI/);
  assert.match(md, /Postgres/);
  assert.match(md, /## Conexões/);
  assert.match(md, /FastAPI → Postgres/);
});
