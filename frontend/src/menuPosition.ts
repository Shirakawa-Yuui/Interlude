/** 右键菜单视口边界检测：下方/右侧不够时以鼠标点为右下角向左上展开。 */
export function fitMenuPosition(el: HTMLElement | null, clientX: number, clientY: number, padding = 6): { x: number; y: number } {
  const rect = el?.getBoundingClientRect()
  const width = rect?.width || 170
  const height = rect?.height || 130
  let x = clientX
  let y = clientY
  if (x + width > window.innerWidth - padding) x = Math.max(padding, clientX - width)
  if (y + height > window.innerHeight - padding) y = Math.max(padding, clientY - height)
  x = Math.min(x, Math.max(padding, window.innerWidth - width - padding))
  y = Math.min(y, Math.max(padding, window.innerHeight - height - padding))
  return { x, y }
}
