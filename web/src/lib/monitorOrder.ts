/**
 * Number of patients whose position differs between the frozen and live risk orders.
 * Telemetry ticks that do not affect the ranking produce zero and must not accumulate.
 */
export function pendingSortUpdateCount(
  frozenOrder: readonly number[],
  liveOrder: readonly number[],
): number {
  const frozenPositions = new Map(frozenOrder.map((id, index) => [id, index]));
  const livePositions = new Map(liveOrder.map((id, index) => [id, index]));
  let moved = 0;
  for (const id of new Set([...frozenOrder, ...liveOrder])) {
    if (frozenPositions.get(id) !== livePositions.get(id)) moved += 1;
  }
  return moved;
}
