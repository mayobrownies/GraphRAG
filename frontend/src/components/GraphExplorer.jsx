import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import GraphView from "./GraphView.jsx";
import { openSource } from "./Answer.jsx";
import { InlineConfirm, InlineInput } from "./Inline.jsx";

/**
 * Graph Explorer tab: manage groups, choose which library papers belong to the active group,
 * and explore the group's paper graph (papers linked by embedding similarity).
 *
 * Each group is a tab with its own rename and delete buttons. Clicking a tab makes it the active
 * group: the papers panel shows its membership and the graph loads its ready papers.
 * New, rename and delete all happen in place inside the tab bar, never in a browser dialog.
 *
 * Props (state owned by App.jsx):
 *   docs, setDocs                 - the user's library
 *   groups, setGroups             - the user's groups; membership calls return the updated group
 *   activeGroup, setActiveGroupId - the group being edited/explored
 *   refreshGroups                 - re-fetches groups (after deleting one the server may create "Group 1")
 *   lastAnswer                    - the Workspace's last question and answer ({ asked, groupId, result }) or null;
 *                                   the papers it cited, and the graph links it followed, can be highlighted
 */
export default function GraphExplorer({ docs, setDocs, groups, setGroups, activeGroup, setActiveGroupId, refreshGroups, lastAnswer }) {
  const [search, setSearch] = useState("");
  const [graph, setGraph] = useState({ nodes: [], edges: [] });
  const [nodeId, setNodeId] = useState(null);
  // Errors are kept per source. A shared message used to be wiped by "+ New group" and Cancel,
  // so a failed library or graph load seemed to vanish when the user touched the group controls.
  const [actionError, setActionError] = useState("");  // group and membership actions (409 name taken, ...)
  const [docsError, setDocsError] = useState("");      // loading the library
  const [graphError, setGraphError] = useState("");    // loading the paper graph
  const [showPath, setShowPath] = useState(true);
  // The one tab-bar edit in progress: null, { kind: "new" }, or { kind: "rename" | "delete", id }
  const [editing, setEditing] = useState(null);

  const groupId = activeGroup?.id;
  const members = activeGroup?.document_ids || [];
  const memberKey = members.join(",");

  // Load the library so the papers panel is current even if the Workspace tab was never opened.
  useEffect(() => { api.documents().then((d) => { setDocs(d); setDocsError(""); }).catch((e) => setDocsError(e.message)); }, []);

  async function load() {
    if (!groupId) return;
    setGraphError("");
    try { setGraph(await api.groupGraph(groupId, search)); setNodeId(null); }
    catch (e) { setGraphError(e.message); }
  }
  // Reload whenever the active group or its membership changes.
  useEffect(() => { load(); }, [groupId, memberKey]);

  // Run a group call and surface any API error (e.g. 409 name already taken) under the Groups card.
  // Returns whether it succeeded, so an inline edit stays open after a failure.
  async function attempt(fn) {
    setActionError("");
    try { await fn(); return true; } catch (e) { setActionError(e.message); return false; }
  }
  // Swap one group in state for the record the server returned.
  const replaceGroup = (g) => setGroups((gs) => gs.map((x) => (x.id === g.id ? g : x)));
  const closeEdit = () => { setEditing(null); setActionError(""); };
  const isEditing = (kind, id) => editing?.kind === kind && editing.id === id;

  const createGroup = async (name) => {
    const ok = await attempt(async () => {
      const g = await api.createGroup(name);
      setGroups((gs) => [...gs, g]);
      setActiveGroupId(g.id);
    });
    if (ok) setEditing(null);
  };
  const renameGroup = async (g, name) => {
    const ok = name === g.name || await attempt(async () => replaceGroup(await api.renameGroup(g.id, name)));
    if (ok) setEditing(null);
  };
  const deleteGroup = async (g) => {
    const ok = await attempt(async () => { await api.deleteGroup(g.id); await refreshGroups(); });
    if (ok) setEditing(null);
  };

  // Tick adds the paper to the active group, untick removes it (it stays in the library).
  const setMember = (docId, inGroup) =>
    attempt(async () => replaceGroup(await (inGroup ? api.addToGroup : api.removeFromGroup)(groupId, docId)));

  // The last answer, if it was asked over this group: every paper it cited is highlighted, plus the
  // graph links retrieval followed to reach papers through the graph. An answer built only from
  // direct matches has no links, so highlighting just the links would often show nothing.
  const answerHere = lastAnswer && lastAnswer.groupId === groupId ? lastAnswer : null;
  // A link's start paper is highlighted with it but may not be cited, so cited papers are counted apart.
  const hl = useMemo(() => {
    if (!showPath || !answerHere) return { nodes: [], edges: [], cited: [] };
    const { sources = [], graph: g } = answerHere.result;
    const paths = g?.paths || [];
    const cited = [...new Set(sources.map((s) => s.doc_id))];
    return {
      nodes: [...new Set([...cited, ...paths.flatMap((p) => p.nodes)])],
      edges: paths.flatMap((p) => p.rels),
      cited,
    };
  }, [showPath, answerHere]);
  const cited = new Set(hl.cited);
  const onPath = new Set(hl.nodes);

  // Details of the clicked paper: its name and its links in the current graph, strongest first.
  const node = graph.nodes.find((n) => n.doc_id === nodeId);
  const names = new Map(graph.nodes.map((n) => [n.doc_id, n.name]));
  const links = node
    ? graph.edges
      .filter((e) => e.source === nodeId || e.target === nodeId)
      .map((e) => {
        const other = e.source === nodeId ? e.target : e.source;
        return { id: other, name: names.get(other) || other, weight: e.weight };
      })
      .sort((a, b) => b.weight - a.weight)
    : [];

  return (
    <>
      <section className="card">
        <h2>Groups</h2>
        <div className="row">
          {groups.map((g) => {
            if (isEditing("rename", g.id))
              return <InlineInput key={g.id} initial={g.name} label={`New name for ${g.name}`}
                                  onSave={(name) => renameGroup(g, name)} onCancel={closeEdit} />;
            if (isEditing("delete", g.id))
              return <InlineConfirm key={g.id} message={`Delete "${g.name}"? Its papers stay in your library.`}
                                    confirmLabel="Delete" onConfirm={() => deleteGroup(g)} onCancel={closeEdit} />;
            return (
              <span key={g.id} className={`group-tab ${g.id === groupId ? "active" : ""}`}>
                <button className="group-name" aria-pressed={g.id === groupId} onClick={() => setActiveGroupId(g.id)}>{g.name}</button>
                <button className="icon" title="Rename" aria-label={`Rename ${g.name}`}
                        onClick={() => { setActionError(""); setEditing({ kind: "rename", id: g.id }); }}>✎</button>
                <button className="icon" title="Delete" aria-label={`Delete ${g.name}`}
                        onClick={() => { setActionError(""); setEditing({ kind: "delete", id: g.id }); }}>×</button>
              </span>
            );
          })}
          {editing?.kind === "new"
            ? <InlineInput label="New group name" placeholder="Group name" saveLabel="Create"
                           onSave={createGroup} onCancel={closeEdit} />
            : <button className="link" onClick={() => { setActionError(""); setEditing({ kind: "new" }); }}>+ New group</button>}
        </div>
        {actionError && <div className="err">{actionError}</div>}
        {!activeGroup && (
          <p className="muted">
            No groups loaded yet. <button className="link" onClick={refreshGroups}>Retry</button>
          </p>
        )}
      </section>
      {activeGroup && (<>
      <section className="card">
        <h2>Papers in "{activeGroup.name}"</h2>
        <p className="muted">Tick the library papers that belong to this group. Only ready papers appear in the graph.</p>
        {docsError && <div className="err">Could not load your library: {docsError}</div>}
        <table>
          <tbody>
            {docs.map((d) => {
              const inGroup = members.includes(d.id);
              return (
                <tr key={d.id}>
                  <td>
                    <label>
                      <input type="checkbox" aria-label={`${d.name} in this group`}
                             checked={inGroup} onChange={() => setMember(d.id, !inGroup)} /> {d.name}
                    </label>
                  </td>
                  <td className="state">
                    <span className={`badge ${d.status}`}>{d.status}</span>
                    <button className="link" onClick={() => openSource(d.id)}>Open PDF</button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {docs.length === 0 && <p className="muted">Your library is empty. Upload a PDF in the Workspace tab.</p>}
      </section>
      <section className="card">
        <h2>Paper graph</h2>
        <div className="row" style={{ marginBottom: 8 }}>
          <input type="text" style={{ maxWidth: 320 }} placeholder="Search papers" value={search}
                 onChange={(e) => setSearch(e.target.value)} onKeyDown={(e) => e.key === "Enter" && load()} />
          <button className="primary" onClick={load}>Apply</button>
          <label className="muted"><input type="checkbox" checked={showPath} onChange={(e) => setShowPath(e.target.checked)} /> Highlight last answer's papers</label>
        </div>
        {showPath && answerHere && (
          <p className="muted hl-note">
            <span className="hl-swatch" aria-hidden="true" /> {hl.cited.length} paper(s) cited by the last answer
            {hl.edges.length > 0 && `, ${hl.edges.length} graph link(s) it followed`}: "{answerHere.asked}"
          </p>
        )}
        {graphError && <div className="err">Could not load the graph: {graphError}</div>}
        <div className={`graph-layout ${node ? "with-panel" : ""}`}>
          <GraphView nodes={graph.nodes} edges={graph.edges}
                     highlightNodes={hl.nodes} highlightEdges={hl.edges}
                     selectedId={nodeId} onSelect={setNodeId} onOpen={(id) => openSource(id)} />
          {node && (
            <aside className="paper-panel" aria-label={`Details for ${node.name}`}>
              <div className="panel-head">
                <h3>{node.name}</h3>
                <button className="icon" title="Close" aria-label="Close paper details" onClick={() => setNodeId(null)}>×</button>
              </div>
              {cited.has(node.doc_id)
                ? <p className="muted">Cited by the last answer</p>
                : onPath.has(node.doc_id) && <p className="muted">The last answer followed a graph link from this paper</p>}
              <div className="row">
                <button className="primary small" onClick={() => openSource(node.doc_id)}>Open PDF</button>
                <button className="link" onClick={() => setMember(node.doc_id, false)}>Remove from group</button>
              </div>
              <h4>Linked papers ({links.length})</h4>
              {links.length === 0 && <p className="muted">No linked papers in this graph.</p>}
              <table className="links">
                <thead><tr><th>Paper</th><th className="num">Weight</th></tr></thead>
                <tbody>
                  {links.map((l) => (
                    <tr key={l.id}>
                      <td><button className="link" title="Select this paper" onClick={() => setNodeId(l.id)}>{l.name}</button></td>
                      <td className="num">{l.weight.toFixed(2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </aside>
          )}
        </div>
        <p className="muted">{graph.nodes.length} papers, {graph.edges.length} links. Click a paper to see its links, double-click to open its PDF.</p>
      </section>
      </>)}
    </>
  );
}
