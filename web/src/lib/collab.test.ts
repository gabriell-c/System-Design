import assert from "node:assert/strict";
import test from "node:test";
import { register } from "node:module";
import {
  classifyClose,
  CollabProvider,
  createCollabProvider,
  diffNodeIds,
  hashByIds,
  mergeGraphSnapshots,
  reconnectDelay,
  shouldPush,
  type CollabSession,
  type HashGroups,
} from "./collab.ts";

// Reescreve importadores relativos sem extensão ("./graph-store") para ".ts"
// no import dinâmico abaixo — os módulos de produção usam specifiers sem extensão.
register(new URL("../../test/ts-ext-hooks.mjs", import.meta.url));

type T = ReadonlySet<string>;
const none: T = new Set();
const id = (s: string) => [s];

/**
 * Merge element-wise (LWW por id):
 * - localTouched = ids criados/alterados localmente desde o último merge remoto;
 * - id tocado localmente vence; id não tocado cede para o remoto (incluindo remoção);
 * - excalidraw preservado (união quando remoto carrega elementos).
 */

test("merge: local touched node wins over concurrent remote edit (LWW)", () => {
  const local = {
    nodes: [{ id: "a", label: "local-v2" }, { id: "b", label: "shared" }],
    edges: [{ id: "e1", source: "a", target: "b" }],
    excalidrawElements: [{ id: "x", type: "rectangle", x: 1 }],
  };
  const remote = {
    nodes: [{ id: "a", label: "remote-v1" }, { id: "b", label: "remote-b" }],
    edges: [{ id: "e2", source: "b", target: "c" }],
    excalidrawElements: [{ id: "y", type: "line", x: 2 }],
  };
  const merged = mergeGraphSnapshots(local, remote, { nodes: new Set(id("a")), edges: none });
  // "a" tocado localmente → versão local vence; "b" não tocado → remota vence.
  assert.deepEqual(
    merged.nodes.map((n) => (n as { label: string }).label),
    ["local-v2", "remote-b"],
  );
});

test("merge: remote delete removes untouched local node", () => {
  const local = {
    nodes: [{ id: "a" }, { id: "gone" }],
    edges: [{ id: "e-gone", source: "gone", target: "a" }],
  };
  const remote = { nodes: [{ id: "a" }], edges: [] };
  const merged = mergeGraphSnapshots(local, remote, { nodes: none, edges: none });
  assert.deepEqual(merged.nodes.map((n) => (n as { id: string }).id), ["a"]);
  assert.deepEqual(merged.edges, []);
});

test("merge: remote-only elements enter the local state", () => {
  const local = { nodes: [{ id: "a" }], edges: [] };
  const remote = { nodes: [{ id: "a" }, { id: "remote-new" }], edges: [{ id: "e-r", source: "a", target: "remote-new" }] };
  const merged = mergeGraphSnapshots(local, remote, { nodes: none, edges: none });
  assert.deepEqual(merged.nodes.map((n) => (n as { id: string }).id), ["a", "remote-new"]);
  assert.deepEqual(merged.edges.map((e) => (e as { id: string }).id), ["e-r"]);
});

test("merge: unrelated local elements are never clobbered", () => {
  const local = {
    nodes: [
      { id: "touched", label: "mine" },
      { id: "untouched-shared", label: "old" },
      { id: "local-only" },
    ],
    edges: [],
  };
  const remote = {
    nodes: [
      { id: "touched", label: "theirs" },
      { id: "untouched-shared", label: "newer" },
    ],
    edges: [],
  };
  const merged = mergeGraphSnapshots(local, remote, {
    nodes: new Set(id("touched")),
    edges: none,
  });
  const byId = new Map(merged.nodes.map((n) => [(n as { id: string }).id, n as { label?: string }]));
  assert.equal(byId.get("touched")?.label, "mine"); // LWW local
  assert.equal(byId.get("untouched-shared")?.label, "newer"); // remoto venceu
  assert.equal(byId.has("local-only"), false); // remoto não o enviou → removido
});

test("merge: excalidraw elements are preserved when remote omits them", () => {
  const local = {
    nodes: [],
    edges: [],
    excalidrawElements: [{ id: "x", type: "rectangle" }],
  };
  const remote = { nodes: [{ id: "n" }], edges: [] };
  const merged = mergeGraphSnapshots(local, remote, { nodes: none, edges: none });
  assert.deepEqual(merged.excalidrawElements, [{ id: "x", type: "rectangle" }]);
});

