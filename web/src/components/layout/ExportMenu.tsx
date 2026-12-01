"use client";

import {
  Download,
  FileImage,
  FileJson,
  FileText,
  FileCode2,
  Loader2,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  downloadJson,
  downloadText,
  slugifyFilename,
  toArchitectureMarkdown,
  toExportPayload,
} from "@/lib/export";
import {
  exportArchitecturePdf,
  exportArchitecturePng,
  toArchitecturePackageSingleFile,
} from "@/lib/export-canvas";
import { exportToDrawio } from "@/lib/export-drawio";
import { exportToPlantuml } from "@/lib/export-plantuml";
import { exportToMermaid } from "@/lib/export-mermaid";
import { exportToC4Plantuml } from "@/lib/export-c4-plantuml";
import { downloadSvg, renderSvg } from "@/lib/export-svg";
import { countPiiNodes } from "@/lib/pii";
import { buildComponentsCsv } from "@/lib/export-components";
import { api } from "@/lib/api";
import { copyToClipboard } from "@/lib/clipboard";
import type { IacResult } from "@/lib/types";
import { isFilterActive, visibleEdges, visibleNodes } from "@/lib/canvas-filter";
import { useGraphStore } from "@/lib/graph-store";
import { useProjectStore } from "@/lib/project-store";
import ExportOptionsModal from "@/components/layout/ExportOptionsModal";

type Props = {
  onDone?: () => void;
};

// R14 — formatos textuais que ganham "Copiar para a área de transferência".
// R9 (plano docviva-iac) — + os dois formatos de scaffold IaC (via API).
type CopyKind = "md" | "svg" | "drawio" | "plantuml" | "c4" | "mermaid" | "iac-tf" | "iac-cdk";

// R9 (plano docviva-iac) — "Copiar IaC": um bloco por arquivo, com
// separador de comentário no nome do arquivo.
function buildIacCopy(res: IacResult): string {
  return Object.entries(res.files)
    .map(([f, c]) => `// ===== ${f} =====\n${c}`)
    .join("\n\n");
}

