import { useEffect, useRef } from "react";
import cytoscape from "cytoscape";
import { placeNodes, positions } from "./graphLayout.js";

// Undirected edges are matched by their unordered pair of paper ids.
const pairKey = (a, b) => (a < b ? `${a}|${b}` : `${b}|${a}`);

// Paper graph: one node per paper (id = doc_id), undirected edges weighted by embedding similarity.
// Edge width grows with the weight; the label shows it to 2 decimals.
// The answer's entity path reuses it: entity ids go in doc_id, and an edge with a label (the relation)
// is drawn as an arrow from source to target, at the base width.
// onSelect(id | null): a paper was clicked, or the empty background (null). onOpen(id): a paper was double-clicked.
// selectedId: the paper to mark as selected.
export default function GraphView({ nodes, edges, highlightNodes = [], highlightEdges = [], selectedId = null, onSelect, onOpen }) {
  const box = useRef(null);
  const cy = useRef(null);
  // Cytoscape's handlers are registered once, so they read the latest callbacks through refs.
  const onSelectRef = useRef(onSelect);
  const onOpenRef = useRef(onOpen);
  useEffect(() => { onSelectRef.current = onSelect; onOpenRef.current = onOpen; });

  useEffect(() => {
    cy.current = cytoscape({
      container: box.current,
      // fit() zooms a graph of one or two papers until they fill the box; cap it so labels stay readable
      maxZoom: 1.5,
      style: [
        { selector: "node", style: { label: "data(name)", "font-size": 10, "background-color": "#2457d6", width: 18, height: 18, "text-valign": "bottom", "text-margin-y": 4 } },
        { selector: "edge", style: { label: "data(label)", "font-size": 8, width: "data(width)", "line-color": "#c0c6d0", "curve-style": "bezier" } },
        // Entity relations: the label is a word ("uses"), not a weight, so it gets readable text on a backing
        { selector: "edge[?arrow]", style: {
          "target-arrow-shape": "triangle", "target-arrow-color": "#c0c6d0", "font-size": 12, color: "#111827",
          "text-background-color": "#ffffff", "text-background-opacity": 0.9, "text-background-padding": 2, "text-rotation": "autorotate",
        } },
        { selector: "node.hl", style: { "background-color": "#f04438", width: 22, height: 22 } },
        { selector: "edge.hl", style: { "line-color": "#f04438", "target-arrow-color": "#f04438" } },
        { selector: "node.sel", style: { "border-width": 3, "border-color": "#111827", width: 24, height: 24, "font-weight": "bold" } },
        // Cytoscape's own selection overlay would fight the .sel style above
        { selector: "node:selected", style: { "overlay-opacity": 0 } },
      ],
    });
    const c = cy.current;
    c.on("tap", "node", (e) => onSelectRef.current && onSelectRef.current(e.target.id()));
    c.on("tap", (e) => e.target === c && onSelectRef.current && onSelectRef.current(null));
    c.on("dbltap", "node", (e) => onOpenRef.current && onOpenRef.current(e.target.id()));
    c.on("dragfree", "node", (e) => positions.set(e.target.id(), { ...e.target.position() }));
    // The box narrows when the paper panel opens beside it; refit so no paper ends up out of view
    const observer = new ResizeObserver(() => { c.resize(); if (c.nodes().length) c.fit(undefined, 30); });
    observer.observe(box.current);
    return () => { observer.disconnect(); c.destroy(); };
  }, []);

  // Rebuild and re-place only when the papers or links change. The parent re-renders on every
  // click (and passes new arrays each time), so depending on the arrays themselves re-ran the
  // layout and threw away the picture whenever a paper was clicked.
  const graphKey = JSON.stringify([
    nodes.map((n) => [n.doc_id, n.name]),
    edges.map((e) => [e.source, e.target, e.weight, e.label]),
  ]);
  useEffect(() => {
    const c = cy.current;
    if (!c) return;
    const nodeIds = new Set(nodes.map((n) => n.doc_id));
    const shown = edges.filter((e) => nodeIds.has(e.source) && nodeIds.has(e.target));
    // Widths span the weights on screen, not the full 0.3 to 1 range: similar papers all score about
    // 0.55 to 0.85, which made every line look equally thick. Thinnest is the weakest link shown, thickest the strongest
    const low = Math.min(...shown.map((e) => e.weight));
    const high = Math.max(...shown.map((e) => e.weight));
    const width = (w) => (high > low ? 1.5 + (4.5 * (w - low)) / (high - low) : 3.5);
    c.elements().remove();
    c.add([
      ...nodes.map((n) => ({ data: { id: n.doc_id, name: n.name } })),
      ...shown.map((e, i) => ({
        data: {
          id: `e${i}-${e.source}-${e.target}`, source: e.source, target: e.target, weight: e.weight ?? 1,
          width: e.label ? 2 : width(e.weight), label: e.label ?? e.weight.toFixed(2), arrow: Boolean(e.label),
        },
      })),
    ]);
    placeNodes(c, { w: box.current?.clientWidth, h: box.current?.clientHeight });
  }, [graphKey]);

  // Highlighting only recolors; it never moves anything.
  const highlightKey = JSON.stringify([highlightNodes, highlightEdges.map((e) => pairKey(e.source, e.target))]);
  useEffect(() => {
    const c = cy.current;
    if (!c) return;
    const hn = new Set(highlightNodes);
    const he = new Set(highlightEdges.map((e) => pairKey(e.source, e.target)));
    c.elements().removeClass("hl");
    // filter, not forEach: Cytoscape's forEach stops at the first callback that returns false, so
    // `has(...) && addClass(...)` skipped every paper after the first one that wasn't highlighted
    c.nodes().filter((n) => hn.has(n.id())).addClass("hl");
    c.edges().filter((e) => he.has(pairKey(e.data("source"), e.data("target")))).addClass("hl");
  }, [highlightKey, graphKey]);

  useEffect(() => {
    const c = cy.current;
    if (!c) return;
    c.nodes().removeClass("sel");
    if (selectedId) c.getElementById(selectedId).addClass("sel");
  }, [selectedId, graphKey]);

  return <div ref={box} className="graph" />;
}