test("merge: excalidraw union when remote carries elements", () => {
  const local = {
    nodes: [],
    edges: [],
    excalidrawElements: [{ id: "x" }, { id: "shared", v: 1 }],
  };
  const remote = {
    nodes: [],
    edges: [],
    excalidrawElements: [{ id: "shared", v: 2 }, { id: "y" }],
  };
  const merged = mergeGraphSnapshots(local, remote, { nodes: none, edges: none });
  const ids = merged.excalidrawElements.map((e) => (e as { id: string }).id);
  // locais primeiro; "shared" local (v:1) fica, remoto adiciona "y"
  assert.deepEqual(ids, ["x", "shared", "y"]);
});

// ── applyRemote: store-level — no undo entry, no dirty flag ────────────────

test("applyRemote: updates nodes/edges without undo, without dirty, without clearing excalidraw", async () => {
  const { useGraphStore } = await import("./graph-store");
  const store = () => useGraphStore.getState();

  const excalidrawSample = [{ id: "exc-1", type: "rectangle", x: 0, y: 0 } as never];
  useGraphStore.setState({
    nodes: [{ id: "a", type: "arch", data: { kind: "arch", catalogId: "db", label: "A" } } as never],
    edges: [],
    excalidrawElements: excalidrawSample,
    dirty: false,
    past: [],
    future: [],
  });

  store().applyRemote({
    nodes: [{ id: "b", type: "arch", data: { kind: "arch", catalogId: "cache", label: "B" } } as never],
    edges: [],
  });

  const s = store();
  assert.deepEqual(s.nodes.map((n) => n.id), ["b"]);
  assert.equal(s.dirty, false, "remote apply must NOT mark dirty (nada de auto-save alheio)");
  assert.equal(s.past.length, 0, "remote apply must NOT push undo entries");
  assert.deepEqual(s.excalidrawElements, excalidrawSample, "excalidraw untouched when payload omits it");
});

test("applyRemote: omits fields → state untouched", async () => {
  const { useGraphStore } = await import("./graph-store");
  const before = useGraphStore.getState();
  useGraphStore.setState({ dirty: false, past: [] });
  useGraphStore.getState().applyRemote({});
  const after = useGraphStore.getState();
  assert.equal(after.nodes, before.nodes, "empty payload must not replace nodes");
  assert.equal(after.excalidrawElements, before.excalidrawElements);
  assert.equal(after.dirty, false);
});

// ── R13 — helpers puros: backoff, classificação de close, skip de push, diff de flash ──

test("reconnectDelay: base 2s, crescimento ×2, cap 30s (jitter seed = 0)", () => {
  const semJitter = () => 0;
  assert.equal(reconnectDelay(0, semJitter), 2000);
  assert.equal(reconnectDelay(1, semJitter), 4000);
  assert.equal(reconnectDelay(2, semJitter), 8000);
  assert.equal(reconnectDelay(3, semJitter), 16000);
  assert.equal(reconnectDelay(4, semJitter), 30000, "32s estoura o cap → 30s");
  assert.equal(reconnectDelay(50, semJitter), 30000, "cap permanece em tentativas altas");
});

test("reconnectDelay: jitter injetável soma até 50% do delay", () => {
  assert.equal(reconnectDelay(0, () => 0.5), 2500, "2s × (1 + 0.5×0.5)");
  assert.equal(reconnectDelay(2, () => 1), 12000, "8s × (1 + 0.5)");
  // jitter em [0,1) nunca ultrapassa a fração de 50%.
  for (const attempt of [0, 3, 40]) {
    const lo = reconnectDelay(attempt, () => 0);
    const hi = reconnectDelay(attempt, () => 1);
    assert.ok(hi - lo <= lo * 0.5 + 1, "jitter limitado a 50% do delay");
  }
});

test("classifyClose: 4001 → permanente (sem retry)", () => {
  assert.deepEqual(classifyClose(4001, "unauthorized"), { retry: false, authError: "auth" });
});

