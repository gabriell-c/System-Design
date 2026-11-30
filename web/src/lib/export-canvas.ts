"use client";

/**
 * Export de canvas: PNG (html-to-image), PDF (print window) e pacote
 * único de markdown com diagrama embutido.
 *
 * Limitações documentadas (R20):
 * - html-to-image: assets cross-origin e webfonts podem não renderizar
 *   no capture (CORS bloqueia → fonte/imagem ausente no PNG).
 * - PDF = janela de impressão ("Salvar como PDF" do browser); geração
 *   direta com jsPDF é roadmap — sem dependência nova hoje.
 */

import type { Edge, Node } from "@xyflow/react";
import { getNodesBounds, getViewportForBounds } from "@xyflow/react";
import { toPng } from "html-to-image";
import {
  downloadDataUrl,
  toArchitectureMarkdown,
  toArchitecturePrintHtml,
  type ExportComment,
} from "./export";
import type { AnalysisResult, CanvasNodeData, ProjectNfr } from "./types";
import {
  BOARD_LEGEND_HEIGHT,
  BOARD_LEGEND_WIDTH,
  BOARD_PADDING,
  BOARD_TITLE_BLOCK_HEIGHT,
  type BoardExportMeta,
  renderLegendHtml,
  renderTitleBlockHtml,
} from "./export-board";

export type CaptureCanvasOptions = {
  width?: number;
  height?: number;
  backgroundColor?: string;
  padding?: number;
  pixelRatio?: number;
  /** Inclui title block + legenda no artefato exportado (board-ready). */
  boardReady?: boolean;
  meta?: BoardExportMeta;
};

export async function captureCanvasPng(
  nodes: Node<CanvasNodeData>[],
  options?: CaptureCanvasOptions,
): Promise<string> {
  if (nodes.length === 0) {
    throw new Error("Canvas vazio — adicione blocos ou cards antes de exportar a imagem.");
  }
  const viewport = document.querySelector(".react-flow__viewport") as HTMLElement | null;
  if (!viewport) {
    throw new Error("Canvas não encontrado na página.");
  }

  const diagramWidth = options?.width ?? 1600;
  const diagramHeight = options?.height ?? 900;
  const padding = options?.padding ?? 0.15;
  const backgroundColor = options?.backgroundColor ?? "#070b10";
  const boardReady = options?.boardReady ?? false;
  const meta: BoardExportMeta = options?.meta ?? { title: "Arquitetura" };

  const bounds = getNodesBounds(nodes);
  const { x, y, zoom } = getViewportForBounds(bounds, diagramWidth, diagramHeight, 0.25, 1.75, padding);

  const footerHeight = boardReady ? BOARD_TITLE_BLOCK_HEIGHT + BOARD_PADDING : 0;
  const legendColumn = boardReady ? BOARD_LEGEND_WIDTH + BOARD_PADDING : 0;
  const totalWidth = diagramWidth + legendColumn + (boardReady ? BOARD_PADDING * 2 : 0);
  const totalHeight = diagramHeight + footerHeight + (boardReady ? BOARD_PADDING * 2 : 0);

  const wrapper = document.createElement("div");
  wrapper.style.position = "fixed";
  wrapper.style.left = "-10000px";
  wrapper.style.top = "0";
  wrapper.style.width = `${totalWidth}px`;
  wrapper.style.height = `${totalHeight}px`;
  wrapper.style.background = backgroundColor;

  const vpClone = viewport.cloneNode(true) as HTMLElement;
  vpClone.style.position = "absolute";
  vpClone.style.top = `${boardReady ? BOARD_PADDING : 0}px`;
  vpClone.style.left = `${boardReady ? BOARD_PADDING : 0}px`;
  vpClone.style.width = `${diagramWidth}px`;
  vpClone.style.height = `${diagramHeight}px`;
  vpClone.style.transform = `translate(${x}px, ${y}px) scale(${zoom})`;
  vpClone.style.overflow = "hidden";
  wrapper.appendChild(vpClone);

  if (boardReady) {
    const footer = document.createElement("div");
    footer.style.position = "absolute";
    footer.style.left = `${BOARD_PADDING}px`;
    footer.style.right = `${BOARD_LEGEND_WIDTH + BOARD_PADDING * 2}px`;
    footer.style.bottom = `${BOARD_PADDING}px`;
    footer.style.height = `${BOARD_TITLE_BLOCK_HEIGHT}px`;
    footer.style.padding = "12px 16px";
    footer.style.background = "rgba(13,18,25,0.98)";
    footer.style.border = "1px solid rgba(255,255,255,0.1)";
    footer.style.borderRadius = "8px";
    footer.innerHTML = renderTitleBlockHtml(meta);
    wrapper.appendChild(footer);

    const legend = document.createElement("div");
    legend.style.position = "absolute";
    legend.style.right = `${BOARD_PADDING}px`;
    legend.style.bottom = `${BOARD_PADDING}px`;
    legend.style.width = `${BOARD_LEGEND_WIDTH}px`;
    legend.style.minHeight = `${BOARD_LEGEND_HEIGHT}px`;
    legend.style.padding = "12px";
    legend.style.background = "rgba(13,18,25,0.98)";
    legend.style.border = "1px solid rgba(255,255,255,0.1)";
    legend.style.borderRadius = "8px";
    legend.innerHTML = renderLegendHtml();
    wrapper.appendChild(legend);
  }

  document.body.appendChild(wrapper);
  try {
    const pixelRatio = options?.pixelRatio ?? 2;
    return await toPng(wrapper, {
      backgroundColor,
      width: totalWidth,
      height: totalHeight,
      pixelRatio,
    });
  } finally {
    document.body.removeChild(wrapper);
  }
}

