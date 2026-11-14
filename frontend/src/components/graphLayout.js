// Where each paper was last placed, by doc_id. Module level, so it outlives this component:
// switching tabs unmounts the Graph Explorer, and coming back restores the same picture.
// Dragging a paper updates its entry.
export const positions = new Map();

// Box size used when the container has no size yet (it is 420px tall in styles.css).
const FALLBACK = { w: 600, h: 420 };

// Place the papers. If every paper already has a saved position (same graph, or a remount), reuse
// them. Otherwise run cose inside a box the size of the container: cose's own spacing packs a
// handful of papers into about 50px, and fit() can't zoom in past maxZoom, so without the box
// the graph is drawn as a small knot in the middle.
export function placeNodes(c, size, saved = positions) {
  const nodes = c.nodes();
  if (nodes.length === 0) return;
  if (nodes.every((n) => saved.has(n.id()))) {
    c.layout({ name: "preset", positions: (n) => saved.get(n.id()), fit: true, padding: 30 }).run();
    return;
  }
  const w = size.w || FALLBACK.w;
  const h = size.h || FALLBACK.h;
  c.layout({
    name: "cose", animate: false, randomize: true, fit: true, padding: 30,
    boundingBox: { x1: 0, y1: 0, w, h },
  }).run();
  nodes.forEach((n) => saved.set(n.id(), { ...n.position() }));
}
