/**
 * The colour the dashboard pins for a node of a Sankey's later steps.
 *
 * The first step is coloured by the lineage palette (its own pins included);
 * a later step whose column the dashboard pins (`category_colors`: a grant
 * type, say) wears those colours instead of its lineage's, so a value keeps
 * one colour on every tile and under every filter.
 */
export function laterStepPins(
  stepCols: readonly string[],
  pinsFor: (column: string) => Record<string, string> | null | undefined,
): (stepIndex: number, label: string) => string | undefined {
  const byStep = stepCols.map((col, k) => (k === 0 ? null : pinsFor(col) ?? null));
  return (stepIndex, label) => byStep[stepIndex]?.[label] || undefined;
}
