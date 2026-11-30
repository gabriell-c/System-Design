/**
 * SVG export from the canvas — clean, vector, board-ready.
 *
 * R18 — SVG simplificado: sem Excalidraw/desenho livre, sem zonas —
 * apenas nós (retângulo + label + kind) com viewBox calculado pelos
 * bounds reais dos nós (fit-to-bounds, sem clamping para o frame
 * 0..1600x900). `width`/`height` em `renderSvg` são fallback para o
 * canvas vazio; posições fora do 0,0 do canvas sobrevivem intactas.
 */

import type { Edge, Node } from "@xyflow/react";
import type { CanvasNodeData } from "./types";

const NS = "http://www.w3.org/2000/svg";
const FALLBACK_VIEWBOX_W = 1600;
const FALLBACK_VIEWBOX_H = 900;
const VIEWBOX_PADDING = 48;
const DEFAULT_NODE_W = 220;
const DEFAULT_NODE_H = 88;

type FittedBox = { x: number; y: number; width: number; height: number };

function el(tag: string, attrs: Record<string, string> = {}) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  return e;
}

function textNode(content: string, attrs: Record<string, string> = {}) {
  const t = document.createElementNS(NS, "text");
  for (const [k, v] of Object.entries(attrs)) t.setAttribute(k, v);
  t.textContent = content;
  return t;
}

/**
 * R18 — fit-to-bounds: min/max das posições dos nós (incluindo
 * width/height), com padding de 48 em cada lado. Canvas vazio →
 * fallback 1600x900 a partir de 0,0.
 */
function fittedBox(nodes: Node<CanvasNodeData>[], fallback?: { w?: number; h?: number }): FittedBox {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const n of nodes) {
    const w = Number(n.width ?? DEFAULT_NODE_W);
    const h = Number(n.height ?? DEFAULT_NODE_H);
    minX = Math.min(minX, n.position.x);
    minY = Math.min(minY, n.position.y);
    maxX = Math.max(maxX, n.position.x + w);
    maxY = Math.max(maxY, n.position.y + h);
  }
  if (!Number.isFinite(minX)) {
    return { x: 0, y: 0, width: fallback?.w ?? FALLBACK_VIEWBOX_W, height: fallback?.h ?? FALLBACK_VIEWBOX_H };
  }
  return {
    x: minX - VIEWBOX_PADDING,
    y: minY - VIEWBOX_PADDING,
    width: maxX - minX + VIEWBOX_PADDING * 2,
    height: maxY - minY + VIEWBOX_PADDING * 2,
  };
}

function svgForNodes(nodes: Node<CanvasNodeData>[], opts?: { width?: number; height?: number }) {
  const box = fittedBox(nodes, { w: opts?.width, h: opts?.height });
  const svg = el("svg", {
    xmlns: NS,
    width: String(box.width),
    height: String(box.height),
    viewBox: `${box.x} ${box.y} ${box.width} ${box.height}`,
  });

  // Background cobrindo o box ajustado (não um frame fixo).
  svg.appendChild(
    el("rect", {
      x: String(box.x),
      y: String(box.y),
      width: String(box.width),
      height: String(box.height),
      fill: "#070b10",
    }),
  );

  // Nodes — posições transladas para a origem do box (sem clamping, R18).
  for (const n of nodes) {
    const x = n.position.x - box.x;
    const y = n.position.y - box.y;
    const w = Number(n.width ?? DEFAULT_NODE_W);
    const h = Number(n.height ?? DEFAULT_NODE_H);
    const label = n.data.label ?? "";
    const kind = n.data.kind ?? "";

    svg.appendChild(
      el("rect", {
        x: String(x),
        y: String(y),
        width: String(w),
        height: String(h),
        rx: "12",
        fill: "#121821",
        stroke: "#334155",
        "stroke-width": "1.5",
      }),
    );
    svg.appendChild(
      textNode(label, {
        x: String(x + 16),
        y: String(y + 28),
        fill: "#f1f5f9",
        "font-size": "14",
        "font-family": "system-ui, sans-serif",
        "font-weight": "600",
      }),
    );
    if (kind) {
      svg.appendChild(
        textNode(kind.toUpperCase(), {
          x: String(x + 16),
          y: String(y + 44),
          fill: "#94a3b8",
          "font-size": "10",
          "font-family": "system-ui, sans-serif",
        }),
      );
    }
  }

  return { svg, box };
}

export function renderSvg(
  nodes: Node<CanvasNodeData>[],
  edges: Edge[],
  opts: { title: string; width?: number; height?: number } = { title: "Arquitetura" },
) {
  const { svg, box } = svgForNodes(nodes, { width: opts.width, height: opts.height });

  // Title block ancorado na base do box ajustado.
  const footer = el("g", { transform: `translate(${box.x + 24}, ${box.y + box.height - 80})` });
  footer.appendChild(textNode(opts.title, { fill: "#f1f5f9", "font-size": "16", "font-weight": "600" }));
  footer.appendChild(
    textNode("Archia — System Design Editor", { x: "0", y: "24", fill: "#94a3b8", "font-size": "11" }),
  );
  svg.appendChild(footer);

  return new XMLSerializer().serializeToString(svg);
}

export function downloadSvg(svg: string, filename: string): void {
  const blob = new Blob([svg], { type: "image/svg+xml;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
