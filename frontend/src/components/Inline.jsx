import { useState } from "react";

// In-page replacements for window.prompt / window.confirm, shown right where the action was clicked.
// The parent decides when to close them: it unmounts the control after a successful save or confirm,
// and keeps it open (showing its own error) when the call fails.

// Text field with Save and Cancel. Enter saves, Escape cancels. Blank input can't be saved.
export function InlineInput({ initial = "", label, placeholder, saveLabel = "Save", onSave, onCancel }) {
  const [value, setValue] = useState(initial);
  const [busy, setBusy] = useState(false);
  const canSave = !busy && value.trim().length > 0;

  async function save() {
    if (!canSave) return;
    setBusy(true);
    try { await onSave(value.trim()); } finally { setBusy(false); }
  }

  function onKeyDown(e) {
    if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); save(); }
    if (e.key === "Escape") onCancel();
  }

  return (
    <span className="inline-control">
      <input type="text" autoFocus aria-label={label} placeholder={placeholder} value={value}
             onChange={(e) => setValue(e.target.value)} onKeyDown={onKeyDown} />
      <button className="primary small" disabled={!canSave} onClick={save}>{saveLabel}</button>
      <button className="link" onClick={onCancel}>Cancel</button>
    </span>
  );
}

// A question with a confirm button and Cancel, for actions that can't be undone.
export function InlineConfirm({ message, confirmLabel, onConfirm, onCancel }) {
  const [busy, setBusy] = useState(false);

  async function confirm() {
    setBusy(true);
    try { await onConfirm(); } finally { setBusy(false); }
  }

  return (
    <span className="inline-control" role="group" aria-label={message}>
      <span className="muted">{message}</span>
      <button className="danger small" disabled={busy} onClick={confirm}>{confirmLabel}</button>
      <button className="link" onClick={onCancel}>Cancel</button>
    </span>
  );
}
