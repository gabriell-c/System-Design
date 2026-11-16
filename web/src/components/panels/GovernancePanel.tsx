"use client";

import { useState } from "react";
import { AlertTriangle, Loader2, RefreshCw, Save, Shield, ShieldCheck, Users } from "lucide-react";
import { api, ApiRateLimitError } from "@/lib/api";
import { useApiEffect } from "@/hooks/useApiEffect";
import { rateLimitMessage } from "@/lib/cost-view";
import { useGraphStore } from "@/lib/graph-store";
import { useProjectStore } from "@/lib/project-store";
import PanelEmpty from "@/components/ui/PanelEmpty";

type RaciRow = {
  component: string;
  accountable: string;
  responsible: string;
  consulted: string;
  informed: string;
};

type RaciResult = { roles: string[]; rows: RaciRow[] };

type PolicyFinding = {
  policy_id: string;
  severity: string;
  title: string;
  detail: string;
  node_id?: string;
  graph_name?: string;
};

function errorMessage(e: unknown): string {
  // 429 do rate_limit_governance ganha a mensagem específica com retryAfter
  // (mesma helper do CostPanel/NetworkPanel); demais erros → mensagem crua.
  return e instanceof ApiRateLimitError
    ? rateLimitMessage(e.retryAfter)
    : e instanceof Error
      ? e.message
      : "Erro";
}

/**
 * P0.4 + R7/R8 (plano governance) — Governança: RACI + policy as code, com
 * DOIS fetches independentes (useApiEffect por endpoint: loading skeleton
 * próprio, error inline + "Tentar novamente" por endpoint — erro NUNCA
 * vira o falso vazio "nenhuma violação"). Findings com node_id presente no
 * canvas atual são clicáveis (selecionam o nó); os demais mostram
 * `· {graph_name}` em tom neutro.
 */
