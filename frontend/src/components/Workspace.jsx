import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api } from "../api";
import Answer, { openSource } from "./Answer.jsx";
import { InlineConfirm } from "./Inline.jsx";

// A modal confirmation stays outside table layout, even for long paper names.
function DeletePaperDialog({ doc, onConfirm, onCancel }) {
  const dialogRef = useRef(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const dialog = dialogRef.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);

  async function confirm() {
    setBusy(true);
    try { await onConfirm(); } finally { setBusy(false); }
  }

  return (
    <dialog ref={dialogRef} className="delete-dialog" aria-labelledby="delete-title"
            onCancel={(e) => { e.preventDefault(); if (!busy) onCancel(); }}>
      <h2 id="delete-title">Delete paper?</h2>
      <p>Delete "{doc.name}" from your library and every group?</p>
      <div className="row">
        <button className="link" autoFocus disabled={busy} onClick={onCancel}>Cancel</button>
        <button className="danger small" disabled={busy} onClick={confirm}>{busy ? "Deleting..." : "Delete"}</button>
      </div>
    </dialog>
  );
}

/**
 * Workspace tab: upload PDFs to the library and ask questions over the active group.
 *
 * Layout (top to bottom, fills the window height - see ".workspace" in styles.css):
 *   1. Upload bar      - fixed height, file picker plus any upload message
 *   2. Library pane    - the ONLY part that grows and scrolls, so a long paper list never
 *                        pushes the prompt box off screen
 *   3. Answer pane     - appears only after the user asks something (answer, sources, graph path)
 *   4. Prompt bar      - pinned to the bottom: group picker, textbox, and the Ask button on the right
 *
 * Props (all state is owned by App.jsx so the other tabs can share it):
 *   docs             - the user's library (document records from the API)
 *   setDocs          - updates that list
 *   groups           - the user's groups
 *   activeGroup      - the group questions are asked over
 *   setActiveGroupId - switches the active group
 *   refreshGroups    - re-fetches groups (deleting a paper removes it from every group)
 *   qa, setQa        - the prompt text and the last question's answer: { question, asked, groupId, busy,
 *                      error, result }. Held by App so the answer survives a tab switch, and so the
 *                      Graph Explorer can highlight the papers it cited
 */
