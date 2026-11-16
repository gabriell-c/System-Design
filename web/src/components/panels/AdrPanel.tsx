"use client";

import { useMemo, useState } from "react";
import { BookMarked, Copy, ExternalLink } from "lucide-react";
import { buildAdrs } from "@/lib/adr";
import { copyToClipboard } from "@/lib/clipboard";
import PanelHeader from "@/components/ui/PanelHeader";
import { useGraphStore } from "@/lib/graph-store";

const LINKS_KEY = "archia-adr-links";
// R9 — base Jira do usuário (multitenant: NUNCA embutir o domínio de um
// tenant real no produto). Vazia → chave Jira fica em texto puro.
const JIRA_BASE_KEY = "archia-jira-base";

type AdrLinks = Record<string, { jira_key?: string; confluence_url?: string }>;

function loadLinks(): AdrLinks {
  if (typeof window === "undefined") return {};
  try {
    return JSON.parse(localStorage.getItem(LINKS_KEY) ?? "{}") as AdrLinks;
  } catch {
    return {};
  }
}

function loadJiraBase(): string {
  if (typeof window === "undefined") return "";
  try {
    return localStorage.getItem(JIRA_BASE_KEY) ?? "";
  } catch {
    return "";
  }
}

export default function AdrPanel() {
  const nodes = useGraphStore((s) => s.nodes);
  const nfr = useGraphStore((s) => s.nfr);
  const context = useGraphStore((s) => s.context);
  const pushUiNotice = useGraphStore((s) => s.pushUiNotice);
  const [links, setLinks] = useState(loadLinks);
  const [jiraBase, setJiraBase] = useState(loadJiraBase);

  // R9 — links keyados por `adr.key` (slug estável do título), não pelo
  // id sequencial ADR-00N que muda com a ordem dos cards.
  const adrs = useMemo(
    () =>
      buildAdrs(nodes, nfr, context).map((a) => ({
        ...a,
        jira_key: links[a.key]?.jira_key,
        confluence_url: links[a.key]?.confluence_url,
      })),
    [nodes, nfr, context, links],
  );

  const trimmedBase = jiraBase.trim();

  function saveLink(key: string, patch: { jira_key?: string; confluence_url?: string }) {
    const next = { ...links, [key]: { ...links[key], ...patch } };
    setLinks(next);
    localStorage.setItem(LINKS_KEY, JSON.stringify(next));
  }

  function changeJiraBase(value: string) {
    setJiraBase(value);
    localStorage.setItem(JIRA_BASE_KEY, value);
  }

  function jiraHref(key: string | undefined): string | null {
    if (!key || !trimmedBase) return null;
    // Sem "/" no fim da base: evita duplicar o separador do /browse/.
    return `${trimmedBase.replace(/\/$/, "")}/browse/${key}`;
  }

  function copyAll() {
    const md = adrs
      .map(
        (a) =>
          `## ${a.id}: ${a.title}\n\nStatus: ${a.status}\n${a.jira_key ? `Jira: ${a.jira_key}\n` : ""}${a.confluence_url ? `Confluence: ${a.confluence_url}\n` : ""}\n### Contexto\n${a.context}\n\n### Decisão\n${a.decision}\n\n### Consequências\n${a.consequences.map((c) => `- ${c}`).join("\n")}\n`,
      )
      .join("\n");
    void copyToClipboard(md).then((ok) => {
      pushUiNotice({
        type: ok ? "success" : "error",
        text: ok ? "ADRs copiados em Markdown." : "Não foi possível copiar as ADRs.",
      });
    });
  }

  return (
    <div className="space-y-4 px-4 py-4">
      <div className="flex items-start justify-between gap-2">
        <PanelHeader
          icon={BookMarked}
          chipClass="bg-indigo-500/15 text-indigo-300"
          title="ADRs leves"
          subtitle="Decisões inferidas do canvas — vincule Jira/Confluence (P1.4.6)."
        />
        <button type="button" className="btn-ghost inline-flex items-center gap-2 text-sm" onClick={copyAll}>
          <Copy size={12} />
          Copiar
        </button>
      </div>

      {/* R9 — base Jira opcional por tenant; vazia → chaves sem link. */}
      <label className="block">
        <span className="text-xs font-medium uppercase tracking-wide text-[var(--muted)]">Base Jira (opcional)</span>
        <input
          className="mt-1 w-64 rounded border border-[var(--border)] bg-[var(--surface-1)] px-2 py-1 text-xs text-slate-100 focus:outline-none focus:ring-2 focus:ring-[var(--accent)] focus:border-[var(--accent)]/50"
          placeholder="ex.: https://sua-org.atlassian.net"
          value={jiraBase}
          onChange={(e) => changeJiraBase(e.target.value)}
        />
      </label>

      <ul className="space-y-3">
        {adrs.map((adr) => {
          const href = jiraHref(adr.jira_key);
          return (
            <li key={adr.key} className="rounded-xl border border-[var(--border)] bg-black/20 px-3 py-3">
              <p className="text-sm font-semibold uppercase tracking-wide text-[var(--muted)]">
                {adr.id} · {adr.status}
              </p>
              <p className="mt-1 text-sm font-medium text-slate-100">{adr.title}</p>
              <div className="mt-2 grid gap-2">
                <input
                  className="rounded border border-[var(--border)] bg-[var(--surface-1)] px-2 py-1 text-sm text-slate-100"
                  placeholder="Jira key (ex.: PROJ-123)"
                  value={adr.jira_key ?? ""}
                  onChange={(e) => saveLink(adr.key, { jira_key: e.target.value })}
                />
                <input
                  className="rounded border border-[var(--border)] bg-[var(--surface-1)] px-2 py-1 text-sm text-slate-100"
                  placeholder="Confluence URL"
                  value={adr.confluence_url ?? ""}
                  onChange={(e) => saveLink(adr.key, { confluence_url: e.target.value })}
                />
              </div>
              {(adr.jira_key || adr.confluence_url) && (
                <div className="mt-2 flex gap-2 text-sm">
                  {adr.jira_key &&
                    (href ? (
                      <a
                        href={href}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-2 text-indigo-300"
                      >
                        <ExternalLink size={10} /> {adr.jira_key}
                      </a>
                    ) : (
                      // Base Jira não configurada: mostra a chave sem link.
                      <span className="inline-flex items-center gap-2 font-mono text-sm text-[var(--muted-fg)]">
                        <ExternalLink size={10} /> {adr.jira_key}
                      </span>
                    ))}
                  {adr.confluence_url && (
                    <a
                      href={adr.confluence_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-2 text-violet-300"
                    >
                      <ExternalLink size={10} /> Confluence
                    </a>
                  )}
                </div>
              )}
              <p className="mt-2 text-sm leading-relaxed text-[var(--muted-fg)]">
                <span className="text-[var(--muted)]">Decisão: </span>
                {adr.decision}
              </p>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
