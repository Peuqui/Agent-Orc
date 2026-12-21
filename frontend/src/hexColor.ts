/** Any CSS colour as #rrggbb, for code that cannot read the newer notations (lab, oklch). */
export function hexColor(color: string): string {
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 1
  const context = canvas.getContext('2d')
  if (context === null) throw new Error('No canvas to convert a colour with')
  context.fillStyle = color
  context.fillRect(0, 0, 1, 1)
  const [red, green, blue] = context.getImageData(0, 0, 1, 1).data
  return `#${[red, green, blue].map((channel) => channel!.toString(16).padStart(2, '0')).join('')}`
}
