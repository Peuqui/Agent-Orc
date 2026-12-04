import { type Ref, nextTick, ref } from 'vue'
import { type Reason, TOP_ROOM_PX, isFollowing, moveFor } from '../feedScroll'

// Where the reader was in the feed of each agent, as the first message in view and how far below the
// upper edge it began: kept while the app is open, so that coming back lands where the reader was.
const remembered = new Map<string, { id: string; offset: number }>()

/**
 * The scrolling of a feed of answers (the rules are in feedScroll.ts). The list's elements carry their
 * message's id in `data-anchor`; `unreadIds` lists the unread answers, the oldest first.
 */
export function useFeedScroll(box: Ref<HTMLElement | undefined>, sessionId: string, unreadIds: () => string[]) {
  const following = ref(true)
  // Unread answers that lie below the part of the list in view.
  const unreadBelow = ref(0)
  const firstUnreadId = (): string | undefined => unreadIds()[0]
  // A reading aloud rolls the list along until the reader scrolls by hand.
  let followsSpeech = true

  const anchor = (id: string): HTMLElement | null => box.value?.querySelector<HTMLElement>(`[data-anchor="${CSS.escape(id)}"]`) ?? null
  const endTop = (scroller: HTMLElement): number => scroller.scrollHeight - scroller.clientHeight
  // The room a pinned question takes at the upper edge (see AnswersFeed): what is read from its top stops below it.
  const pinnedRoom = (element: HTMLElement): number => {
    const pinned = element.closest('section')?.querySelector<HTMLElement>('[data-pinned]')
    return pinned && !pinned.contains(element) ? pinned.getBoundingClientRect().height : 0
  }

  function toEnd(): void {
    if (box.value) box.value.scrollTo({ top: endTop(box.value) })
  }

  // Where reading begins for an answer: its request, when the answer is the first one of it (the request stands right
  // above, so the reader sees what was asked and the answer's beginning together), else the answer itself.
  const readingStart = (answer: HTMLElement): HTMLElement => {
    const section = answer.closest('section')
    const first = section?.querySelector<HTMLElement>('article[data-anchor]')
    const request = section?.querySelector<HTMLElement>('[data-anchor]')
    return first === answer && request ? request : answer
  }

  /** Down until the oldest unread answer, with the request above it, meets the upper edge, or to the end where what follows fits the screen first. Never up. */
  function toOldestUnread(): void {
    const scroller = box.value
    const id = firstUnreadId()
    const element = id === undefined ? null : anchor(id)
    if (!scroller || element === null) return toEnd()
    const start = readingStart(element)
    const above = start.getBoundingClientRect().top - scroller.getBoundingClientRect().top
    scroller.scrollTo({ top: Math.max(scroller.scrollTop, Math.min(endTop(scroller), scroller.scrollTop + above - TOP_ROOM_PX - pinnedRoom(start))) })
  }

  /** Back to where the reader was. */
  function toRemembered(): void {
    const scroller = box.value
    const place = remembered.get(sessionId)
    const element = place === undefined ? null : anchor(place.id)
    if (!scroller || !place || element === null) return toEnd()
    const offsetNow = element.getBoundingClientRect().top - scroller.getBoundingClientRect().top
    scroller.scrollTo({ top: scroller.scrollTop + offsetNow - place.offset })
  }

  /** Something happened (see Reason): the list goes where the rules say, or stays and counts what came in below. */
  async function place(reason: Reason): Promise<void> {
    await nextTick()
    const move = moveFor(reason, { following: following.value, hasUnread: firstUnreadId() !== undefined, hasRemembered: remembered.has(sessionId) })
    if (move === 'end') toEnd()
    else if (move === 'oldestUnread') toOldestUnread()
    else if (move === 'remembered') toRemembered()
    countUnreadBelow()
  }

  /** The unread answers whose top is below the lower edge of the list, oldest first. */
  function unreadBelowView(): string[] {
    const scroller = box.value
    if (!scroller) return []
    const bottom = scroller.getBoundingClientRect().bottom
    return unreadIds().filter((id) => (anchor(id)?.getBoundingClientRect().top ?? 0) >= bottom)
  }

  /** Call when the unread answers or the layout changed: the scroll does it for itself. */
  function countUnreadBelow(): void {
    unreadBelow.value = unreadBelowView().length
  }

  /** The reader scrolled (or the list moved): following or reading, and where the reader is. */
  function onScroll(): void {
    const scroller = box.value
    if (!scroller) return
    following.value = isFollowing(endTop(scroller) - scroller.scrollTop)
    countUnreadBelow()
    const top = scroller.getBoundingClientRect().top
    // A pinned question always sits at the upper edge: it is not where the reader is.
    const first = [...scroller.querySelectorAll<HTMLElement>('[data-anchor]')].find(
      (element) => !element.closest('[data-pinned]') && element.getBoundingClientRect().bottom > top + 1,
    )
    if (first?.dataset.anchor) remembered.set(sessionId, { id: first.dataset.anchor, offset: first.getBoundingClientRect().top - top })
  }

  /** The reader took the list in hand: a reading aloud no longer rolls it along. */
  function takenByHand(): void {
    followsSpeech = false
  }

  /** The button "↓ N new": down to the first unread answer below the view. */
  function showNewBelow(): void {
    const id = unreadBelowView()[0]
    const scroller = box.value
    const element = id === undefined ? null : anchor(id)
    if (!scroller || element === null) return
    scroller.scrollTo({ top: scroller.scrollTop + element.getBoundingClientRect().top - scroller.getBoundingClientRect().top - TOP_ROOM_PX - pinnedRoom(element) })
  }

  /** The answer that is read aloud now comes into view (its top, if it is not wholly in view), until the reader scrolls by hand. */
  function followSpeech(id: string, startsNow: boolean): void {
    if (startsNow) followsSpeech = true
    const scroller = box.value
    const element = anchor(id)
    if (!followsSpeech || !scroller || element === null) return
    const view = scroller.getBoundingClientRect()
    const bounds = element.getBoundingClientRect()
    const room = pinnedRoom(element)
    if (bounds.top >= view.top + room && bounds.bottom <= view.bottom) return
    scroller.scrollTo({ top: scroller.scrollTop + bounds.top - view.top - TOP_ROOM_PX - room })
  }

  /** An answer was read to its end: the list moves on until its end meets the upper edge, so what comes after it (the
   * next one read) stands at the top. Never up, not past the end of the list, and not once the reader scrolled by hand. */
  function passSpoken(id: string): void {
    const scroller = box.value
    const element = anchor(id)
    if (!followsSpeech || !scroller || element === null) return
    const below = element.getBoundingClientRect().bottom - scroller.getBoundingClientRect().top - pinnedRoom(element)
    scroller.scrollTo({ top: Math.max(scroller.scrollTop, Math.min(endTop(scroller), scroller.scrollTop + below)) })
  }

  return { unreadBelow, countUnreadBelow, place, onScroll, takenByHand, showNewBelow, toEnd, followSpeech, passSpoken }
}
