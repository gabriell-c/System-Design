"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  createCollabProvider,
  diffNodeIds,
  hashByIds,
  type CollabAuthError,
  type CollabPresence,
  type CollabProvider,
  type MergedGraphSnapshot,
} from "@/lib/collab";
import { useAuthStore } from "@/lib/auth-store";
import { useGraphStore } from "@/lib/graph-store";
import type { AnalysisResult, CanvasNodeData, ProjectNfr } from "@/lib/types";
import type { Edge, Node } from "@xyflow/react";
import type { ExcalidrawElement } from "@excalidraw/excalidraw/element/types";
import { API_BASE } from "@/lib/api-base";

/** R2 — tooltip do estado state-dropped (push >64KB: sync degradada). */
const STATE_DROPPED_TIP =
  "Estado acima de 64KB — sync em tempo real indisponível. Use o botão Salvar.";

/** Duração de presença aproximada (pt-BR): <1min → "agora mesmo". */
function presenceDurationLabel(sinceMs: number, nowMs: number): string {
  const minutes = Math.round((nowMs - sinceMs) / 60_000);
  return minutes < 1 ? "agora mesmo" : `há ${minutes}min`;
}

/**
 * Wires real-time collaboration for the active graph when the user is
 * authenticated. Presence is server-injected (token-trusted); remote state is
 * merged element-wise and applied through graph-store.applyRemote — no undo
 * entry, no dirty flag, no Excalidraw clobber.
 *
 * R14 — peers dedupados por userId (o servidor pode listar o mesmo usuário
 * 2×, duas sockets); contagem "Você + N"; popover com nome + duração; flash
 * de mudança remota (ids com JSON alterado → applyRemote com flashIds).
 */
