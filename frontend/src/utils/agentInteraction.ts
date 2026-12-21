/** Pure Agent interaction helpers shared by the Pinia store and Node unit tests. */
export function buildParameterUpdateMessage(answers: Record<string, unknown>, labels: Record<string, string> = {}): string[] {
  const clauses: string[] = []
  for (const [name, value] of Object.entries(answers)) {
    if (value === '' || value === null || value === undefined) continue
    if (name === 'newFacilityCount') clauses.push(`新增数量改成${value}家`)
    else if (name === 'serviceThresholdMeters') clauses.push(`服务半径改成${value}米`)
    else clauses.push(`${labels[name] ?? name}改成${value}`)
  }
  return clauses
}

export function isConfirmationFailureCode(code: unknown): boolean {
  return String(code ?? '').startsWith('CONFIRMATION_')
}