test("classifyClose: 4003 reason 'forbidden' → permanente (sem retry)", () => {
  assert.deepEqual(classifyClose(4003, "forbidden"), { retry: false, authError: "forbidden" });
});

test("classifyClose: 4003 'room full' e closes normais → transitório (retry)", () => {
  assert.deepEqual(classifyClose(4003, "room full"), { retry: true });
  assert.deepEqual(classifyClose(4003, "message too large"), { retry: true });
  assert.deepEqual(classifyClose(1006, ""), { retry: true });
});

test("shouldPush: grupos idênticos → false; qualquer diferença → true", () => {
  const ultimo: HashGroups = {
    nodes: new Map([["n1", JSON.stringify({ id: "n1" })]]),
    edges: new Map([["e1", JSON.stringify({ id: "e1", source: "n1" })]]),
  };
  // Mesma referência de conteúdo (echo) → não há o que enviar.
  assert.equal(shouldPush({ nodes: new Map(ultimo.nodes), edges: new Map(ultimo.edges) }, ultimo), false);
  // Hash de nó alterado → envia.
  const nodeAlterado: HashGroups = {
    nodes: new Map([["n1", JSON.stringify({ id: "n1", x: 5 })]]),
    edges: new Map(ultimo.edges),
  };
  assert.equal(shouldPush(nodeAlterado, ultimo), true);
  // Nó novo → envia (tamanho do grupo já basta para decidir).
  const nodeNovo: HashGroups = {
    nodes: new Map([["n1", JSON.stringify({ id: "n1" })], ["n2", "{}"]]),
    edges: new Map(),
  };
  assert.equal(shouldPush(nodeNovo, ultimo), true);
});

test("diffNodeIds: ids com JSON alterado flasheiam; remoção não", () => {
  const previous = hashByIds([{ id: "a" }, { id: "b" }]);
  // "b" alterado no remoto → flash em "b".
  assert.deepEqual(diffNodeIds(hashByIds([{ id: "a" }, { id: "b", x: 9 }]), previous), ["b"]);
  // "b" removido no remoto → sai do mapa atual → nada para flashar.
  assert.deepEqual(diffNodeIds(hashByIds([{ id: "a" }]), previous), []);
});

// ── R13/R2 — provider com WebSocket fake: eco, pong, state-dropped, closes ──

class FakeWebSocket {
  static readonly OPEN = 1;
  static instances: FakeWebSocket[] = [];
  readonly readyState = 1;
  readonly sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;

