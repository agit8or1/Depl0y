// Page-unique ids for SVG gradients and clip paths. A counter cannot collide,
// unlike a few random characters, and needs no randomness at all.
let seq = 0

export function uniqueId (prefix = 'id') {
  seq += 1
  return `${prefix}-${seq}`
}
