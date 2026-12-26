/** Reject zero-area / collinear drawn rings before calling the region API. */
export function polygonHasArea(points: number[][]): boolean {
  const unique = new Set<string>()
  for (const point of points) {
    if (!Array.isArray(point) || point.length < 2) continue
    const lng = Number(point[0])
    const lat = Number(point[1])
    if (Number.isFinite(lng) && Number.isFinite(lat)) unique.add(`${lng.toFixed(8)},${lat.toFixed(8)}`)
  }
  if (unique.size < 3) return false
  let twiceArea = 0
  for (let i = 0; i < points.length; i += 1) {
    const a = points[i]!
    const b = points[(i + 1) % points.length]!
    twiceArea += Number(a[0]) * Number(b[1]) - Number(b[0]) * Number(a[1])
  }
  return Math.abs(twiceArea) > 1e-14
}
