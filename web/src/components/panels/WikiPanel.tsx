"use client";

import { AlertTriangle, BookOpen, Copy, Loader2, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, ApiRateLimitError } from "@/lib/api";
import { useApiEffect } from "@/hooks/useApiEffect";
import { rateLimitMessage } from "@/lib/cost-view";
import { useGraphStore } from "@/lib/graph-store";
import { downloadText, slugifyFilename } from "@/lib/export";
import { copyToClipboard } from "@/lib/clipboard";
import type { LiveDocResult } from "@/lib/types";

function errorMessage(e: unknown): string {
  // 429 do rate_limit_wiki ganha a mensagem específica com retryAfter
  // (mesma helper do CostPanel/GovernancePanel); demais erros → mensagem crua.
  return e instanceof ApiRateLimitError
    ? rateLimitMessage(e.retryAfter)
    : e instanceof Error
      ? e.message
      : "Erro";
}

/**
 * R8 (plano docviva-iac) — Wiki viva com estados explícitos: skeleton de
 * loading, error inline + "Tentar novamente" (tick — refaz SOMENTE o fetch
 * do doc, padrão GovernancePanel) e hint de canvas-sujo. Re-fetch na
 * transição de save para "saved" (lastSaveStatusRef, padrão CostPanel);
 * 429 → rateLimitMessage; `pii_count` (campo aditivo do wire) vira chip
 * âmbar "{N} PII" quando > 0.
 */
export default function WikiPanel() {
  const graphId = useGraphStore((s) => s.graphId);
  const name = useGraphStore((s) => s.name);
  const saveStatus = useGraphStore((s) => s.saveStatus);
  // Ruling (mesmo do CostPanel/ResiliencePanel): a store já tem a flag —
  // `dirty` (document-slice) e `saveStatus === "dirty"` (save-slice).
  const dirty = useGraphStore((s) => s.dirty || s.saveStatus === "dirty");

  const [doc, setDoc] = useState<LiveDocResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retryTick, setRetryTick] = useState(0);
  const [saveTick, setSaveTick] = useState(0);
  const [copied, setCopied] = useState(false);

  // Re-fetch do doc apenas na transição p/ "saved" (ref do último valor —
  // "dirty"/"saving" não re-disparam). Padrão CostPanel.
  const lastSaveStatusRef = useRef(saveStatus);
  useEffect(() => {
    const prev = lastSaveStatusRef.current;
    lastSaveStatusRef.current = saveStatus;
    if (graphId && saveStatus === "saved" && prev !== "saved") {
      setSaveTick((t) => t + 1);
    }
  }, [graphId, saveStatus]);

  useApiEffect(
    (isCancelled) => {
      if (!graphId) return;
      setLoading(true);
      setError(null);
      api
        .liveDoc(graphId)
        .then((result) => {
          if (!isCancelled()) setDoc(result);
        })
        .catch((e: unknown) => {
          if (isCancelled()) return;
          setDoc(null);
          setError(errorMessage(e));
        })
        .finally(() => {
          if (!isCancelled()) setLoading(false);
        });
    },
    // R8 — deps SÓ o grafo (fim do re-fetch em rename: `name` era dep
    // antiga) + transição de save (saveTick) + retry manual (retryTick).
    [graphId, saveTick, retryTick],
  );

  async function copyMd() {
    const ok = await copyToClipboard(doc?.markdown ?? "");
    if (!ok) {
      useGraphStore.getState().pushUiNotice({
        type: "error",
        text: "Não foi possível copiar a wiki.",
      });
      return;
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  if (!graphId) {
    return <p className="px-4 py-6 text-sm text-[var(--muted)]">Salve o diagrama para gerar a wiki.</p>;
  }

  if (loading) {
    return (
      <div className="px-4 py-4">
        <div className="flex items-center gap-2 rounded-lg border border-[var(--border)] bg-black/20 px-3 py-3 text-xs text-[var(--muted-fg)]">
          <Loader2 className="h-4 w-4 animate-spin" />
          Carregando documentação…
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="space-y-2 px-4 py-4">
        <p
          role="alert"
          className="flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-950/30 px-3 py-2 text-sm text-rose-300"
        >
          <AlertTriangle size={14} />
          {error}
        </p>
        <button
          type="button"
          className="btn-ghost inline-flex items-center gap-1.5"
          onClick={() => setRetryTick((t) => t + 1)}
        >
          <RefreshCw size={14} />
          Tentar novamente
        </button>
      </div>
    );
  }

  if (!doc) return null;

  // Campo aditivo do wire: backend anterior não envia → trata como 0.
  const piiCount = doc.pii_count ?? 0;

  return (
    <div className="flex h-full flex-col px-4 py-4">
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-start gap-2">
          <span className="mt-0.5 flex h-8 w-8 items-center justify-center rounded-lg bg-violet-500/15 text-violet-300">
            <BookOpen size={16} aria-hidden />
          </span>
          <div>
            <p className="flex items-center gap-1.5 text-sm font-semibold text-slate-100">
              Wiki viva
              {piiCount > 0 && (
                <span
                  className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-300"
                  title={`Este documento contém ${piiCount} dado(s) PII — revise antes de compartilhar`}
                >
                  {piiCount} PII
                </span>
              )}
            </p>
            <p className="text-sm text-[var(--muted)]">
              Atualizado: {new Date(doc.updated_at).toLocaleString()} (UTC)
            </p>
          </div>
        </div>
        <div className="flex gap-2">
          <button type="button" className="btn-ghost text-sm" onClick={() => void copyMd()}>
            <Copy size={12} className="mr-1 inline" />
            {copied ? "Copiado" : "Copiar"}
          </button>
          <button
            type="button"
            className="btn-ghost text-sm"
            onClick={() => downloadText(`${slugifyFilename(name)}-wiki.md`, doc.markdown, "text/markdown")}
          >
            .md
          </button>
        </div>
      </div>
      {dirty && (
        <p className="mt-2 text-xs text-[var(--muted)]">Canvas não salvo — salve para atualizar a wiki.</p>
      )}
      <pre className="custom-scroll mt-3 min-h-0 flex-1 overflow-auto rounded-lg border border-[var(--border)] bg-black/30 p-3 text-sm leading-relaxed text-slate-300 whitespace-pre-wrap">
        {doc.markdown}
      </pre>
    </div>
  );
}