  constructor(_url: string) {
    FakeWebSocket.instances.push(this);
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {
    /* noop */
  }
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/**
 * Provider sobre FakeWebSocket: seed do mesmo grafo usado nos testes,
 * socket "aberto" (onopen disparado à mão). Restaura o global e fecha o
 * provider no finally (sem timers pendurados).
 */
async function withFakeSocket(fn: (ws: FakeWebSocket, provider: CollabProvider) => Promise<void>): Promise<void> {
  const realWebSocket = globalThis.WebSocket;
  const realSetTimeout = globalThis.setTimeout;
  globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket;
  FakeWebSocket.instances = [];
  const provider = createCollabProvider("g1");
  provider.seedFromSnapshot({ nodes: [{ id: "a" }], edges: [] });
  provider.connect("http://127.0.0.1:8000");
  const ws = FakeWebSocket.instances[0]!;
  ws.onopen!(); // socket aberto (hello já enviado)
  try {
    await fn(ws, provider);
  } finally {
    provider.close();
    globalThis.WebSocket = realWebSocket;
    globalThis.setTimeout = realSetTimeout;
  }
}

test("pushLocalSnapshot: snapshot idêntico ao último push → ws.send NÃO é chamado (eco)", async () => {
  await withFakeSocket(async (ws, provider) => {
    const base = ws.sent.length; // hello
    provider.pushLocalSnapshot({ nodes: [{ id: "a" }], edges: [] });
    await sleep(350); // > PUSH_THROTTLE_MS (300)
    assert.equal(ws.sent.length, base, "eco (mesmo conteúdo) não envia state-update");
    provider.pushLocalSnapshot({ nodes: [{ id: "a", x: 1 }], edges: [] });
    await sleep(350);
    assert.equal(ws.sent.length, base + 1, "conteúdo de fato novo envia");
    assert.equal(JSON.parse(ws.sent[base]!).type, "state-update");
  });
});

test("ping: provider responde pong imediatamente (heartbeat app-level)", async () => {
  await withFakeSocket(async (ws) => {
    const base = ws.sent.length;
    ws.onmessage!({ data: JSON.stringify({ type: "ping" }) } as unknown as MessageEvent);
    assert.equal(ws.sent.length, base + 1);
    assert.deepEqual(JSON.parse(ws.sent[base]!), { type: "pong" });
  });
});

test("state-dropped: seta a flag de sessão (stateDropped + bytes) e emite", async () => {
  await withFakeSocket(async (ws, provider) => {
    let session: CollabSession | null = null;
    const unsub = provider.subscribe((s) => {
      session = s;
    });
    assert.equal(session?.stateDropped, false, "flag inicia falsa");
    ws.onmessage!({ data: JSON.stringify({ type: "state-dropped", bytes: 70_000 }) } as unknown as MessageEvent);
    assert.equal(session?.stateDropped, true);
    assert.equal(session?.stateDroppedBytes, 70_000);
    unsub();
  });
});

test("close 4001 → permanente: authError 'auth' e sem nova tentativa de conexão", async () => {
  await withFakeSocket(async (ws, provider) => {
    const sockets = FakeWebSocket.instances.length;
    let session: CollabSession | null = null;
    const unsub = provider.subscribe((s) => {
      session = s;
    });
    ws.onclose!({ code: 4001, reason: "unauthorized" } as unknown as CloseEvent);
    assert.equal(session?.connected, false);
    assert.equal(session?.authError, "auth");
    // Provider fechado: connect() vira no-op (não reabre socket).
    provider.connect("http://127.0.0.1:8000");
    assert.equal(FakeWebSocket.instances.length, sockets, "4001 não agendar reconexão");
    unsub();
  });
});

test("close 4003 'forbidden' → permanente: authError 'forbidden', sem reconexão", async () => {
  await withFakeSocket(async (ws, provider) => {
    const sockets = FakeWebSocket.instances.length;
    let session: CollabSession | null = null;
    const unsub = provider.subscribe((s) => {
      session = s;
    });
    ws.onclose!({ code: 4003, reason: "forbidden" } as unknown as CloseEvent);
    assert.equal(session?.connected, false);
    assert.equal(session?.authError, "forbidden");
    provider.connect("http://127.0.0.1:8000");
    assert.equal(FakeWebSocket.instances.length, sockets, "4003+forbidden não agenda reconexão");
    unsub();
  });
});

test("close 4003 'room full' → transitório: retry agendado com backoff + jitter", async () => {
  await withFakeSocket(async (ws, provider) => {
    const delays: number[] = [];
    const realSetTimeout = globalThis.setTimeout;
    globalThis.setTimeout = ((fn: () => void, ms?: number, ...args: unknown[]) => {
      delays.push(ms ?? 0);
      // Executa a reconexão imediatamente (sem esperar o backoff no teste).
      return realSetTimeout(fn, 0, ...args) as ReturnType<typeof setTimeout>;
    }) as typeof setTimeout;
    try {
      let session: CollabSession | null = null;
      const unsub = provider.subscribe((s) => {
        session = s;
      });
      const sockets = FakeWebSocket.instances.length;
      ws.onclose!({ code: 4003, reason: "room full" } as unknown as CloseEvent);
      assert.equal(session?.connected, false);
      assert.equal(session?.authError, null, "room full segue transitório (sem authError)");
      await sleep(10); // flush do macrotask da reconexão agendada
      // Filtra os delays de reconexão (≥2s) — o sleep(10) acima também passa
      // pelo setTimeout patcheado e não é retry.
      const retryDelays = delays.filter((d) => d >= 1000);
      assert.equal(retryDelays.length, 1, "exatamente 1 retry agendado");
      assert.ok(retryDelays[0]! >= 2000 && retryDelays[0]! <= 3000, `delay 1ª tentativa em [2s, 3s], veio ${retryDelays[0]}`);
      assert.equal(FakeWebSocket.instances.length, sockets + 1, "novo socket criado pela reconexão");
      unsub();
    } finally {
      globalThis.setTimeout = realSetTimeout;
    }
  });
});
