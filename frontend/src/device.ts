import { jogTrackWidth, TOUCH_POINTER_QUERY } from './jog/sizes'

// A finger rather than a mouse is the main pointer (phones, tablets without a mouse): there,
// giving an input field the focus by itself would open the on-screen keyboard.
export const TOUCH_FIRST = window.matchMedia(TOUCH_POINTER_QUERY)

// Phone-sized screens (below Tailwind's md, set to the same width in style.css): the workspace shows one column
// at a time there. Below a tablet's 800 pixels by a margin, so a display size of 80 or 85 % (750, 706) has room.
// Measured on the browser window, also inside a workspace column (an iframe of the same
// origin): a narrow column on a computer is no phone.
export const PHONE_WIDTH = (window.top ?? window).matchMedia('(max-width: 699px)')

// Room for the workspace tabs in one row even with a single column: tablets held upright (about
// 600 CSS pixels wide), not phones (about 440, measured on a Realme GT Neo2 at 1080 px).
export const TABS_WIDTH = (window.top ?? window).matchMedia('(min-width: 520px)')

// The tab of the workspace column this page is shown in (a column is its agent's page in an iframe
// of the workspace), null on a page of its own. A page opened from a column stays in it.
export const COLUMN_TAB = window.self === window.top ? null : (window.frameElement?.getAttribute('data-tab') ?? null)

// Track width in pixels of the jog (scroll strip) at the right edge of a terminal or an answers
// list (sizes shared with the other programs in jog/sizes.ts). Things laid over the list keep clear of it.
export const JOG_TRACK_WIDTH_PX = jogTrackWidth(TOUCH_FIRST.matches)

/** Operated by finger: its browser follows the viewport meta tag (viewport.ts). */
export const TOUCH_DEVICE = window.matchMedia('(pointer: coarse)').matches

/** Whether WebGL2 can draw here: browsers without a graphics driver know the API but give no context. */
export function webgl2Available(): boolean {
  const context = document.createElement('canvas').getContext('webgl2')
  // Browsers keep only a few contexts at a time: the probe gives its own back at once.
  context?.getExtension('WEBGL_lose_context')?.loseContext()
  return context !== null
}