export default function Workspace({ docs, setDocs, groups, activeGroup, setActiveGroupId, refreshGroups, qa, setQa }) {
  const fileRef = useRef(null);            // hidden handle on the file input (kept for future use)
  const promptRef = useRef(null);          // the prompt textarea, resized to fit its text
  const [msg, setMsg] = useState("");          // upload / list error shown in the upload bar
  const { question, busy, result, error: qError } = qa;
  const setQuestion = (text) => setQa((s) => ({ ...s, question: text }));
  const [duplicates, setDuplicates] = useState([]); // files the server already has, each waiting for "Replace" or "Cancel"
  const [uploading, setUploading] = useState("");   // progress line while a batch of files is uploading
  const [deletingId, setDeletingId] = useState(null);
  const deletingDoc = docs.find((d) => d.id === deletingId);

  // Re-fetch the library from the backend and store it in App's state.
  // Any failure is shown in the upload bar instead of crashing the page.
  const refresh = () => api.documents().then(setDocs).catch((e) => setMsg(e.message));

  // Grow the prompt box with its text: one line when empty, taller as the question wraps or gains
  // line breaks. CSS max-height caps it, and past that the box scrolls. Height is reset to 'auto'
  // first so it can also shrink when text is deleted.
  useLayoutEffect(() => {
    const el = promptRef.current;
    if (!el) return;
    el.style.height = "auto";
    if (el.scrollHeight > 0) el.style.height = `${el.scrollHeight}px`;
  }, [question]);

  // Load the list once when the tab first opens.
  useEffect(() => { refresh(); }, []);

  // While any paper is still 'processing', poll every 3 seconds so its state flips to
  // 'ready' or 'failed' without the user reloading. The timer is cleared as soon as nothing
  // is processing (or when the component unmounts), so we never poll for no reason.
  useEffect(() => {
    if (!docs.some((d) => d.status === "processing")) return;
    const t = setInterval(refresh, 3000);
    return () => clearInterval(t);
  }, [docs]);

  // Handle the user choosing one or more PDFs. Files upload one at a time, in the order picked;
  // each upload returns as soon as the file is stored, and indexing runs on the server, so this
  // is quick. The list refreshes after each file so rows appear as they land. A 409 (same file
  // hash already stored) queues the file so the upload bar can offer to replace it; replacing
  // re-uploads with the override flag so the old index is rebuilt. Other errors are listed per file.
  async function upload(e) {
    const files = Array.from(e.target.files);
    e.target.value = ""; // reset the input so choosing the same files again still fires onChange
    if (files.length === 0) return;
    setMsg(""); setDuplicates([]);
    const found = [];
    const errors = [];
    for (const [i, file] of files.entries()) {
      setUploading(files.length > 1 ? `Uploading ${i + 1} of ${files.length}: ${file.name}` : `Uploading ${file.name}`);
      try { await api.upload(file); refresh(); }
      catch (err) {
        if (err.status === 409) found.push(file);
        else errors.push(files.length > 1 ? `${file.name}: ${err.message}` : err.message);
      }
    }
    setUploading("");
    setDuplicates(found);
    setMsg(errors.join("\n"));
  }

  // Answer the first queued duplicate; the next one (if any) is shown after it.
  const nextDuplicate = () => setDuplicates((list) => list.slice(1));

  async function replaceDuplicate() {
    const file = duplicates[0];
    try { await api.upload(file, true); refresh(); }
    catch (e) { setMsg((m) => [m, `${file.name}: ${e.message}`].filter(Boolean).join("\n")); }
    nextDuplicate();
  }

  // Delete a paper from the library once the confirmation is accepted. The server
  // also drops it from every group, so groups are re-fetched too, otherwise the Graph Explorer
  // would still count it as a member.
  async function remove(d) {
    try { await api.remove(d.id); setDeletingId(null); await Promise.all([refresh(), refreshGroups()]); }
    catch (e) { setDeletingId(null); setMsg(e.message); }
  }

  // Send the question and the active group's id to the backend.
  // Clears the previous answer first so stale results never sit next to a new question. The state
  // lives in App, so switching tabs while waiting still delivers the answer.
  async function ask() {
    const asked = question.trim();
    const groupId = activeGroup.id;
    setQa((s) => ({ ...s, busy: true, error: "", result: null, asked, groupId }));
    try {
      const r = await api.query(asked, groupId);
      setQa((s) => ({ ...s, busy: false, result: r }));
    } catch (e) { setQa((s) => ({ ...s, busy: false, error: e.message })); }
  }

  // Keyboard shortcut for the prompt box: Enter sends the question, Shift+Enter inserts a
  // new line. isComposing is true while an IME (e.g. Japanese/Chinese input) is still choosing
  // characters, and Enter must not send in that case.
  function onPromptKeyDown(e) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();       // stop the textarea from inserting a line break
      if (canAsk) ask();
    }
  }

  // Only ready papers of the active group can be searched.
  const members = new Set(activeGroup?.document_ids || []);
  const readyCount = docs.filter((d) => d.status === "ready" && members.has(d.id)).length;

  // The Ask button and the Enter shortcut share this one rule: not already working, a
  // question of at least 3 characters, and at least one ready paper in the active group.
  const canAsk = !busy && question.trim().length >= 3 && readyCount > 0;

  // Small helper line under the prompt. When Ask is disabled because the group has nothing
  // searchable we say why, instead of leaving the user with a silently greyed-out button.
  const hint = readyCount === 0
    ? "This group has no ready papers. Add ready papers to it in the Graph Explorer."
    : `${readyCount} ready paper(s) in this group`;

  // The answer pane is shown while waiting, on success, and on error.
  const showAnswerPane = busy || result || qError;

  return (
    <div className="workspace">
      {/* 1. Upload bar: fixed height at the top */}
      <section className="card upload-bar">
        <h2>Library</h2>
        <input ref={fileRef} type="file" accept="application/pdf" multiple disabled={Boolean(uploading)} onChange={upload} />
        {uploading && <div className="muted" style={{ marginTop: 6 }}>{uploading}</div>}
        {duplicates.length > 0 && (
          <div className="row" style={{ marginTop: 8 }}>
            {/* key remounts the control for each file, so its busy state never carries over */}
            <InlineConfirm key={`${duplicates.length}-${duplicates[0].name}`}
                           message={`"${duplicates[0].name}" is already in your library. Replace it and re-index?`
                             + (duplicates.length > 1 ? ` (${duplicates.length} duplicates left)` : "")}
                           confirmLabel="Replace" onConfirm={replaceDuplicate} onCancel={nextDuplicate} />
            {duplicates.length > 1 && <button className="link" onClick={() => setDuplicates([])}>Skip all</button>}
          </div>
        )}
        {msg && <div className="err" style={{ whiteSpace: "pre-line" }}>{msg}</div>}
      </section>

      {/* 2. Library pane: takes the leftover height and scrolls on its own */}
      <section className="card pane docs-pane">
        <div className="scroll">
          <table>
            <thead><tr><th>Name</th><th className="state">State</th><th></th></tr></thead>
            <tbody>
              {docs.map((d) => (
                <tr key={d.id}>
                  <td><button className="link doc-link" title="Open PDF" onClick={() => openSource(d.id)}>{d.name}</button></td>
                  <td className="state">
                    <span className={`badge ${d.status}`}>{d.status}</span>
                    {d.status === "processing" && <div className="muted">{d.stage}</div>}
                    {d.status === "failed" && <div className="err">{d.error}</div>}
                  </td>
                  <td>
                    {d.status === "failed" && <button className="link" onClick={() => api.retry(d.id).then(refresh)}>Retry</button>}
                    <button className="link" onClick={() => setDeletingId(d.id)}>Delete</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {docs.length === 0 && <p className="muted">Your library is empty. Upload PDFs above.</p>}
        </div>
      </section>

      {deletingDoc && (
        <DeletePaperDialog key={deletingDoc.id} doc={deletingDoc}
                           onConfirm={() => remove(deletingDoc)} onCancel={() => setDeletingId(null)} />
      )}

      {/* 3. Answer pane: only present once a question has been asked; scrolls on its own */}
      {showAnswerPane && (
        <section className="card pane answer-pane">
          <h2>Answer</h2>
          <div className="scroll">
            {qa.asked && <p className="asked"><span className="muted">Q:</span> {qa.asked}</p>}
            {busy && <div className="muted">Retrieving context and generating an answer...</div>}
            {qError && <div className="err">{qError}</div>}
            {result && <Answer result={result} />}
          </div>
        </section>
      )}

      {/* 4. Prompt bar: pinned to the bottom, Ask button on the right of the textbox */}
      <section className="card prompt-bar">
        <div className="row prompt-group">
          <label className="muted" htmlFor="ask-group">Ask over group</label>
          <select id="ask-group" value={activeGroup?.id || ""} onChange={(e) => setActiveGroupId(e.target.value)}>
            {groups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
          </select>
        </div>
        <div className="prompt-row">
          <textarea
            ref={promptRef}
            rows={1}
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={onPromptKeyDown}
            placeholder="Ask about the papers in this group (Enter to send, Shift+Enter for a new line)"
          />
          <button className="primary ask-btn" disabled={!canAsk} onClick={ask}>
            {busy ? "Working..." : "Ask"}
          </button>
        </div>
        <div className="muted prompt-hint">{hint}</div>
      </section>
    </div>
  );
}
