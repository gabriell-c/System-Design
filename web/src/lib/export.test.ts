import assert from "node:assert/strict";
import test from "node:test";
import { register } from "node:module";

register(new URL("../../test/ts-ext-hooks.mjs", import.meta.url));

import type { Edge, Node } from "@xyflow/react";
import type { GraphExport } from "./export";
import type { CanvasNodeData as Cnd } from "./types";

function archNode(
  id: string,
  extra: {
    parentId?: string;
    label?: string;
    piiSensitivity?: "none" | "low" | "high";
    notes?: string;
    kind?: "backend" | "database";
  } = {},
): Node<Cnd> {
  return {
    id,
    type: "arch",
    position: { x: 0, y: 0 },
    ...(extra.parentId ? { parentId: extra.parentId } : {}),
    data: {
      kind: extra.kind ?? "backend",
      label: extra.label ?? id,
      catalogId: `cat-${id}`,
      tech: "FastAPI",
      config: {},
      ...(extra.piiSensitivity ? { piiSensitivity: extra.piiSensitivity } : {}),
      ...(extra.notes ? { notes: extra.notes } : {}),
    },
  } as unknown as Node<Cnd>;
}

function zoneNode(id: string, label: string): Node<Cnd> {
  return {
    id,
    type: "zone",
    position: { x: 0, y: 0 },
    data: { kind: "zone", zoneKind: "vpc", label },
  } as unknown as Node<Cnd>;
}

// ————— R1 — canonical deep-sort —————

test("canonicalExportPayload: shuffling nested key order gives the same hash (R1)", async () => {
  const { canonicalExportPayload, sha256Hex } = await import("./export");
  const a = {
    format: "system-design-saas.graph",
    version: 1,
    name: "A",
    context: "",
    nfr: { zeta: 1, alpha: { mid: 3, beta: [{ k2: 2, k1: 1 }] } },
    exportedAt: "2026-01-01T00:00:00.000Z",
    nodes: [{ id: "n1", data: { d2: "x", d1: "y" } }],
    edges: [{ e2: 2, e1: 1 }],
    analysis: null,
  } as unknown as Omit<GraphExport, "checksum">;
  const b = {
    format: "system-design-saas.graph",
    version: 1,
    name: "A",
    context: "",
    nfr: { alpha: { beta: [{ k1: 1, k2: 2 }], mid: 3 }, zeta: 1 },
    exportedAt: "2026-01-01T00:00:00.000Z",
    nodes: [{ data: { d1: "y", d2: "x" }, id: "n1" }],
    edges: [{ e1: 1, e2: 2 }],
    analysis: null,
  } as unknown as Omit<GraphExport, "checksum">;
  assert.equal(canonicalExportPayload(a), canonicalExportPayload(b));
  assert.equal(
    await sha256Hex(canonicalExportPayload(a)),
    await sha256Hex(canonicalExportPayload(b)),
  );

  // Arrays keep their order — reordering elements DOES change the hash.
  const c1 = { ...a, nodes: [{ id: "a" }, { id: "b" }] };
  const c2 = { ...a, nodes: [{ id: "b" }, { id: "a" }] };
  assert.notEqual(
    canonicalExportPayload(c1 as unknown as Omit<GraphExport, "checksum">),
    canonicalExportPayload(c2 as unknown as Omit<GraphExport, "checksum">),
  );
});

// ————— R2 — version gate + checksum hint —————

