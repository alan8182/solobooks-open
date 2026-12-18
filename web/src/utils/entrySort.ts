/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

export interface DatedEntryLike {
  id?: string | number | null
  date?: string | null
  occurDate?: string | null
  created_at?: string | null
  createdAt?: string | null
}

export function sortEntriesByDateDescending<T extends DatedEntryLike>(entries: T[]): T[] {
  const dateKey = (entry: DatedEntryLike) => String(entry.date || entry.occurDate || '').slice(0, 10)
  const createdKey = (entry: DatedEntryLike) => String(entry.created_at || entry.createdAt || '')
  return [...entries].sort((left, right) => {
    const leftDate = dateKey(left)
    const rightDate = dateKey(right)
    if (!leftDate && !rightDate) return 0
    if (!leftDate) return 1
    if (!rightDate) return -1
    const byDate = rightDate.localeCompare(leftDate)
    if (byDate !== 0) return byDate

    const leftCreated = createdKey(left)
    const rightCreated = createdKey(right)
    if (leftCreated && rightCreated && leftCreated !== rightCreated) {
      return rightCreated.localeCompare(leftCreated)
    }

    if (left.id != null && right.id != null) {
      return String(left.id).localeCompare(String(right.id))
    }
    return 0
  })
}
