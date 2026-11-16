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
// and the papers the answer's graph path went through. Set showGraph={false} to hide the graph (e.g. in side-by-side benchmarks).
export default function Answer({ result, showGraph = true }) {
  if (!result) return null;
  const g = result.graph || { nodes: [], edges: [], paths: [] };
  const sources = result.sources || [];
  // Every cited paper, plus the start of each graph link the answer followed. A paper found by direct
  // search was reached without a link, so it stands alone; the red lines are the links retrieval followed.
  const papers = new Map(sources.map((s) => [s.doc_id, { doc_id: s.doc_id, name: s.doc_name }]));
  g.nodes.forEach((n) => papers.has(n.doc_id) || papers.set(n.doc_id, n));
  const nodes = [...papers.values()];
  const cited = new Set(sources.map((s) => s.doc_id));
  // Each link runs from the paper retrieval started at (source) to the paper it reached (target)
  const reachedBy = new Map(g.edges.map((e) => [e.target, e]));
  const how = (n) => {
    const link = reachedBy.get(n.doc_id);
    if (!cited.has(n.doc_id)) return "not cited; a followed link starts here";
    if (link) return `reached through ${papers.get(link.source)?.name || "a linked paper"} (link ${link.weight.toFixed(2)})`;
    return "found directly by search";
  };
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
      {showGraph && nodes.length > 0 && (
        <>
          <h3 style={{ fontSize: 14 }}>
            Papers used ({cited.size} cited, {g.edges.length} graph link{g.edges.length === 1 ? "" : "s"} followed)
          </h3>
          <GraphView nodes={nodes} edges={g.edges} highlightNodes={nodes.map((n) => n.doc_id)} highlightEdges={g.edges} />
          <ul className="muted paper-origins">
            {nodes.map((n) => <li key={n.doc_id}><strong>{n.name}</strong>: {how(n)}</li>)}
          </ul>
        </>
      )}
    </div>
  );
}
