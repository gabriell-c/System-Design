/**
 * R3 — guarda de import destrutivo (TopBar "Importar JSON" + drop do
 * DesignCanvas).
 *
 * O import substitui o diagrama atual pelo snapshot importado. Se o canvas
 * tem alterações não salvas (document-slice `dirty` OU save-slice
 * `saveStatus === "dirty"`), pedimos confirmação ao usuário ANTES de
 * carregar; cancelar aborta o import e preserva o canvas.
 *
 * Roadmap (feature futura, documentada): merge de import / "importar como
 * novo diagrama" — por enquanto o import é substituição.
 */
export async function guardImport(
  state: { dirty: boolean; saveStatus: string },
  fileLabel: string,
): Promise<boolean> {
  const hasUnsaved = state.dirty || state.saveStatus === "dirty";
  if (!hasUnsaved) return true;
  return window.confirm(
    `O canvas tem alterações não salvas. Substituir por ${fileLabel}?`,
  );
}