export default function GovernancePanel() {
  const activeProjectId = useProjectStore((s) => s.activeProjectId);
  const graphId = useGraphStore((s) => s.graphId);
  const nodes = useGraphStore((s) => s.nodes);
  const setSelectedNodeId = useGraphStore((s) => s.setSelectedNodeId);
  const pushUiNotice = useGraphStore((s) => s.pushUiNotice);

  const [raci, setRaci] = useState<RaciResult | null>(null);
  const [raciLoading, setRaciLoading] = useState(false);
  const [raciError, setRaciError] = useState<string | null>(null);
  const [raciTick, setRaciTick] = useState(0);

  const [policies, setPolicies] = useState<PolicyFinding[]>([]);
  const [policyLoading, setPolicyLoading] = useState(false);
  const [policyError, setPolicyError] = useState<string | null>(null);
  const [policyTick, setPolicyTick] = useState(0);

  const [saving, setSaving] = useState(false);

  useApiEffect(
    (isCancelled) => {
      if (!activeProjectId) return;
      setRaciLoading(true);
      setRaciError(null);
      api
        .projectRaci(activeProjectId)
        .then((res) => {
          if (!isCancelled()) setRaci(res as RaciResult);
        })
        .catch((e: unknown) => {
          if (isCancelled()) return;
          setRaci(null);
          setRaciError(errorMessage(e));
        })
        .finally(() => {
          if (!isCancelled()) setRaciLoading(false);
        });
    },
    [activeProjectId, graphId, raciTick],
  );

  useApiEffect(
    (isCancelled) => {
      if (!activeProjectId) return;
      setPolicyLoading(true);
      setPolicyError(null);
      api
        .projectPolicy(activeProjectId)
        .then((res) => {
          if (isCancelled()) return;
          const findings = (res as { findings?: unknown[] }).findings ?? [];
          setPolicies(findings as PolicyFinding[]);
        })
        .catch((e: unknown) => {
          if (isCancelled()) return;
          setPolicies([]);
          setPolicyError(errorMessage(e));
        })
        .finally(() => {
          if (!isCancelled()) setPolicyLoading(false);
        });
    },
    [activeProjectId, graphId, policyTick],
  );

  // R8 — membership no canvas ATUAL: só nó que está desenhado é selecionável.
  const currentNodeIds = new Set(nodes.map((n) => n.id));

  async function saveAdrs() {
    if (!activeProjectId || saving) return;
    setSaving(true);
    const { nodes: saveNodes, nfr, context } = useGraphStore.getState();
    const { buildAdrs } = await import("@/lib/adr");
    const adrs = buildAdrs(saveNodes, nfr, context);
    try {
      const res = await api.projectAdrs(activeProjectId, adrs);
      pushUiNotice({ type: "success", text: `${res.count} ADR(s) salvos no projeto.` });
    } catch (err) {
      pushUiNotice({
        type: "error",
        text:
          err instanceof ApiRateLimitError
            ? rateLimitMessage(err.retryAfter)
            : err instanceof Error && err.message
              ? `Falha ao salvar ADRs: ${err.message}`
              : "Falha ao salvar ADRs.",
      });
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-5 px-4 py-4">
      <section className="space-y-2">
        <p className="flex items-center gap-2 text-sm font-semibold text-slate-100">
          <Users size={16} className="text-violet-300" />
          Matriz RACI
        </p>
        {raciLoading && (
          <div className="flex items-center gap-2 rounded-lg border border-[var(--border)] bg-black/20 px-3 py-3 text-xs text-[var(--muted-fg)]">
            <Loader2 className="h-4 w-4 animate-spin" />
            Carregando matriz RACI…
          </div>
        )}
        {raciError && !raciLoading && (
          <div className="space-y-2">
            <p
              role="alert"
              className="flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-950/30 px-3 py-2 text-sm text-rose-300"
            >
              <AlertTriangle size={14} />
              {raciError}
            </p>
            <button
              type="button"
              className="btn-ghost inline-flex items-center gap-1.5"
              onClick={() => setRaciTick((t) => t + 1)}
            >
              <RefreshCw size={14} />
              Tentar novamente
            </button>
          </div>
        )}
        {!raciLoading && !raciError && (
          <>
            <div className="overflow-x-auto rounded-lg border border-[var(--border)]">
              <table className="w-full min-w-[480px] text-sm">
                <thead className="bg-white/5 text-[var(--muted-fg)]">
                  <tr>
                    <th className="px-2 py-1 text-left">Componente</th>
                    <th className="px-2 py-1" title="Accountable">
                      A
                    </th>
                    <th className="px-2 py-1" title="Responsible">
                      R
                    </th>
                    <th className="px-2 py-1" title="Consulted">
                      C
                    </th>
                    <th className="px-2 py-1" title="Informed">
                      I
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {(raci?.rows ?? []).slice(0, 12).map((row) => (
                    <tr key={row.component} className="border-t border-[var(--border)] text-slate-300">
                      <td className="px-2 py-1">{row.component}</td>
                      <td className="px-2 py-1 text-center">{row.accountable}</td>
                      <td className="px-2 py-1 text-center">{row.responsible}</td>
                      <td className="px-2 py-1 text-center">{row.consulted}</td>
                      <td className="px-2 py-1 text-center">{row.informed}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {raci && raci.rows.length > 12 && (
              <p className="text-xs text-[var(--muted-fg)]">
                mostrando 12 de {raci.rows.length}
              </p>
            )}
          </>
        )}
      </section>

      <section className="space-y-2">
        <p className="flex items-center gap-2 text-sm font-semibold text-slate-100">
          <Shield size={16} className="text-rose-300" />
          Policy as code
        </p>
        {policyLoading && (
          <div className="flex items-center gap-2 rounded-lg border border-[var(--border)] bg-black/20 px-3 py-3 text-xs text-[var(--muted-fg)]">
            <Loader2 className="h-4 w-4 animate-spin" />
            Verificando políticas…
          </div>
        )}
        {policyError && !policyLoading && (
          <div className="space-y-2">
            <p
              role="alert"
              className="flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-950/30 px-3 py-2 text-sm text-rose-300"
            >
              <AlertTriangle size={14} />
              {policyError}
            </p>
            <button
              type="button"
              className="btn-ghost inline-flex items-center gap-1.5"
              onClick={() => setPolicyTick((t) => t + 1)}
            >
              <RefreshCw size={14} />
              Tentar novamente
            </button>
          </div>
        )}
        {!policyLoading && !policyError && policies.length === 0 && (
          <PanelEmpty
            icon={ShieldCheck}
            title="Nenhuma violação de política"
            description="Nenhuma regra de policy as code foi violada neste projeto."
          />
        )}
        {!policyLoading && !policyError && policies.length > 0 && (
          <ul className="space-y-2">
            {policies.map((f, i) => {
              // R8 — só seleciona quando o node_id está no canvas atual;
              // senão a linha mostra a origem (graph_name) em tom neutro.
              const clickable = f.node_id != null && currentNodeIds.has(f.node_id);
              const selectNode = () => {
                if (f.node_id != null) setSelectedNodeId(f.node_id);
              };
              return (
                <li
                  key={`${f.policy_id}-${i}`}
                  role={clickable ? "button" : undefined}
                  tabIndex={clickable ? 0 : undefined}
                  aria-label={clickable ? `${f.title} — selecionar no canvas` : undefined}
                  onClick={clickable ? selectNode : undefined}
                  onKeyDown={clickable ? (e) => e.key === "Enter" && selectNode() : undefined}
                  className={`rounded border border-rose-500/30 bg-rose-500/10 px-2 py-2 text-xs text-rose-100 ${
                    clickable
                      ? "cursor-pointer hover:border-rose-400/60 focus:outline-none focus-visible:ring-1 focus-visible:ring-[var(--accent)]"
                      : ""
                  }`}
                >
                  <span className="font-mono text-sm text-rose-300">{f.policy_id}</span> · {f.title}
                  {!clickable && f.graph_name && (
                    <span className="ml-1 text-[var(--muted-fg)]">· {f.graph_name}</span>
                  )}
                  <p className="text-[var(--muted-fg)]">{f.detail}</p>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <button
        type="button"
        className="btn-primary inline-flex w-full items-center justify-center gap-2 text-xs"
        disabled={saving}
        onClick={() => void saveAdrs()}
      >
        {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
        {saving ? "Salvando ADRs…" : "Salvar ADRs no projeto"}
      </button>
    </div>
  );
}
