/**
 * P3.3.1 — Colaboração em tempo real via WebSocket (`/api/v1/ws/collab`).
 *
 * Contrato cliente (o servidor injeta identidade a partir do token — cookies
 * de mesma origem viajam sozinhas no WebSocket):
 * - `hello` NÃO carrega identidade declarada pelo usuário; o servidor envia
 *   eventos de presença com userId/userName confiáveis;
 * - close 4001 = autenticação falhou → PERMANENTE (sem reconexão);
 * - close 4003 + reason "forbidden" = sem acesso ao grafo → PERMANENTE;
 * - close 4003 + reason "room full" (e demais closes transitórios) →
 *   RETRY com backoff exponencial + jitter (base 2s, cap 30s);
 * - servidor manda heartbeat app-level `{"type":"ping"}` → cliente responde
 *   `{"type":"pong"}` imediatamente (R4);
 * - `{"type":"state-dropped","bytes":N}` = push >64KB descartado pelo
 *   servidor → seta a flag de sessão `stateDropped` (badge mostra alerta, R2);
 * - estado remoto é mesclado por elemento (per id): novo/alterado localmente
 *   vence, remoto deletado é removido, excalidraw é preservado (união).
 */

export type CollabPresence = {
  userId: string;
  displayName: string;
  color: string;
  lastSeen: number;
};

/** Erro permanente — o provider não tenta reconectar nestes casos. */
export type CollabAuthError = "auth" | "forbidden";

export type CollabSession = {
  graphId: string;
  connected: boolean;
  peers: CollabPresence[];
  docVersion: number;
  /** Populated em close 4001 (auth) / 4003+"forbidden". */
  authError: CollabAuthError | null;
  /**
   * R2 — servidor descartou um state-update >64KB: o sync em tempo real
   * ficou degradado para esta sessão (badge: ponto âmbar + tooltip).
   */
  stateDropped: boolean;
  /** Tamanho (bytes) do push descartado — presente quando `stateDropped`. */
  stateDroppedBytes: number | null;
};

export type GraphSnapshot = {
  nodes: unknown[];
  edges: unknown[];
  /** Elementos de desenho livre (Excalidraw) — preserve local state on merge. */
  excalidrawElements?: unknown[];
  /** Pass-through fields: só presentes quando o snapshot remoto os carrega. */
  name?: string;
  analysis?: unknown;
  context?: string | null;
  nfr?: unknown;
};

export type MergedGraphSnapshot = {
  nodes: unknown[];
  edges: unknown[];
  excalidrawElements: unknown[];
  name?: string;
  analysis?: unknown;
  context?: string | null;
  nfr?: unknown;
};

type TouchedSets = {
  /** ids de nós criados/alterados localmente desde o último merge remoto. */
  nodes: ReadonlySet<string>;
  edges: ReadonlySet<string>;
};

/** Hash por grupo de elementos: {id → JSON do elemento} (nós/arestas). */
export type HashGroups = {
  nodes: Map<string, string>;
  edges: Map<string, string>;
};

/** Resultado da classificação de close (R13b — função pura, testável). */
export type CloseDecision =
  | { retry: false; authError: CollabAuthError }
  | { retry: true };

type GraphListener = (snapshot: MergedGraphSnapshot) => void;

const COLORS = ["#6366f1", "#a78bfa", "#f472b6", "#34d399", "#fbbf24"];
const COLLAB_PATH = "/api/v1/ws/collab";
/** Coalescing de state-update: no máx. 1 mensagem de push a cada 300ms. */
const PUSH_THROTTLE_MS = 300;
/** Teto da fila offline: cada mensagem é um snapshot full (idempotente/LWW),
 *  então as mais antigas são suplantadas — descarta as que estouram o teto. */
const OFFLINE_QUEUE_MAX = 20;
/** R13b/c — base e teto do backoff exponencial de reconexão transitória. */
const RECONNECT_BASE_MS = 2000;
const RECONNECT_CAP_MS = 30_000;
/** Jitter soma até 50% do delay computado (sorteio testável por seed). */
const RECONNECT_JITTER_FRACTION = 0.5;

function hash(s: string): number {
  let h = 0;
  for (let i = 0; i < s.length; i++) {
    h = (Math.imul(h, 31) + s.charCodeAt(i)) | 0;
  }
  return h;
}

