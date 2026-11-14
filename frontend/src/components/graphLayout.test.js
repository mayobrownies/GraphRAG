import cytoscape from "cytoscape";
import { describe, expect, it } from "vitest";
import { highlight, placeNodes } from "./graphLayout.js";

// Six papers, all linked, like a small group.
function graph() {
  const ids = ["a", "b", "c", "d", "e", "f"];
  const elements = ids.map((id) => ({ data: { id } }));
  ids.forEach((s, i) => ids.slice(i + 1).forEach((t) => elements.push({ data: { id: s + t, source: s, target: t } })));
  return cytoscape({ headless: true, elements });
}

describe("placeNodes", () => {
  it("spreads the papers over the container instead of a small knot", () => {
    const c = graph();
    placeNodes(c, { w: 600, h: 420 }, new Map());
    const bb = c.nodes().boundingBox();
    expect(bb.w).toBeGreaterThan(300);
    expect(bb.h).toBeGreaterThan(200);
  });

  it("puts the same papers back where they were, e.g. after switching tabs", () => {
    const saved = new Map();
    const first = graph();
    placeNodes(first, { w: 600, h: 420 }, saved);
    const before = first.nodes().map((n) => ({ id: n.id(), ...n.position() }));

    const again = graph(); // a fresh instance, as after a remount
    placeNodes(again, { w: 600, h: 420 }, saved);
    for (const { id, x, y } of before) {
      expect(again.getElementById(id).position()).toEqual({ x, y });
    }
  });

  it("lays out from scratch when a paper has no saved position", () => {
    const saved = new Map([["a", { x: 1, y: 1 }]]);
    const c = graph();
    placeNodes(c, { w: 600, h: 420 }, saved);
    expect(saved.size).toBe(6);
    expect(c.nodes().boundingBox().w).toBeGreaterThan(300);
  });
});

describe("highlight", () => {
  const hl = (c) => c.elements(".hl").map((e) => e.id()).sort();

  it("marks every listed paper and link, wherever they fall in the graph's order", () => {
    // The cited papers come after uncited ones: an early stop would mark only some of them
    const c = graph();
    highlight(c, ["a", "e", "f"], [{ source: "f", target: "e" }]);
    expect(hl(c)).toEqual(["a", "e", "ef", "f"]);
  });

  it("clears the previous highlight", () => {
    const c = graph();
    highlight(c, ["a", "b"], [{ source: "a", target: "b" }]);
    highlight(c, ["c"], []);
    expect(hl(c)).toEqual(["c"]);
  });
});