export default function CollabPresenceBadge() {
  const graphId = useGraphStore((s) => s.graphId);
  const nodes = useGraphStore((s) => s.nodes);
  const edges = useGraphStore((s) => s.edges);
  const excalidrawElements = useGraphStore((s) => s.excalidrawElements);
  const applyRemote = useGraphStore((s) => s.applyRemote);
  const user = useAuthStore((s) => s.user);
  const unresolvedComments = useGraphStore(
    (s) => s.canvasComments.filter((c) => !c.resolved).length,
  );
  const [peers, setPeers] = useState<CollabPresence[]>([]);
  const [connected, setConnected] = useState(false);
  const [authError, setAuthError] = useState<CollabAuthError | null>(null);
  const [stateDropped, setStateDropped] = useState(false);
  const [popoverOpen, setPopoverOpen] = useState(false);
  const providerRef = useRef<CollabProvider | null>(null);
  const badgeRef = useRef<HTMLButtonElement>(null);
  /** Primeiro avisto de cada peer (duração de presença no popover). */
  const firstSeenRef = useRef<Map<string, number>>(new Map());
  /** Último snapshot mesclado (hash por id) — base do diff de flash (R14). */
  const lastMergedHashesRef = useRef<Map<string, string> | null>(null);

  // R14 — dedup de peers por userId (mesmo usuário pode ter duas sockets).
  const uniquePeers = useMemo(() => {
    const byUser = new Map<string, CollabPresence>();
    for (const p of peers) {
      if (!byUser.has(p.userId)) byUser.set(p.userId, p);
    }
    return [...byUser.values()];
  }, [peers]);

  // One provider per graph: seed from the live store state (fresh read, not a
  // stale closure) and apply remote merges through applyRemote.
  useEffect(() => {
    if (!graphId || !user) return;
    const provider = createCollabProvider(graphId);
    providerRef.current = provider;

    const state = useGraphStore.getState();
    provider.seedFromSnapshot({
      nodes: state.nodes,
      edges: state.edges,
      excalidrawElements: state.excalidrawElements,
      name: state.name,
      context: state.context,
      nfr: state.nfr,
    });

    provider.connect(API_BASE);

    const unsubscribe = provider.subscribe((s) => {
      setPeers(s.peers);
      setConnected(s.connected);
      setAuthError(s.authError);
      // R2 — flag de state-dropped da sessão: ponto âmbar + tooltip no badge.
      setStateDropped(s.stateDropped);
    });

    const unsubscribeGraph = provider.onGraphChange((merged: MergedGraphSnapshot) => {
      // R14 — flash de mudança remota: diff contra o último mesclado (ref);
      // o primeiro merge não tem base (snapshot inicial da sala) → sem flash.
      const currentHashes = hashByIds(merged.nodes ?? []);
      const previous = lastMergedHashesRef.current;
      lastMergedHashesRef.current = currentHashes;
      const changed = previous ? diffNodeIds(currentHashes, previous) : [];
      applyRemote({
        nodes: (merged.nodes ?? []) as Node<CanvasNodeData>[],
        edges: (merged.edges ?? []) as Edge[],
        excalidrawElements: (merged.excalidrawElements ?? []) as ExcalidrawElement[],
        // Pass-through apenas quando o snapshot remoto carrega o campo —
        // undefined nunca sobrescreve o estado local.
        name: merged.name,
        analysis:
          merged.analysis !== undefined ? (merged.analysis as AnalysisResult) : undefined,
        context: merged.context,
        nfr: merged.nfr !== undefined ? (merged.nfr as ProjectNfr) : undefined,
        // R14/c — nós alterados no merge (vazio no primeiro merge).
        flashIds: changed.length > 0 ? changed : undefined,
      });
    });

    return () => {
      unsubscribe();
      unsubscribeGraph();
      provider.close();
      providerRef.current = null;
      lastMergedHashesRef.current = null;
      setPeers([]);
      setConnected(false);
      setAuthError(null);
      setStateDropped(false);
    };
  }, [graphId, user, applyRemote]);

  // Push local structural changes (throttled by the provider).
  useEffect(() => {
    const provider = providerRef.current;
    if (!provider) return;
    provider.pushLocalSnapshot({
      nodes,
      edges,
      excalidrawElements,
    });
  }, [nodes, edges, excalidrawElements]);

  /** Popover: rastreia primeiro avisto por peer (limpa quem saiu) e atualiza
   * as durações a cada 30s enquanto aberto (coarse, conforme R14).
   * `popoverNow` vive em state (e não Date.now() no render — regra de
   * pureza): atualizado na abertura e no intervalo. */
  const [popoverNow, setPopoverNow] = useState(0);
  useEffect(() => {
    const firstSeen = firstSeenRef.current;
    const now = Date.now();
    const active = new Set(uniquePeers.map((p) => p.userId));
    for (const uid of [...firstSeen.keys()]) {
      if (!active.has(uid)) firstSeen.delete(uid);
    }
    for (const p of uniquePeers) {
      if (!firstSeen.has(p.userId)) firstSeen.set(p.userId, now);
    }
  }, [uniquePeers]);

  useEffect(() => {
    if (!popoverOpen) return;
    setPopoverNow(Date.now());
    const t = setInterval(() => setPopoverNow(Date.now()), 30_000);
    return () => clearInterval(t);
  }, [popoverOpen]);

  // Popover fecha em clique fora (mousedown em document, ref do badge).
  useEffect(() => {
    if (!popoverOpen) return;
    const onDown = (e: MouseEvent) => {
      const target = e.target;
      if (target instanceof Element && badgeRef.current && !badgeRef.current.contains(target)) {
        setPopoverOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [popoverOpen]);

  if (!user) return null;

  if (authError) {
    return (
      <div
        className="flex items-center gap-1.5 rounded-full border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs text-rose-300"
        title={
          authError === "auth"
            ? "Autenticação da colaboração falhou (código 4001) — verifique a sessão e recarregue."
            : "Acesso ao grafo negado pelo servidor (código 4003, reason 'forbidden')."
        }
      >
        <span className="h-1.5 w-1.5 rounded-full bg-rose-400" />
        {authError === "auth" ? "Colaboração indisponível (autenticação)" : "Sem acesso à sala"}
        {unresolvedComments > 0 && (
          <span className="ml-1 rounded-full bg-white/10 px-1.5 py-px">{unresolvedComments} comentários</span>
        )}
      </div>
    );
  }

  const dotClass = stateDropped
    ? "bg-amber-400"
    : connected
      ? "bg-emerald-400"
      : "bg-amber-400 animate-pulse";
  const tip = stateDropped
    ? STATE_DROPPED_TIP
    : connected
      ? "Sincronização em tempo real ativa"
      : "Colaboração não conectada — tentando reconectar…";

  return (
    <div className="relative">
      <button
        ref={badgeRef}
        type="button"
        className="flex cursor-pointer items-center gap-1.5 rounded-full border border-[var(--border)] bg-[var(--surface-1)] px-3 py-1.5 text-xs text-[var(--muted-fg)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
        title={tip}
        aria-expanded={popoverOpen}
        onClick={() => {
          setPopoverNow(Date.now());
          setPopoverOpen((v) => !v);
        }}
      >
        <span
          className={`h-1.5 w-1.5 rounded-full ${dotClass}`}
        />
        <span className="text-[var(--fg)]">Você + {uniquePeers.length}</span>
        <div className="flex -space-x-1.5">
          {uniquePeers.slice(0, 4).map((p) => (
            <span
              key={p.userId}
              className="flex h-5 w-5 items-center justify-center rounded-full border border-[var(--surface-1)] text-[10px] font-semibold text-white"
              style={{ backgroundColor: p.color }}
              title={p.displayName}
            >
              {p.displayName.slice(0, 1).toUpperCase() || "?"}
            </span>
          ))}
        </div>
        {unresolvedComments > 0 && (
          <span className="ml-1 rounded-full bg-indigo-500/15 px-1.5 py-px text-indigo-300">
            {unresolvedComments} comentários
          </span>
        )}
      </button>

      {popoverOpen && (
        <div className="absolute left-0 top-full z-30 mt-1.5 w-56 rounded-lg border border-[var(--border)] bg-[var(--surface-1)] p-2.5 text-xs elev-3">
          <p className="mb-1.5 font-semibold text-[var(--fg)]">Na sala</p>
          {uniquePeers.length === 0 ? (
            <p className="text-[var(--muted)]">Só você por aqui.</p>
          ) : (
            <ul className="space-y-1">
              {uniquePeers.map((p) => (
                <li key={p.userId} className="flex items-center gap-1.5">
                  <span
                    className="h-2 w-2 shrink-0 rounded-full"
                    style={{ backgroundColor: p.color }}
                    aria-hidden
                  />
                  <span className="truncate text-[var(--fg)]">{p.displayName}</span>
                  <span className="ml-auto shrink-0 text-[var(--muted-fg)]">
                    {presenceDurationLabel(firstSeenRef.current.get(p.userId) ?? popoverNow, popoverNow)}
                  </span>
                </li>
              ))}
            </ul>
          )}
          <p className="mt-2 text-[10px] text-[var(--muted-fg)]">papéis (dono/senior/ACL) = roadmap</p>
        </div>
      )}
    </div>
  );
}