function elementId(item: unknown): string | null {
  if (typeof item !== "object" || item === null) return null;
  const id = (item as { id?: unknown }).id;
  return typeof id === "string" && id.length > 0 ? id : null;
}

/** {id → JSON do elemento} — diff/LWW e skip de push idêntico usam este mapa. */
export function hashByIds(items: unknown[]): Map<string, string> {
  const out = new Map<string, string>();
  for (const item of items) {
    const id = elementId(item);
    if (id) out.set(id, JSON.stringify(item));
  }
  return out;
}

/**
 * R14 — ids de nós cujo JSON mudou entre os dois mapas (flash de mudança
 * remota). Itens apagados no merge não flasheiam (saiu do canvas).
 */
export function diffNodeIds(current: Map<string, string>, previous: Map<string, string>): string[] {
  const out: string[] = [];
  for (const [id, h] of current) {
    if (previous.get(id) !== h) out.push(id);
  }
  return out;
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

/**
 * R13b/c — delay de reconexão transitória: base × 2^tentativas com cap,
 * mais jitter aleatório de até RECONNECT_JITTER_FRACTION (0–50%) do delay.
 * `jitter` é injetável para testes determinísticos (ex.: `() => 0`).
 */
export function reconnectDelay(attempt: number, jitter: () => number = Math.random): number {
  const capped = Math.min(RECONNECT_BASE_MS * 2 ** attempt, RECONNECT_CAP_MS);
  return Math.round(capped * (1 + jitter() * RECONNECT_JITTER_FRACTION));
}

/**
 * R13b — classificação de close (pura):
 * - 4001 (auth falhou) → permanente;
 * - 4003 + reason "forbidden" (sem acesso ao grafo) → permanente;
 * - 4003 "room full" e qualquer outro close → transitório (backoff + jitter).
 */
export function classifyClose(code: number, reason: string): CloseDecision {
  if (code === 4001) return { retry: false, authError: "auth" };
  if (code === 4003 && reason === "forbidden") return { retry: false, authError: "forbidden" };
  return { retry: true };
}

/**
 * R13a — há algo novo para enviar? Verdadeiro quando algum grupo (nós/
 * arestas) difere do último push. Idêntico → o push é pulado (mata o eco
 * A→B→A: applyRemote remoto altera a store → o efeito repusharia o mesmo
 * snapshot de volta).
 */
export function shouldPush(current: HashGroups, lastPushed: HashGroups): boolean {
  const differs = (a: Map<string, string>, b: Map<string, string>): boolean => {
    if (a.size !== b.size) return true;
    for (const [id, h] of a) {
      if (b.get(id) !== h) return true;
    }
    return false;
  };
  return differs(current.nodes, lastPushed.nodes) || differs(current.edges, lastPushed.edges);
}

/**
 * Last-writer-wins por elemento:
 * - id em `localTouched` (novo/alterado localmente) → versão local vence;
 * - id presente só no remoto → versão remota entra;
 * - id em ambos sem toque local → versão remota vence;
 * - id local inexistente no remoto e sem toque local → remoto deletou → sai.
 * Unrelated ids nunca são afetados. Excalidraw: união (locais primeiro).
 */
export function mergeGraphSnapshots(
  local: GraphSnapshot,
  remote: GraphSnapshot,
  localTouched: TouchedSets,
): MergedGraphSnapshot {
  const mergeGroup = (
    localItems: unknown[],
    remoteItems: unknown[],
    touched: ReadonlySet<string>,
  ): unknown[] => {
    const remoteById = new Map<string, unknown>();
    for (const item of remoteItems) {
      const id = elementId(item);
      if (id) remoteById.set(id, item);
    }
    const merged: unknown[] = [];
    const seen = new Set<string>();
    for (const item of localItems) {
      const id = elementId(item);
      if (!id) {
        merged.push(item);
        continue;
      }
      // Local só sobrevive se foi tocado localmente (novo ou alterado).
      if (touched.has(id)) {
        merged.push(item);
        seen.add(id);
      }
    }
    for (const [id, item] of remoteById) {
      if (!seen.has(id)) merged.push(item);
    }
    return merged;
  };

  const nodes = mergeGroup(local.nodes, remote.nodes, localTouched.nodes);
  const edges = mergeGroup(local.edges, remote.edges, localTouched.edges);

  const localExcalidraw = local.excalidrawElements ?? [];
  // Remoto sem excalidrawElements → não se perde nada: estado local inteiro.
  const excalidrawElements =
    remote.excalidrawElements === undefined
      ? [...localExcalidraw]
      : unionExcalidraw(localExcalidraw, remote.excalidrawElements);

  const out: MergedGraphSnapshot = { nodes, edges, excalidrawElements };
  if (remote.name !== undefined) out.name = remote.name;
  if (remote.analysis !== undefined) out.analysis = remote.analysis;
  if (remote.context !== undefined) out.context = remote.context;
  if (remote.nfr !== undefined) out.nfr = remote.nfr;
  return out;
}

function unionExcalidraw(local: unknown[], remote: unknown[]): unknown[] {
  const remoteById = new Map<string, unknown>();
  for (const item of remote) {
    const id = elementId(item);
    if (id) remoteById.set(id, item);
  }
  const localIds = new Set<string>();
  for (const item of local) {
    const id = elementId(item);
    if (id) localIds.add(id);
  }
  const out = [...local];
  for (const [id, item] of remoteById) {
    if (!localIds.has(id)) out.push(item);
  }
  return out;
}

/** Provider — estado element-wise syncado pela sala WS de colaboração. */
export class CollabProvider {
  private graphId: string;
  private listeners = new Set<(s: CollabSession) => void>();
  private graphListeners = new Set<GraphListener>();
  private session: CollabSession;
  private ws: WebSocket | null = null;
  private closed = false;
  /** Último estado local conhecido (nodes/edges/excalidraw + fields pass-through). */
  private lastLocal: GraphSnapshot;
  private baselineHashes: HashGroups | null = null;
  private lastPushedHashes: HashGroups;
  /** R13a — JSON do excalidraw incluído no último push (skip de echo). */
  private lastPushedExcalidrawJson: string;
  private touchedNodes = new Set<string>();
  private touchedEdges = new Set<string>();
  private offlineQueue: string[] = [];
  /** Última baseURL em que connect() foi chamado — reconexão deriva dela (sem hardcode). */
  private lastBaseURL: string | null = null;
  /** Coalesce push: no máximo uma state-update a cada PUSH_THROTTLE_MS. */
  private pushTimer: ReturnType<typeof setTimeout> | null = null;
  private pendingPush: string | null = null;
  /** R13b/c — tentativas de reconexão transitória (zera a cada open). */
  private reconnectAttempt = 0;

  constructor(graphId: string) {
    this.graphId = graphId;
    this.session = {
      graphId,
      connected: false,
      peers: [],
      docVersion: 0,
      authError: null,
      stateDropped: false,
      stateDroppedBytes: null,
    };
    this.lastLocal = { nodes: [], edges: [], excalidrawElements: [] };
    this.lastPushedHashes = { nodes: new Map(), edges: new Map() };
    this.lastPushedExcalidrawJson = JSON.stringify([]);
  }

  /** Seed inicial (estado carregado da API) — estabelece a baseline sem tocar "touched". */
  seedFromSnapshot(snapshot: GraphSnapshot): void {
    this.lastLocal = this.withExcalidraw(snapshot, []);
    this.baselineHashes = {
      nodes: hashByIds(snapshot.nodes),
      edges: hashByIds(snapshot.edges),
    };
    this.lastPushedHashes = {
      nodes: new Map(this.baselineHashes.nodes),
      edges: new Map(this.baselineHashes.edges),
    };
    this.lastPushedExcalidrawJson = JSON.stringify(snapshot.excalidrawElements ?? []);
    this.touchedNodes.clear();
    this.touchedEdges.clear();
  }

  /**
   * Local change: atualiza o estado local rastreado e (coalescido) envia a
   * sala uma `state-update` no máximo a cada PUSH_THROTTLE_MS.
   * Novo/alterado desde o último push entra no set de touched — usado para o
   * merge last-writer-wins.
   *
   * R13a — se os grupos de hashes (nós/arestas) estão idênticos ao último
   * push E o excalidraw não mudou, NADA é enviado (nem timer): é o caso do
   * eco, onde o applyRemote remoto acabou de igualar a store ao conteúdo
   * que já estava na sala.
   */
  pushLocalSnapshot(snapshot: GraphSnapshot): void {
    this.lastLocal = this.withExcalidraw(snapshot, this.lastLocal.excalidrawElements ?? []);
    const current: HashGroups = {
      nodes: hashByIds(snapshot.nodes),
      edges: hashByIds(snapshot.edges),
    };
    const excalidrawJson = JSON.stringify(snapshot.excalidrawElements ?? []);
    if (!shouldPush(current, this.lastPushedHashes) && excalidrawJson === this.lastPushedExcalidrawJson) {
      return;
    }
    this.markTouched(current);
    this.lastPushedExcalidrawJson = excalidrawJson;
    this.pendingPush = JSON.stringify({
      type: "state-update",
      graph_id: this.graphId,
      nodes: snapshot.nodes,
      edges: snapshot.edges,
      excalidraw_elements: snapshot.excalidrawElements ?? [],
    });
    if (this.pushTimer) return;
    this.pushTimer = setTimeout(() => {
      this.pushTimer = null;
      if (this.pendingPush === null) return;
      const message = this.pendingPush;
      this.pendingPush = null;
      this.send(message);
    }, PUSH_THROTTLE_MS);
  }

  private send(message: string): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(message);
    } else {
      this.offlineQueue.push(message);
      if (this.offlineQueue.length > OFFLINE_QUEUE_MAX) {
        this.offlineQueue.shift();
      }
    }
  }

  private markTouched(current: HashGroups): void {
    const diff = (items: Map<string, string>, group: "nodes" | "edges"): void => {
      const previous = this.lastPushedHashes[group];
      if (this.baselineHashes === null) {
        // Primeira observação = baseline (estado inicial vindo da API).
        this.baselineHashes = { nodes: new Map(current.nodes), edges: new Map(current.edges) };
      } else if (previous.size > 0) {
        for (const [id, h] of items) {
          if (previous.get(id) !== h) {
            const target = group === "nodes" ? this.touchedNodes : this.touchedEdges;
            target.add(id);
          }
        }
      }
      this.lastPushedHashes[group] = items;
    };
    diff(current.nodes, "nodes");
    diff(current.edges, "edges");
  }

  connect(baseURL: string): void {
    if (this.ws || this.closed) return;
    this.lastBaseURL = baseURL;
    const isLocal = /localhost|127\.0\.0\.1/i.test(baseURL);
    const base = isLocal ? `http://127.0.0.1:${new URL(baseURL).port}` : baseURL;
    const url = new URL(COLLAB_PATH, base)
      .toString()
      .replace(/^http:/, "ws:")
      .replace(/^https:/, "wss:");
    // WebSocket de mesma origem: cookies viajam automaticamente.
    this.ws = new WebSocket(url);
    this.ws.onopen = () => {
      this.reconnectAttempt = 0;
      // Sessão nova: o alerta de state-dropped é por sessão (R2) — zera.
      this.session = {
        ...this.session,
        connected: true,
        authError: null,
        peers: [],
        stateDropped: false,
        stateDroppedBytes: null,
      };
      this.emit();
      // hello SEM identidade — o servidor injeta presença a partir do token.
      this.ws?.send(JSON.stringify({ type: "hello", graph_id: this.graphId }));
      if (this.offlineQueue.length) {
        const pending = this.offlineQueue;
        this.offlineQueue = [];
        for (const message of pending) this.ws?.send(message);
      }
    };
    this.ws.onmessage = (event) => this.onMessage(event);
    this.ws.onclose = (event) => this.onClose(event);
  }

  private onMessage(event: MessageEvent): void {
    let m: Record<string, unknown>;
    try {
      m = JSON.parse(String(event.data)) as Record<string, unknown>;
    } catch {
      return;
    }
    switch (m.type) {
      case "hello-ack":
        this.session = { ...this.session, connected: true };
        this.emit();
        break;
      case "ping":
        // R4 — heartbeat app-level: o sweeper do servidor fecha sockets
        // sem pong há >75s; responde imediatamente (não é evento de estado).
        this.ws?.send(JSON.stringify({ type: "pong" }));
        break;
      case "state-dropped": {
        // R2 — push >64KB foi descartado: alerta no badge (âmbar + tooltip).
        const bytes = typeof m.bytes === "number" ? m.bytes : null;
        this.session = { ...this.session, stateDropped: true, stateDroppedBytes: bytes };
        this.emit();
        break;
      }
      case "snapshot":
      case "state-update":
        this.handleRemoteState(m);
        break;
      case "presence":
      case "presence-update": {
        // Presença 100% do servidor (identidade confiável do token).
        const raw = Array.isArray(m.peers) ? m.peers : [];
        const peers = (raw as Array<Record<string, unknown>>)
          .map((p) => {
            const userId = String(p.user_id ?? p.userId ?? "");
            if (!userId) return null;
            return {
              userId,
              displayName: String(p.user_name ?? p.displayName ?? ""),
              color:
                typeof p.color === "string"
                  ? p.color
                  : COLORS[Math.abs(hash(userId)) % COLORS.length]!,
              lastSeen: Date.now(),
            } as CollabPresence;
          })
          .filter((p): p is CollabPresence => p !== null);
        this.session = { ...this.session, peers };
        this.emit();
        break;
      }
      default:
        break;
    }
  }

  private handleRemoteState(m: Record<string, unknown>): void {
    const remote: GraphSnapshot = {
      nodes: asArray(m.nodes),
      edges: asArray(m.edges),
      excalidrawElements: m.excalidraw_elements === undefined ? undefined : asArray(m.excalidraw_elements),
      name: typeof m.name === "string" ? m.name : undefined,
      analysis: m.analysis === undefined ? undefined : m.analysis,
      context: typeof m.context === "string" ? m.context : m.context === null ? null : undefined,
      nfr: m.nfr,
    };
    const merged = mergeGraphSnapshots(this.lastLocal, remote, {
      nodes: this.touchedNodes,
      edges: this.touchedEdges,
    });
    // Re-sincroniza baseline com o estado mesclado: apenas toques locais
    // posteriores a este merge contam como "touched".
    this.lastLocal = this.withExcalidraw(merged, merged.excalidrawElements);
    this.baselineHashes = {
      nodes: hashByIds(merged.nodes),
      edges: hashByIds(merged.edges),
    };
    this.lastPushedHashes = {
      nodes: new Map(this.baselineHashes.nodes),
      edges: new Map(this.baselineHashes.edges),
    };
    this.lastPushedExcalidrawJson = JSON.stringify(merged.excalidrawElements);
    this.touchedNodes.clear();
    this.touchedEdges.clear();
    this.session = { ...this.session, docVersion: this.session.docVersion + 1 };
    this.graphListeners.forEach((listener) => listener(merged));
  }

  private withExcalidraw(snapshot: GraphSnapshot, fallback: unknown[]): GraphSnapshot {
    return {
      ...snapshot,
      excalidrawElements: snapshot.excalidrawElements ?? fallback,
    };
  }

  private onClose(event: CloseEvent): void {
    this.ws = null;
    const decision = classifyClose(event.code, event.reason);
    if (!decision.retry) {
      this.closed = true;
      this.offlineQueue = [];
    }
    this.session = {
      ...this.session,
      connected: false,
      authError: decision.retry ? this.session.authError : decision.authError,
    };
    this.emit();
    if (decision.retry && this.lastBaseURL) {
      // R13b/c — close transitório (4003 "room full", queda de rede, …):
      // backoff exponencial + jitter substitui o fixo de 2s.
      const delay = reconnectDelay(this.reconnectAttempt);
      this.reconnectAttempt += 1;
      setTimeout(() => {
        if (!this.closed && this.session.connected === false && this.lastBaseURL) {
          this.connect(this.lastBaseURL);
        }
      }, delay);
    }
  }

  close(): void {
    this.closed = true;
    if (this.pushTimer) {
      clearTimeout(this.pushTimer);
      this.pushTimer = null;
    }
    this.pendingPush = null;
    this.offlineQueue = [];
    this.ws?.close();
    this.ws = null;
    this.session = { ...this.session, connected: false };
  }

  subscribe(listener: (s: CollabSession) => void): () => void {
    this.listeners.add(listener);
    listener(this.session);
    return () => {
      this.listeners.delete(listener);
    };
  }

  onGraphChange(listener: GraphListener): () => void {
    this.graphListeners.add(listener);
    return () => {
      this.graphListeners.delete(listener);
    };
  }

  private emit(): void {
    this.listeners.forEach((l) => l(this.session));
  }
}

export function createCollabProvider(graphId: string): CollabProvider {
  return new CollabProvider(graphId);
}
