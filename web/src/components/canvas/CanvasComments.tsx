"use client";

import { MessageSquare, MessageSquarePlus, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useReactFlow } from "@xyflow/react";
import { api, ApiRateLimitError } from "@/lib/api";
import { classifyClose, reconnectDelay } from "@/lib/collab";
import { rateLimitMessage } from "@/lib/cost-view";
import { API_BASE } from "@/lib/api-base";
import { useGraphStore } from "@/lib/graph-store";
import type { CanvasComment, NodeComment } from "@/lib/types";

/**
 * P1.4.1 + P1.4.2 — Figma-style canvas comments with @mentions.
 * R15 — reconexão do WS de comentários com o backoff + jitter do provider
 * (mesmo helper `reconnectDelay`), re-list ao reabrir, toast em
 * `comment.deleted`, item otimista completo e pin com ícone/autor limpo.
 * N2 — close permanente (4001/4003, via `classifyClose`) PARA de reconectar.
 * S5 — "carregar mais" e o chip "+N mais" usam o contador SERVER
 * (itens do REST), não `comments.length` (otimistas/WS pulavam itens).
 * R14 — "carregar mais": paginação do GET (limit 50 padrão no servidor);
 * chip flutuante "+N mais" quando `has_more` (N = total - carregados).
 */
/** Linha do servidor (CommentOut) → comentário do canvas (shape do store). */
function mapRow(r: NodeComment): CanvasComment {
  return {
    id: r.id,
    nodeId: r.node_id ?? r.nodeId,
    text: r.text,
    author: r.author,
    created_at: r.created_at,
    position_x: r.position_x,
    position_y: r.position_y,
    resolved: r.resolved,
    assignee: r.assignee,
    mentions: r.mentions,
  };
}

