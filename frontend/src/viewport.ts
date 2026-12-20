// The display size of a touch device: the page is laid out wider (or narrower) than the device would and scaled
// to fit its screen, so more (or less) fits and the layout of that width applies (media and container queries).
// CSS zoom would not do: the queries would keep answering for the device's own width. Desktop browsers ignore the
// viewport meta tag; they have a zoom of their own.

/** The viewport meta tag's content for a display size in percent; `original` is the page's own, for 100 %. */
export function viewportContent(original: string, percent: number, screenWidth: number): string {
  if (percent === 100) return original
  const width = Math.round((screenWidth * 100) / percent)
  const scale = (percent / 100).toFixed(3)
  const kept = original.split(',').map((part) => part.trim()).filter((part) => !/^(width|initial-scale)=/.test(part))
  // The limits too: a browser does not rescale a shown page for a new initial-scale alone (it would stay cut off).
  return [`width=${width}`, `initial-scale=${scale}`, `minimum-scale=${scale}`, `maximum-scale=${scale}`, ...kept].join(', ')
}
