import { computed, type ComputedRef, reactive } from 'vue'
import { useToast } from './useToast'

/**
 * The server's entries without those the user just dealt with: hidden at once, before the next
 * look at the server says so (that takes a moment, and an entry still shown was tapped again).
 * `deal` hides the entry and tells the server; it is back if that did not go through (false).
 */
export function useHiddenAtOnce<Entry extends { id: string }>(
  entries: () => Entry[],
): { shown: ComputedRef<Entry[]>; deal: (id: string, tell: () => Promise<void>) => Promise<boolean> } {
  const toast = useToast()
  const hidden = reactive(new Set<string>())

  async function deal(id: string, tell: () => Promise<void>): Promise<boolean> {
    hidden.add(id)
    try {
      await tell()
    } catch (error) {
      hidden.delete(id)
      toast.error(error)
      return false
    }
    return true
  }

  return { shown: computed(() => entries().filter((entry) => !hidden.has(entry.id))), deal }
}