test("parseImportPayload rejects version 2 with pt-BR message (R2)", async () => {
  const { parseImportPayload } = await import("./export");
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

test("checksum mismatch message carries the other-version hint (R2)", async () => {
  const { parseImportPayload, toExportPayload } = await import("./export");
  const exported = await toExportPayload("X", [], [], null);
  exported.name = "X-tampered";
  await assert.rejects(
    () => parseImportPayload(exported),
    /checksum não corresponde — pode ter sido gerado por outra versão do Archia; remova o campo checksum/,
  );
});

// ————— R6 — PII count —————

test("countPiiNodes counts truthy piiSensitivity !== 'none', safe on junk (R6)", async () => {
  const { countPiiNodes } = await import("./pii");
  const nodes = [
    { data: { piiSensitivity: "high" } },
    { data: { piiSensitivity: "none" } },
    { data: {} },
    { data: null },
    null,
    "junk",
    42,
    { data: { piiSensitivity: "restricted" } },
    { other: 1 },
  ];
  assert.equal(countPiiNodes(nodes), 2);
});

// ————— R7 — filler out of the markdown package —————

test("markdown drops 'Como testar', fills footer without internal repo name (R7)", async () => {
  const { toArchitectureMarkdown } = await import("./export");
  const md = toArchitectureMarkdown("T", [], []);
  assert.doesNotMatch(md, /## Como testar/);
  assert.match(md, /_Architecture Package · Archia\./);
  assert.doesNotMatch(md, /system-design-saas/);
});

test("'AI — Runtime' heading only when zones or cards exist (R7)", async () => {
  const { toArchitectureMarkdown } = await import("./export");
  const { emptyNfr } = await import("./nfr");
  const nfr = { ...emptyNfr() };

  const mdEmpty = toArchitectureMarkdown("T", [], [], { nfr });
  assert.doesNotMatch(mdEmpty, /### AI — Runtime/);

  const mdCards = toArchitectureMarkdown("T", [archNode("c1")], [], { nfr });
  assert.match(mdCards, /### AI — Runtime/);
  assert.match(mdCards, /- Componentes e zonas listados acima \(0 zonas · 1 componente\(s\)\)\./);

  const mdZone = toArchitectureMarkdown("T", [zoneNode("z1", "VPC"), archNode("c1")], [], { nfr });
  assert.match(mdZone, /\(1 zonas · 1 componente\(s\)\)/);
});

test("summarizeNfr uses slo_* with fallback to legacy fields (R7)", async () => {
  const { toArchitectureMarkdown } = await import("./export");
  const { emptyNfr } = await import("./nfr");

  const withSlo = {
    ...emptyNfr(),
    slo_availability_pct: 99.95,
    slo_latency_p99_ms: 120,
    availability_pct: null,
    latency_p99_ms: null,
  };
  const mdSlo = toArchitectureMarkdown("T", [], [], { nfr: withSlo });
  assert.match(mdSlo, /- Resumo: .*99\.95%/);
  assert.match(mdSlo, /- Resumo: .*p99 120ms/);

  const withLegacy = {
    ...emptyNfr(),
    slo_availability_pct: null,
    slo_latency_p99_ms: null,
    availability_pct: 99.5,
    latency_p99_ms: 300,
  };
  const mdLegacy = toArchitectureMarkdown("T", [], [], { nfr: withLegacy });
  assert.match(mdLegacy, /- Resumo: .*99\.5%/);
  assert.match(mdLegacy, /- Resumo: .*p99 300ms/);
});

test("markdown date rendered in pt-BR local; raw string passes through (R12)", async () => {
  const { toArchitectureMarkdown } = await import("./export");
  const iso = "2026-08-10T12:00:00.000Z";
  const md = toArchitectureMarkdown("T", [], [], { exportedAt: iso });
  assert.ok(md.includes(`> Exportado em ${new Date(iso).toLocaleString("pt-BR")}`));

  const mdRaw = toArchitectureMarkdown("T", [], [], { exportedAt: "hoje" });
  assert.ok(mdRaw.includes("> Exportado em hoje"));
});

// ————— R9 — open comments section —————

test("comments section lists only open comments, author without the @domain (R9)", async () => {
  const { toArchitectureMarkdown } = await import("./export");
  const openText = "revisar o SLO de latência";
  const md = toArchitectureMarkdown("T", [], [], {
    comments: [
      { author: "gabri@archia.io", text: openText },
      { author: "maria", text: "já resolvido", resolved: true },
      { author: "pedro@x.com", text: "outro resolvido", resolved: true },
    ],
  });
  assert.match(md, /## Comentários abertos/);
  assert.ok(md.includes(`- **gabri**: ${openText}`));
  assert.doesNotMatch(md, /já resolvido|pedro/);

  assert.doesNotMatch(toArchitectureMarkdown("T", [], []), /## Comentários abertos/);
});

// ————— R12 — slug cap —————

test("slugifyFilename caps at 80 chars, re-trims dashes, keeps fallback (R12)", async () => {
  const { slugifyFilename } = await import("./export");
  assert.equal(slugifyFilename("a".repeat(200)).length, 80);
  // 80º caractere é um traço → re-trim remove o traço final.
  assert.equal(slugifyFilename("a".repeat(79) + " " + "b".repeat(100)), "a".repeat(79));
  assert.equal(slugifyFilename("///"), "arquitetura");
});

// ————— R15 — components CSV —————

test("buildComponentsCsv: zone via parentId, PII column, cost-view quoting (R15)", async () => {
  const { buildComponentsCsv } = await import("./export-components");
  const nodes: Node<Cnd>[] = [
    zoneNode("z1", "VPC Brasil"),
    archNode("c1", {
      parentId: "z1",
      label: 'Loja "Main";prod',
      kind: "database",
      piiSensitivity: "high",
      notes: "<b>nota</b>   rica",
    }),
    archNode("c2", { parentId: "ghost" }),
  ];
  const csv = buildComponentsCsv(nodes, [] as Edge[]);
  assert.ok(csv.startsWith("﻿"));
  const [header, line1, line2] = csv.slice(1).split("\n");
  assert.equal(header, "id;label;kind;catalogId;tech;zone;piiSensitivity;notas");
  assert.equal(line1, 'c1;"Loja ""Main"";prod";database;cat-c1;FastAPI;VPC Brasil;high;nota rica');
  // c2: label padrão = id ("c2"); zona "ghost" não existe no grafo → cai no
  // parentId bruto; PII/notaus ausentes → colunas vazias.
  assert.equal(line2, "c2;c2;backend;cat-c2;FastAPI;ghost;;");
});
