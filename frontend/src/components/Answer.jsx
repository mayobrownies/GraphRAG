import { api } from "../api";
import GraphView from "./GraphView.jsx";

// Ask the backend for a short-lived signed link to the original PDF, then open it in a new tab,
// at `page` when given (the browser's PDF viewer reads #page=N). The browser downloads straight
// from storage, so the PDF never passes through our API.
// The tab opens before the request, while the click still counts as a user action; opening it
// after the await can be blocked as a popup. If the request fails, the tab says so.
export async function openSource(docId, page) {
  const tab = window.open("", "_blank");
  if (tab) { tab.opener = null; tab.document.title = "Opening PDF..."; }
  try {
    const { url } = await api.sourceUrl(docId);
    const target = page ? `${url}#page=${page}` : url;
    if (tab) tab.location.href = target;
    else window.open(target, "_blank", "noopener");
  } catch (e) {
    if (tab) tab.document.body.textContent = `Could not open the PDF: ${e.message}`;
  }
}

// Renders one answer: the text, warnings (no evidence / partial support), source chunks with page numbers,
// and the entity relations the graph passages were found through. Set showGraph={false} to hide the graph (e.g. in side-by-side benchmarks).
export default function Answer({ result, showGraph = true }) {
  if (!result) return null;
  const g = result.graph || { nodes: [], edges: [], paths: [] };
  // Flatten every path into the entity ids and {source,target} relations to highlight inside the graph view.
  const pathNodes = g.paths.flatMap((p) => p.nodes);
  const pathEdges = g.paths.flatMap((p) => p.rels);
  const names = new Map(g.nodes.map((n) => [n.id, n.name]));
  const papers = new Map((result.sources || []).map((s) => [s.doc_id, s.doc_name]));
  // One line per path, e.g. "BERT uses Transformer (bert, p. 3) → Transformer uses multi-head attention (...)"
  // The same relation stated on two pages is one arrow in the drawing; the path lines keep both pages
  const drawnEdges = [...new Map(g.edges.map((e) => [`${e.source}|${e.target}|${e.relation}`,
    { source: e.source, target: e.target, label: e.relation.replace("_", " ") }])).values()];
  const step = (r) => `${names.get(r.source)} ${r.relation.replace("_", " ")} ${names.get(r.target)} (${papers.get(r.doc_id) || "paper"}, p. ${r.page})`;
  return (
    <div>
      <p style={{ whiteSpace: "pre-wrap" }}>{result.answer}</p>
      {result.no_context && <div className="warn">No supporting evidence was found, so no answer was generated.</div>}
      {result.support === "partial" && <div className="warn">Partial support: some parts of the question aren't covered by these passages.</div>}
      {result.sources?.length > 0 && <h3 style={{ fontSize: 14 }}>Sources</h3>}
      {result.sources?.map((s) => (
        <div className="src" key={s.chunk_id}>
          <strong>{s.doc_name}</strong>, page {s.page} <span className="muted">({s.origin})</span>
          <button className="link" onClick={() => openSource(s.doc_id, s.page)}>Open PDF at page {s.page}</button>
          <div className="muted">{s.snippet}</div>
        </div>
      ))}
      {showGraph && g.nodes.length > 0 && (
        <>
          <h3 style={{ fontSize: 14 }}>Graph path used ({g.nodes.length} entities, {g.edges.length} relations)</h3>
          {g.paths.map((p, i) => <div className="muted" key={i}>{p.rels.map(step).join(" → ")}</div>)}
          <GraphView nodes={g.nodes.map((n) => ({ doc_id: n.id, name: n.name }))}
                     edges={drawnEdges}
                     highlightNodes={pathNodes} highlightEdges={pathEdges} />
        </>
      )}
    </div>
  );
}
