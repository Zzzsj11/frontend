export const bytes = (value = 0) => {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  let size = value
  let index = 0
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024
    index += 1
  }
  return `${size.toFixed(index >= 3 ? 2 : 1)} ${units[index]}`
}
export const mbps = (value = 0) => `${((value * 8) / 1_000_000).toFixed(2)} Mbps`
export const seconds = (value = 0) =>
  value >= 60 ? (value / 60).toFixed(1) + ' 分' : value.toFixed(0) + ' 秒'