export default function CanvasComments() {
  const graphId = useGraphStore((s) => s.graphId);
  const comments = useGraphStore((s) => s.canvasComments);
  const setCanvasComments = useGraphStore((s) => s.setCanvasComments);
  const pushUiNotice = useGraphStore((s) => s.pushUiNotice);
  const { screenToFlowPosition } = useReactFlow();
  const [mode, setMode] = useState(false);
  const [draft, setDraft] = useState("");
  const [pendingPos, setPendingPos] = useState<{ x: number; y: number } | null>(null);
  /** R14 — total do servidor (chip "+N mais": N = total - carregados). */
  const [commentsTotal, setCommentsTotal] = useState<number | null>(null);
  /** S5 — itens carregados do REST (páginas): próximo offset e base do chip.
   * Deliberadamente NÃO `comments.length` — este inclui otimistas/WS. */
  const [serverLoaded, setServerLoaded] = useState(0);
  const [loadMoreInFlight, setLoadMoreInFlight] = useState(false);

  /**
   * R14 — página do servidor (limit padrão 50, offset do chamador): atualiza
   * `commentsTotal` e (quando `append`) concatena ao que já está no store.
   * S5 — o contador server-based sai do offset PEDIDO + linhas recebidas
   * (não do estado): evita que o callback mude de identidade e derrube o
   * efeito do WS.
   */
  const fetchComments = useCallback(
    async (offset: number, append: boolean) => {
      if (!graphId) return;
      const page = await api.listComments(graphId, undefined, offset);
      setCommentsTotal(page.total);
      const rows = page.items.map(mapRow);
      setCanvasComments(append ? [...useGraphStore.getState().canvasComments, ...rows] : rows);
      setServerLoaded(append ? offset + rows.length : rows.length);
    },
    [graphId, setCanvasComments],
  );

  useEffect(() => {
    if (!graphId) return;
    let cancelled = false;
    void (async () => {
      try {
        await fetchComments(0, false);
      } catch (e) {
        // Falha de leitura não é crítica: avisa, mas não derruba o canvas.
        if (cancelled) return;
        console.error("[Comments] falha ao listar comentários:", e);
        // 429 segue o padrão dos painéis Cost/Threat (mensagem própria).
        pushUiNotice({
          type: "error",
          text:
            e instanceof ApiRateLimitError
              ? rateLimitMessage(e.retryAfter)
              : "Não foi possível carregar os comentários.",
        });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [graphId, fetchComments, pushUiNotice]);

  /** R14/S5 — "carregar mais": próxima página (offset SERVER) em append. */
  async function loadMore() {
    if (!graphId || loadMoreInFlight) return;
    setLoadMoreInFlight(true);
    try {
      await fetchComments(serverLoaded, true);
    } catch (e) {
      pushUiNotice({
        type: "error",
        text:
          e instanceof ApiRateLimitError
            ? rateLimitMessage(e.retryAfter)
            : "Não foi possível carregar mais comentários.",
      });
    } finally {
      setLoadMoreInFlight(false);
    }
  }

  // Real-time comment sync via shared collab WebSocket room.
  // R15 — close transitório: reconecta com o MESMO backoff + jitter do
  // provider (R13b/c, helper exportado de collab.ts); ao REABRIR, re-lista
  // (eventos perdidos durante a queda não chegam).
  useEffect(() => {
    if (!graphId || typeof window === "undefined") return;
    const wsUrl = API_BASE.replace(/^http/, "ws") + `/api/v1/ws/graphs/${graphId}`;
    let disposed = false;
    let reconnectAttempt = 0;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let openedOnce = false;
    let ws: WebSocket | null = null;

    function handleOpen() {
      reconnectAttempt = 0;
      ws?.send(JSON.stringify({ type: "hello", userId: "comments-listener", displayName: "Comments" }));
      // R15 — REABERTURA (não o open inicial, que o efeito de listagem já
      // fez): re-lista. Melhor esforço — falha aqui não avisa: a listagem
      // inicial já cobre o aviso e a próxima reconexão tenta de novo.
      if (openedOnce) {
        void fetchComments(0, false).catch(() => {
          /* best-effort: ver comentário acima (re-list em reabertura) */
        });
      }
      openedOnce = true;
    }

    function handleMessage(ev: MessageEvent) {
      try {
        const msg = JSON.parse(String(ev.data)) as {
          type?: string;
          comment?: {
            id: string;
            text?: string;
            author?: string;
            created_at?: string;
            position_x?: number | null;
            position_y?: number | null;
            resolved?: boolean;
            assignee?: string | null;
            mentions?: string[];
            node_id?: string | null;
            nodeId?: string | null;
          };
        };
        if (!msg.type?.startsWith("comment.") || !msg.comment) return;
        const current = useGraphStore.getState().canvasComments;
        if (msg.type === "comment.created") {
          if (current.some((c) => c.id === msg.comment!.id)) return;
          const c = msg.comment;
          setCanvasComments([
            ...current,
            {
              id: c.id,
              nodeId: c.node_id ?? c.nodeId,
              text: c.text ?? "",
              author: c.author ?? "?",
              created_at: c.created_at ?? new Date().toISOString(),
              position_x: c.position_x,
              position_y: c.position_y,
              resolved: c.resolved,
              assignee: c.assignee,
              mentions: c.mentions,
            },
          ]);
          pushUiNotice({ type: "info", text: `Novo comentário de ${c.author ?? "alguém"}` });
        } else if (msg.type === "comment.updated") {
          setCanvasComments(
            current.map((c) =>
              c.id === msg.comment!.id
                ? {
                    ...c,
                    text: msg.comment!.text ?? c.text,
                    resolved: msg.comment!.resolved ?? c.resolved,
                    assignee: msg.comment!.assignee ?? c.assignee,
                  }
                : c,
            ),
          );
        } else if (msg.type === "comment.deleted") {
          setCanvasComments(current.filter((c) => c.id !== msg.comment!.id));
          pushUiNotice({ type: "info", text: "Comentário removido" });
        }
      } catch {
        /* mensagem malformada do WS: ignora (contrato P2 é best-effort) */
      }
    }

    function handleClose(ev: CloseEvent) {
      ws = null;
      if (disposed) return;
      // N2 — close PERMANENTE (4001 auth / 4003 forbidden): NÃO reconecta —
      // sessão expirada/accesso revogado não volta, e o backoff antigo
      // loopava para sempre. Zera o contador e para.
      const decision = classifyClose(ev.code, ev.reason);
      if (!decision.retry) {
        reconnectAttempt = 0;
        return;
      }
      // R15 — close transitório: backoff exponencial + jitter (helper R13).
      const delay = reconnectDelay(reconnectAttempt);
      reconnectAttempt += 1;
      reconnectTimer = setTimeout(openSocket, delay);
    }

    function openSocket() {
      if (disposed) return;
      try {
        ws = new WebSocket(wsUrl);
      } catch {
        // URL inválida/WS indisponível: agenda nova tentativa (backoff).
        ws = null;
        reconnectTimer = setTimeout(openSocket, reconnectDelay(reconnectAttempt));
        reconnectAttempt += 1;
        return;
      }
      ws.onopen = () => handleOpen();
      ws.onmessage = (ev) => handleMessage(ev as MessageEvent);
      ws.onclose = handleClose;
    }

    openSocket();

    return () => {
      disposed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      ws?.close();
    };
  }, [graphId, setCanvasComments, pushUiNotice, fetchComments]);

  const onCanvasClick = useCallback(
    (e: React.MouseEvent) => {
      if (!mode || !graphId) return;
      const target = e.target as HTMLElement;
      if (target.closest(".canvas-comment-pin")) return;
      const pos = screenToFlowPosition({ x: e.clientX, y: e.clientY });
      setPendingPos(pos);
    },
    [mode, graphId, screenToFlowPosition],
  );

  async function submitComment() {
    if (!graphId || !pendingPos || !draft.trim()) return;
    try {
      const row = await api.createComment(graphId, {
        text: draft.trim(),
        position_x: pendingPos.x,
        position_y: pendingPos.y,
      });
      // R15 — item COMPLETO no estado otimista (resolved/assignee/nodeId):
      // o badge de contagem e o pin não dependem de campos ausentes.
      setCanvasComments([
        ...comments,
        {
          id: row.id,
          text: row.text,
          author: row.author,
          created_at: row.created_at,
          position_x: row.position_x,
          position_y: row.position_y,
          resolved: false,
          assignee: row.assignee ?? null,
          nodeId: row.node_id ?? null,
          mentions: row.mentions,
        },
      ]);
      setDraft("");
      setPendingPos(null);
      setMode(false);
      pushUiNotice({ type: "success", text: "Comentário adicionado." });
    } catch (err) {
      pushUiNotice({ type: "error", text: err instanceof Error ? err.message : "Falha" });
    }
  }

  return (
    <>
      <button
        type="button"
        className={`absolute left-3 top-3 z-20 rounded-lg border px-2 py-2 text-xs ${
          mode ? "border-[var(--accent)] bg-[var(--accent-muted)] text-indigo-100" : "border-[var(--border)] bg-black/40 text-slate-300"
        }`}
        onClick={() => setMode((v) => !v)}
        title="Comentários no canvas"
        aria-pressed={mode}
        aria-label="Comentários no canvas"
      >
        <MessageSquarePlus size={14} className="inline mr-1" />
        Comentar
      </button>

      <div
        className={mode ? "absolute inset-0 z-10 cursor-crosshair" : "pointer-events-none absolute inset-0 z-10"}
        onClick={onCanvasClick}
        aria-hidden={!mode}
      />

      {comments
        .filter((c) => c.position_x != null && c.position_y != null)
        .map((c) => (
          <CommentPin key={c.id} comment={c} />
        ))}

      {/* R14/S5 — "carregar mais": chip flutuante só quando há página
          seguinte (N = total do servidor - itens carregados do REST). */}
      {commentsTotal != null && commentsTotal > serverLoaded && (
        <button
          type="button"
          className="absolute bottom-3 left-3 z-20 rounded-full border border-[var(--border)] bg-[var(--surface-1)]/90 px-3 py-1.5 text-xs text-[var(--muted-fg)] backdrop-blur"
          onClick={() => void loadMore()}
          disabled={loadMoreInFlight}
        >
          +{commentsTotal - serverLoaded} mais comentários
        </button>
      )}

      {pendingPos && (
        <div
          className="canvas-comment-pin absolute z-30 w-56 rounded-xl border border-[var(--accent)]/40 bg-[var(--surface-1)] p-2 elev-3"
          style={{ left: pendingPos.x, top: pendingPos.y, transform: "translate(-50%, -100%)" }}
        >
          <textarea
            className="w-full rounded border border-[var(--border)] bg-black/30 px-2 py-1 text-xs text-slate-100"
            rows={3}
            placeholder="Comentário… use @email para mencionar"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
          />
          <div className="mt-1 flex gap-2">
            <button type="button" className="btn-ghost text-sm" onClick={() => void submitComment()}>
              Salvar
            </button>
            <button type="button" className="btn-ghost text-sm" onClick={() => setPendingPos(null)}>
              <X size={12} />
            </button>
          </div>
        </div>
      )}
    </>
  );
}

function CommentPin({ comment }: { comment: CanvasComment }) {
  const [open, setOpen] = useState(false);
  // R15 — autor é e-mail: exibe a parte antes do "@"; o e-mail completo fica
  // no tooltip (title) da linha de autor.
  const authorDisplay = comment.author.includes("@") ? comment.author.split("@")[0] : comment.author;
  const pinLabel = `Comentário de ${authorDisplay}${
    comment.resolved ? " (resolvido)" : ""
  }: ${comment.text}`;
  return (
    <div
      className="canvas-comment-pin absolute z-20"
      style={{
        left: comment.position_x ?? 0,
        top: comment.position_y ?? 0,
        transform: "translate(-50%, -50%)",
      }}
    >
      <button
        type="button"
        className={`flex h-6 w-6 items-center justify-center rounded-full border ${
          comment.resolved ? "border-slate-500 bg-slate-700 text-[var(--muted-fg)]" : "border-[var(--accent)] bg-[var(--accent)]/30 text-indigo-100"
        }`}
        onClick={() => setOpen((v) => !v)}
        aria-label={pinLabel}
        aria-expanded={open}
        aria-haspopup="true"
      >
        <MessageSquare size={12} aria-hidden />
      </button>
      {open && (
        <div
          role="dialog"
          aria-live="polite"
          aria-label={`Comentário de ${authorDisplay}`}
          className="absolute left-8 top-0 w-52 rounded-lg border border-[var(--border)] bg-[var(--surface-2)] p-2 text-xs text-slate-200 elev-2"
        >
          <p className="text-sm text-[var(--muted)]" title={comment.author}>
            {authorDisplay}
          </p>
          <p className="mt-1">{comment.text}</p>
          {comment.assignee && <p className="mt-1 text-indigo-300">@{comment.assignee}</p>}
        </div>
      )}
    </div>
  );
}