/**
 * Exporta o diagrama do canvas em PNG.
 *
 * R10 — `boardReady` default `false`: gera o diagrama limpo, sem title
 * block/legenda. Callers que querem o artefato board-ready passam
 * `boardReady: true` explicitamente (e o `meta` correspondente).
 */
export async function exportArchitecturePng(
  filename: string,
  nodes: Node<CanvasNodeData>[],
  options?: {
    boardReady?: boolean;
    meta?: BoardExportMeta;
    width?: number;
    height?: number;
    padding?: number;
    pixelRatio?: number;
  },
): Promise<void> {
  const dataUrl = await captureCanvasPng(nodes, {
    boardReady: options?.boardReady ?? false,
    meta: options?.meta,
    width: options?.width,
    height: options?.height,
    padding: options?.padding,
    pixelRatio: options?.pixelRatio,
  });
  downloadDataUrl(filename, dataUrl);
}

/**
 * Exporta o pacote em PDF via janela de impressão (R20 — sem jsPDF).
 *
 * R13 — retorna `{ diagramIncluded }`: true quando a captura do diagrama
 * foi bem-sucedida; o menu pode avisar o usuário quando `false`
 * ("o PDF saiu só com o texto"). Throw em pop-up bloqueado inalterado.
 */
export async function exportArchitecturePdf(
  name: string,
  nodes: Node<CanvasNodeData>[],
  edges: Edge[],
  options?: {
    context?: string;
    nfr?: ProjectNfr | null;
    analysis?: AnalysisResult | null;
    includeDiagram?: boolean;
    meta?: BoardExportMeta;
  },
): Promise<{ diagramIncluded: boolean }> {
  let diagramDataUrl: string | null = null;
  if (options?.includeDiagram !== false && nodes.length > 0) {
    try {
      diagramDataUrl = await captureCanvasPng(nodes, {
        width: 1400,
        height: 780,
        boardReady: true,
        meta: options?.meta ?? { title: name, nfr: options?.nfr },
      });
    } catch {
      diagramDataUrl = null;
    }
  }
  const html = toArchitecturePrintHtml(name, nodes, edges, {
    context: options?.context,
    nfr: options?.nfr,
    analysis: options?.analysis,
    diagramDataUrl,
  });
  const win = window.open("", "_blank", "noopener,noreferrer,width=960,height=720");
  if (!win) {
    throw new Error("Pop-up bloqueado — permita janelas para exportar PDF.");
  }
  win.document.open();
  win.document.write(html);
  win.document.close();
  return { diagramIncluded: diagramDataUrl != null };
}

/**
 * R8 — pacote único de arquitetura: um único arquivo `.md` com o diagrama
 * embutido como `![Diagrama da arquitetura](dataURL)` (PNG board-ready
 * 1400x780 em base64), logo abaixo do título, + comentários abertos
 * (R9, via `opts.comments`).
 *
 * Nota: o base64 do PNG faz o pacote chegar a 2-4MB em grafos grandes
 * (aceitável para PR/Notion). Se a captura falhar (sem canvas na página),
 * o pacote é gerado sem o diagrama. `kb` = tamanho do markdown em KB.
 */
export async function toArchitecturePackageSingleFile(
  name: string,
  nodes: Node<CanvasNodeData>[],
  edges: Edge[],
  opts?: {
    context?: string;
    nfr?: ProjectNfr | null;
    analysis?: AnalysisResult | null;
    comments?: ExportComment[];
  },
): Promise<{ markdown: string; kb: number }> {
  let diagramDataUrl: string | null = null;
  if (nodes.length > 0) {
    try {
      diagramDataUrl = await captureCanvasPng(nodes, {
        width: 1400,
        height: 780,
        boardReady: true,
        meta: { title: name, nfr: opts?.nfr },
      });
    } catch {
      diagramDataUrl = null;
    }
  }
  const markdown = injectDiagramAfterTitle(
    toArchitectureMarkdown(name, nodes, edges, {
      context: opts?.context,
      nfr: opts?.nfr,
      analysis: opts?.analysis,
      comments: opts?.comments,
    }),
    diagramDataUrl,
  );
  return { markdown, kb: Math.round(markdown.length / 1024) };
}

/** Insere a imagem do diagrama logo após a linha `# título`. */
function injectDiagramAfterTitle(markdown: string, diagramDataUrl: string | null): string {
  if (!diagramDataUrl) return markdown;
  const lines = markdown.split("\n");
  const titleIndex = lines.findIndex((line) => line.startsWith("# "));
  const at = titleIndex === -1 ? 0 : titleIndex + 1;
  lines.splice(at, 0, "", `![Diagrama da arquitetura](${diagramDataUrl})`);
  return lines.join("\n");
}