export default function ExportMenu({ onDone }: Props) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<"png" | "pdf" | null>(null);
  const [optionsOpen, setOptionsOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  const name = useGraphStore((s) => s.name);
  const context = useGraphStore((s) => s.context);
  const nfr = useGraphStore((s) => s.nfr);
  const nodes = useGraphStore((s) => s.nodes);
  const edges = useGraphStore((s) => s.edges);
  const canvasFilter = useGraphStore((s) => s.canvasFilter);
  const ownerTeam = useGraphStore((s) => s.ownerTeam);
  const analysis = useGraphStore((s) => s.analysis);
  const graphId = useGraphStore((s) => s.graphId);
  const pushUiNotice = useGraphStore((s) => s.pushUiNotice);

  // R17 — reachabilidade de `is_public` via project store.
  const projects = useProjectStore((s) => s.projects);
  const activeProjectId = useProjectStore((s) => s.activeProjectId);
  const activeProject = projects.find((p) => p.id === activeProjectId);
  const projectIsPrivate = activeProject?.is_public === false;

  useEffect(() => {
    function onDoc(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    }
    if (open) document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [open]);

  const base = slugifyFilename(name);

  // R8/R9 — comentários abertos p/ a seção do pacote (best-effort: sem
  // graphId ou em falha da API → pacote segue sem a seção, sem crash).
  async function fetchOpenComments() {
    if (!graphId) return [];
    try {
      const rows = await api.listComments(graphId, 50);
      return rows.items
        .filter((c) => !c.resolved)
        .map((c) => ({ author: c.author, text: c.text }));
    } catch {
      return [];
    }
  }

  async function run(
    kind:
      | "json"
      | "md"
      | "png"
      | "png-clean"
      | "png-board"
      | "pdf"
      | "svg"
      | "drawio"
      | "plantuml"
      | "mermaid"
      | "c4"
      | "embed"
      | "package"
      | "csv"
      | "iac-tf"
      | "iac-cdk",
  ) {
    // Export visual (PNG/PDF) reflete a seleção visível do canvas quando há
    // filtro ativo; os exports de dados (JSON/MD/SVG/…) continuam completos.
    const filterActive = isFilterActive(canvasFilter);
    const vNodes = visibleNodes(nodes, canvasFilter, ownerTeam);
    const vEdges = visibleEdges(edges, nodes, canvasFilter, ownerTeam);
    const filterNote = filterActive ? " (filtro ativo)" : "";
    // R6 — aviso PII ANTES de prosseguir. countPiiNodes é a regra
    // compartilhada da feature 8 (piiSensitivity !== "none"). O store é
    // single-notice: o toast de sucesso subsequente substitui este info —
    // aceito e documentado.
    const piiCount = countPiiNodes(nodes);
    if (piiCount > 0) {
      pushUiNotice({
        type: "info",
        text: `O artefato contém ${piiCount} dado(s) PII marcado(s) — revise antes de compartilhar.`,
      });
    }
    try {
      if (kind === "json") {
        downloadJson(
          `${base}.graph.json`,
          await toExportPayload(name, nodes, edges, analysis, context, nfr),
        );
        pushUiNotice({ type: "success", text: "JSON exportado (reimportável)." });
      } else if (kind === "md") {
        const md = toArchitectureMarkdown(name, nodes, edges, { context, nfr, analysis });
        downloadText(`${base}.architecture-package.md`, md, "text/markdown;charset=utf-8");
        pushUiNotice({ type: "success", text: "Architecture Package (Markdown) exportado." });
      } else if (kind === "package") {
        // R8 — pacote único: .md com o diagrama (PNG board-ready embutido)
        // + seção de comentários abertos. Usa os nós filtrados (vNodes).
        const comments = await fetchOpenComments();
        const { markdown, kb } = await toArchitecturePackageSingleFile(name, vNodes, vEdges, {
          context,
          nfr,
          analysis,
          comments,
        });
        downloadText(`${base}.architecture-package.md`, markdown, "text/markdown;charset=utf-8");
        pushUiNotice({
          type: "success",
          text: `Pacote único (.md c/ diagrama) exportado (${kb} KB)${filterNote}.`,
        });
      } else if (kind === "csv") {
        // R15 — espelho em planilha: export de dados → nós COMPLETOS
        // (não filtrados), mesmo com filtro ativo.
        downloadText(`${base}-componentes.csv`, buildComponentsCsv(nodes, edges), "text/csv;charset=utf-8");
        pushUiNotice({ type: "success", text: "CSV de componentes exportado." });
      } else if (kind === "png") {
        setBusy("png");
        await exportArchitecturePng(`${base}.png`, vNodes, {
          boardReady: false,
          meta: { title: name, nfr, provider: nfr?.arch_style ?? undefined },
        });
        pushUiNotice({ type: "success", text: `Imagem PNG exportada${filterNote}.` });
      } else if (kind === "png-clean") {
        setBusy("png");
        // R11 — prepareCleanExport era um call morto (retorno descartado) e
        // foi removido de lib/export-quality; a limpeza real é o
        // exportArchitecturePng com boardReady:false.
        await exportArchitecturePng(`${base}-clean.png`, vNodes, { boardReady: false });
        pushUiNotice({ type: "success", text: `PNG sem chrome exportado${filterNote}.` });
      } else if (kind === "png-board") {
        setBusy("png");
        await exportArchitecturePng(`${base}-board-ready.png`, vNodes, {
          boardReady: true,
          meta: {
            title: name,
            nfr,
            author: "Arquiteto",
            version: "1.0",
            classification: "Confidencial — uso interno",
            provider: nfr?.arch_style ?? undefined,
          },
        });
        pushUiNotice({ type: "success", text: `PNG board-ready (title block + legenda) exportado${filterNote}.` });
      } else if (kind === "pdf") {
        setBusy("pdf");
        // R13 — exportArchitecturePdf agora reporta se o diagrama foi
        // capturado. Se não, avisa que o PDF saiu só com o texto.
        const { diagramIncluded } = await exportArchitecturePdf(name, vNodes, vEdges, {
          context,
          nfr,
          analysis,
          includeDiagram: true,
          meta: { title: name, nfr, author: "Arquiteto", version: "1.0" },
        });
        pushUiNotice({
          type: "success",
          text: `PDF: escolha "Salvar como PDF" na impressão${filterNote}.`,
        });
        if (!diagramIncluded && nodes.length > 0) {
          // Dois notices em sequência (single-notice): este info substitui o
          // sucesso acima — documentado.
          pushUiNotice({
            type: "info",
            text: "Diagrama não pôde ser incluído (falha de captura) — o PDF saiu só com o texto.",
          });
        }
      } else if (kind === "svg") {
        const svg = renderSvg(nodes, edges, { title: name });
        downloadSvg(svg, `${base}.svg`);
        pushUiNotice({ type: "success", text: "SVG vetorial exportado." });
      } else if (kind === "drawio") {
        const xml = exportToDrawio(nodes, edges);
        downloadText(`${base}.drawio`, xml, "application/xml;charset=utf-8");
        pushUiNotice({ type: "success", text: "Draw.io exportado." });
      } else if (kind === "plantuml") {
        const puml = exportToPlantuml(nodes, edges, name);
        downloadText(`${base}.puml`, puml, "text/plain;charset=utf-8");
        pushUiNotice({ type: "success", text: "PlantUML exportado." });
      } else if (kind === "mermaid") {
        const md = exportToMermaid(nodes, edges, name);
        downloadText(`${base}.mmd`, md, "text/plain;charset=utf-8");
        pushUiNotice({ type: "success", text: "Mermaid exportado." });
      } else if (kind === "c4") {
        const c4 = exportToC4Plantuml(nodes, edges, name);
        downloadText(`${base}-c4.puml`, c4, "text/plain;charset=utf-8");
        pushUiNotice({ type: "success", text: "C4-PlantUML exportado." });
      } else if (kind === "embed") {
        if (!graphId) throw new Error("Salve o diagrama antes de gerar embed.");
        let token: { iframe_snippet: string };
        try {
          token = await api.getEmbedToken(graphId);
        } catch (err) {
          // R17 — 403: projeto privado não expõe embed.
          const msg = err instanceof Error ? err.message : "Falha ao gerar embed.";
          const isForbidden = /403|public|forbidden/i.test(msg);
          throw new Error(
            isForbidden
              ? "Embed indisponível: projeto precisa ser público."
              : msg,
          );
        }
        const copied = await copyToClipboard(token.iframe_snippet);
        pushUiNotice({
          type: copied ? "success" : "error",
          text: copied ? "Snippet iframe copiado." : "Não foi possível copiar o snippet.",
        });
      } else if (kind === "iac-tf" || kind === "iac-cdk") {
        // R9 (plano docviva-iac) — scaffold de IaC do grafo SALVO. Baixa
        // CADA arquivo de res.files; nome com barra criaria pasta no
        // download do browser — usa `{base}-{arquivo}` (minusculizado:
        // "README-scaffold.md" → "readme-scaffold.md"). O aviso PII do
        // topo (R6) já cobre este run.
        if (!graphId) throw new Error("Salve o diagrama antes de exportar a IaC.");
        const res = await api.getGraphIac(graphId, kind === "iac-tf" ? "tf" : "cdk");
        const fileCount = Object.keys(res.files).length;
        for (const [filename, content] of Object.entries(res.files)) {
          downloadText(`${base}-${filename.toLowerCase()}`, content, "text/plain;charset=utf-8");
        }
        pushUiNotice({ type: "success", text: `IaC exportada (${fileCount} arquivo(s)).` });
        if (res.unmapped.length > 0) {
          // R9/R6 — dois notices em sequência (single-notice): este info
          // substitui o sucesso acima — documentado (mesmo pattern do
          // aviso "diagrama não incluído" do PDF).
          pushUiNotice({
            type: "info",
            text:
              kind === "iac-cdk"
                ? `${res.unmapped.length} recurso(s) não mapeado(s) para IaC — confira as notas na saída do stack.ts.`
                : `${res.unmapped.length} recurso(s) não mapeado(s) para IaC — confira as notas no README-scaffold.`,
          });
        }
      }
      setOpen(false);
      onDone?.();
    } catch (err) {
      pushUiNotice({
        type: "error",
        text: err instanceof Error ? err.message : "Falha ao exportar",
      });
    } finally {
      setBusy(null);
    }
  }

  // R14 — "Copiar" para os textuais: constrói a MESMA string do caminho de
  // download (mesmas funções, mesmos nós) e copia para a área de
  // transferência.
  async function runCopy(kind: CopyKind) {
    const piiCount = countPiiNodes(nodes);
    if (piiCount > 0) {
      pushUiNotice({
        type: "info",
        text: `O artefato contém ${piiCount} dado(s) PII marcado(s) — revise antes de compartilhar.`,
      });
    }
    let text: string;
    try {
      switch (kind) {
        case "md":
          text = toArchitectureMarkdown(name, nodes, edges, { context, nfr, analysis });
          break;
        case "svg":
          text = renderSvg(nodes, edges, { title: name });
          break;
        case "drawio":
          text = exportToDrawio(nodes, edges);
          break;
        case "plantuml":
          text = exportToPlantuml(nodes, edges, name);
          break;
        case "c4":
          text = exportToC4Plantuml(nodes, edges, name);
          break;
        case "mermaid":
          text = exportToMermaid(nodes, edges, name);
          break;
        case "iac-tf":
        case "iac-cdk": {
          // R9 — scaffold via API (grafo SALVO; 429 → ApiRateLimitError,
          // mensagem crua no catch abaixo — mesmo tratamento do run()).
          if (!graphId) throw new Error("Salve o diagrama antes de copiar a IaC.");
          const res = await api.getGraphIac(graphId, kind === "iac-tf" ? "tf" : "cdk");
          text = buildIacCopy(res);
          break;
        }
      }
    } catch (err) {
      pushUiNotice({
        type: "error",
        text: err instanceof Error ? err.message : "Falha ao gerar IaC.",
      });
      return;
    }
    const copied = await copyToClipboard(text);
    pushUiNotice({
      type: copied ? "success" : "error",
      text: copied
        ? "Copiado para a área de transferência."
        : "Não foi possível copiar para a área de transferência.",
    });
    setOpen(false);
    onDone?.();
  }

  return (
    <>
    <div className="relative" ref={ref}>
      <button
        type="button"
        className="btn-ghost inline-flex items-center gap-1.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
        aria-expanded={open}
        aria-haspopup="menu"
        disabled={busy != null}
        onClick={() => setOpen((v) => !v)}
        title="Exportar arquitetura (12 formatos — JSON, PNG, PDF, SVG, Draw.io, PlantUML, Mermaid, C4, CSV, embed)"
        aria-label="Exportar"
      >
        {busy ? <Loader2 size={14} className="animate-spin" /> : <Download size={14} />}
        <span className="hidden md:inline">Exportar</span>
      </button>
      {open && (
        <div
          role="menu"
          className="absolute right-0 z-50 mt-1 w-60 rounded-xl border border-[var(--border)] bg-[var(--surface-2)] p-1 elev-4"
        >
          <p className="px-3 py-2 text-sm font-semibold uppercase tracking-wide text-[var(--muted)]">
            Baixar arquitetura
          </p>
          {isFilterActive(canvasFilter) && (
            <p className="px-3 pb-1 text-xs text-[var(--muted)]">
              Filtro ativo: exports de dados incluem itens ocultos.
            </p>
          )}
          <ExportItem
            icon={<FileImage size={14} />}
            label="Opções avançadas…"
            hint="Margem, resolução, formato"
            onClick={() => {
              setOpen(false);
              setOptionsOpen(true);
            }}
          />
          <ExportItem
            icon={<FileJson size={14} />}
            label="JSON"
            hint="Reimportável no editor"
            onClick={() => void run("json")}
          />
          <ExportItem
            icon={<FileText size={14} />}
            label="CSV de componentes"
            hint="Espelho em planilha"
            onClick={() => void run("csv")}
          />
          <ExportItem
            icon={<FileImage size={14} />}
            label="Imagem PNG"
            hint="Diagrama do canvas"
            disabled={nodes.length === 0 || busy != null}
            onClick={() => void run("png")}
          />
          <ExportItem
            icon={<FileImage size={14} />}
            label="PNG sem chrome"
            hint="Diagrama limpo (sem UI)"
            disabled={nodes.length === 0 || busy != null}
            onClick={() => void run("png-clean")}
          />
          <ExportItem
            icon={<FileImage size={14} />}
            label="PNG board-ready"
            hint="Title block + legenda no artefato"
            disabled={nodes.length === 0 || busy != null}
            onClick={() => void run("png-board")}
          />
          <ExportItem
            icon={<FileText size={14} />}
            label="Markdown"
            hint="Doc para README / PR"
            onClick={() => void run("md")}
          />
          <ExportItem
            icon={<FileText size={14} />}
            label="Pacote único (.md c/ diagrama)"
            hint="MD embutindo diagrama + comentários abertos"
            onClick={() => void run("package")}
          />
          <ExportItem
            icon={<Download size={14} />}
            label="PDF"
            hint="Impressão → Salvar como PDF"
            disabled={busy != null}
            onClick={() => void run("pdf")}
          />
          <ExportItem
            icon={<Download size={14} />}
            label="SVG vetorial"
            hint="Vetor, editável em Illustrator/Figma"
            disabled={nodes.length === 0 || busy != null}
            onClick={() => void run("svg")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="Draw.io / diagrams.net"
            hint="XML para importar no draw.io"
            onClick={() => void run("drawio")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="PlantUML"
            hint="Diagrama de sequência/componentes"
            onClick={() => void run("plantuml")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="C4-PlantUML"
            hint="C4 Container diagram"
            onClick={() => void run("c4")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="Embed iframe"
            hint={projectIsPrivate ? "Projeto precisa ser público" : "Copia snippet read-only"}
            disabled={!graphId || projectIsPrivate}
            onClick={() => void run("embed")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="Mermaid"
            hint="Flowchart para README / Notion"
            onClick={() => void run("mermaid")}
          />
          {/* R9 (plano docviva-iac) — scaffold de IaC do grafo SALVO
              (desabilitado sem graphId). */}
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="IaC (Terraform)"
            hint="Scaffold .tf / .ts — revisar antes de aplicar"
            disabled={!graphId}
            onClick={() => void run("iac-tf")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="IaC (CDK)"
            hint="Scaffold stack.ts AWS"
            disabled={!graphId}
            onClick={() => void run("iac-cdk")}
          />
          <p className="px-3 py-2 text-sm font-semibold uppercase tracking-wide text-[var(--muted)]">
            Copiar
          </p>
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="Copiar Markdown"
            hint="Doc para README / PR"
            onClick={() => void runCopy("md")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="Copiar SVG"
            hint="Vetor editável"
            onClick={() => void runCopy("svg")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="Copiar Draw.io"
            hint="XML para o draw.io"
            onClick={() => void runCopy("drawio")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="Copiar PlantUML"
            hint="Sequência / componentes"
            onClick={() => void runCopy("plantuml")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="Copiar C4-PlantUML"
            hint="C4 Container"
            onClick={() => void runCopy("c4")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="Copiar Mermaid"
            hint="Flowchart README / Notion"
            onClick={() => void runCopy("mermaid")}
          />
          {/* R9 (plano docviva-iac) — copiar o scaffold via API do grafo
              SALVO (erro toast quando não salvo; aviso PII do topo
              cobre estes itens). */}
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="IaC Terraform"
            hint="Scaffold .tf — revisar antes de aplicar"
            onClick={() => void runCopy("iac-tf")}
          />
          <ExportItem
            icon={<FileCode2 size={14} />}
            label="IaC CDK"
            hint="Scaffold stack.ts AWS"
            onClick={() => void runCopy("iac-cdk")}
          />
        </div>
      )}
    </div>
    <ExportOptionsModal open={optionsOpen} onClose={() => setOptionsOpen(false)} />
    </>
  );
}

function ExportItem({
  icon,
  label,
  hint,
  onClick,
  disabled,
}: {
  icon: ReactNode;
  label: string;
  hint: string;
  onClick: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="menuitem"
      disabled={disabled}
      className="flex w-full items-start gap-2 rounded-lg px-3 py-2 text-left transition hover:bg-white/5 disabled:opacity-40"
      onClick={onClick}
    >
      <span className="mt-0.5 text-slate-300">{icon}</span>
      <span>
        <span className="block text-sm text-slate-100">{label}</span>
        <span className="block text-sm text-[var(--muted)]">{hint}</span>
      </span>
    </button>
  );
}
