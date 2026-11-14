import { render, screen, waitFor, fireEvent, within } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { useState } from "react";

vi.mock("../supabase", () => ({
  supabase: { auth: { getSession: async () => ({ data: { session: { access_token: "t" } } }) } },
}));
vi.mock("./GraphView.jsx", () => ({
  default: ({ nodes, edges, highlightNodes = [], selectedId = null, onSelect, onOpen }) => (
    <div data-testid="graph">
      {nodes.length} nodes {edges.length} edges
      <span data-testid="highlighted">{highlightNodes.join(",")}</span>
      <span data-testid="selected">{selectedId || ""}</span>
      {nodes.map((n) => (
        <button key={n.doc_id} onClick={() => onSelect && onSelect(n.doc_id)}
                onDoubleClick={() => onOpen && onOpen(n.doc_id)}>node {n.name}</button>
      ))}
    </div>
  ),
}));
vi.mock("../api", () => ({
  api: {
    documents: vi.fn(), upload: vi.fn(), retry: vi.fn(), remove: vi.fn(), sourceUrl: vi.fn(),
    groups: vi.fn(), createGroup: vi.fn(), renameGroup: vi.fn(), deleteGroup: vi.fn(),
    addToGroup: vi.fn(), removeFromGroup: vi.fn(), groupGraph: vi.fn(),
    query: vi.fn(), benchmark: vi.fn(),
  },
}));

import { api } from "../api";
import Workspace from "./Workspace.jsx";
import Benchmarks from "./Benchmarks.jsx";
import GraphExplorer from "./GraphExplorer.jsx";
import Answer from "./Answer.jsx";

const DOCS = [
  { id: "1", name: "ready.pdf", status: "ready" },
  { id: "2", name: "bad.pdf", status: "failed", error: "The document is empty, has unreadable text, or is image-only." },
  { id: "3", name: "other.pdf", status: "ready" },
];
const G1 = { id: "g1", name: "Group 1", document_ids: ["1"] };
const EMPTY = { id: "g2", name: "AI research", document_ids: ["2"] };

beforeEach(() => {
  vi.clearAllMocks();
  api.documents.mockResolvedValue(DOCS);
  api.groupGraph.mockResolvedValue({ nodes: [], edges: [] });
});

const NO_QA = { question: "", asked: "", groupId: null, busy: false, error: "", result: null };

// Hosts the group and question state like App.jsx does, so components see the records the API returns.
function WithGroups({ initial, children }) {
  const [groups, setGroups] = useState(initial);
  const [activeId, setActiveGroupId] = useState(initial[0].id);
  const [qa, setQa] = useState(NO_QA);
  const activeGroup = groups.find((g) => g.id === activeId) || groups[0];
  const refreshGroups = () => api.groups().then(setGroups);
  return children({ groups, setGroups, activeGroup, setActiveGroupId, refreshGroups, qa, setQa });
}

function renderWorkspace(groups) {
  return render(
    <WithGroups initial={groups}>
      {(p) => <Workspace docs={DOCS} setDocs={vi.fn()} {...p} />}
    </WithGroups>,
  );
}

function renderExplorer(groups, lastAnswer = null) {
  return render(
    <WithGroups initial={groups}>
      {({ qa: _qa, setQa: _setQa, ...p }) => <GraphExplorer docs={DOCS} setDocs={vi.fn()} lastAnswer={lastAnswer} {...p} />}
    </WithGroups>,
  );
}

describe("Workspace", () => {
  it("lists library papers with states and errors, offering Retry only for failed ones", async () => {
    renderWorkspace([G1]);
    expect(await screen.findByText("ready.pdf")).toBeTruthy();
    expect(screen.getByText(/image-only/)).toBeTruthy();
    expect(screen.getAllByText("Retry").length).toBe(1);
    expect(screen.getAllByText("Delete").length).toBe(3);
  });

  it("deletes a paper only after its row's confirmation, then reloads library and groups", async () => {
    api.remove.mockResolvedValue(null);
    api.groups.mockResolvedValue([G1]);
    renderWorkspace([G1]);
    fireEvent.click(screen.getAllByText("Delete")[1]);
    expect(screen.getByText("Delete from your library and every group?")).toBeTruthy();
    fireEvent.click(screen.getByText("Cancel"));
    expect(api.remove).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByText("Delete")[1]);
    fireEvent.click(screen.getAllByText("Delete").find((b) => b.className.includes("danger")));
    await waitFor(() => expect(api.remove).toHaveBeenCalledWith("2"));
    await waitFor(() => expect(api.groups).toHaveBeenCalled());
  });

  it("offers to replace a duplicate upload in the page and re-uploads with override", async () => {
    const file = new File(["%PDF-1.7"], "ready.pdf", { type: "application/pdf" });
    api.upload.mockRejectedValueOnce(Object.assign(new Error("Duplicate"), { status: 409 })).mockResolvedValueOnce({});
    const { container } = renderWorkspace([G1]);
    fireEvent.change(container.querySelector("input[type=file]"), { target: { files: [file] } });
    expect(await screen.findByText(/"ready.pdf" is already in your library/)).toBeTruthy();
    fireEvent.click(screen.getByText("Replace"));
    await waitFor(() => expect(api.upload).toHaveBeenLastCalledWith(file, true));
    await waitFor(() => expect(screen.queryByText(/is already in your library/)).toBeNull());
  });

  it("uploads several picked files in order, then queues duplicates and lists failures by file", async () => {
    const pdf = (name) => new File(["%PDF-1.7"], name, { type: "application/pdf" });
    const [a, b, c, d] = ["a.pdf", "b.pdf", "c.pdf", "d.pdf"].map(pdf);
    api.upload
      .mockResolvedValueOnce({})                                                           // a: new
      .mockRejectedValueOnce(Object.assign(new Error("Duplicate"), { status: 409 }))       // b: duplicate
      .mockRejectedValueOnce(Object.assign(new Error("Only PDF files can be uploaded"), { status: 415 })) // c
      .mockRejectedValueOnce(Object.assign(new Error("Duplicate"), { status: 409 }))       // d: duplicate
      .mockResolvedValueOnce({});                                                          // b replaced
    const { container } = renderWorkspace([G1]);
    const input = container.querySelector("input[type=file]");
    expect(input.multiple).toBe(true);
    fireEvent.change(input, { target: { files: [a, b, c, d] } });

    expect(await screen.findByText(/"b.pdf" is already in your library.*\(2 duplicates left\)/)).toBeTruthy();
    expect(api.upload.mock.calls.map(([file]) => file.name)).toEqual(["a.pdf", "b.pdf", "c.pdf", "d.pdf"]);
    expect(screen.getByText("c.pdf: Only PDF files can be uploaded")).toBeTruthy();

    fireEvent.click(screen.getByText("Replace"));
    await waitFor(() => expect(api.upload).toHaveBeenLastCalledWith(b, true));
    expect(await screen.findByText(/"d.pdf" is already in your library/)).toBeTruthy();
    expect(screen.queryByText("Skip all")).toBeNull();
    fireEvent.click(screen.getByText("Cancel"));
    expect(screen.queryByText(/is already in your library/)).toBeNull();
    expect(api.upload).toHaveBeenCalledTimes(5);
  });

  it("asks over the active group and renders answer, sources and graph path", async () => {
    api.query.mockResolvedValue({
      answer: "Metformin treats type 2 diabetes.", support: "partial", no_context: false,
      sources: [{ chunk_id: "c1", doc_id: "1", doc_name: "ready.pdf", page: 2, origin: "vector", snippet: "text" }],
      graph: { nodes: [{ doc_id: "1", name: "ready.pdf" }], edges: [], paths: [{ nodes: ["1"], rels: [] }] },
    });
    renderWorkspace([G1]);
    expect(screen.getByText("1 ready paper(s) in this group")).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText(/Ask about/), { target: { value: "What does metformin treat?" } });
    fireEvent.click(screen.getByText("Ask"));
    expect(await screen.findByText("Metformin treats type 2 diabetes.")).toBeTruthy();
    expect(screen.getByText("Open PDF at page 2")).toBeTruthy();
    expect(screen.getByText(/Partial support/)).toBeTruthy();
    expect(screen.getByTestId("graph").textContent).toContain("1 nodes");
    expect(api.query).toHaveBeenCalledWith("What does metformin treat?", "g1");
  });

  it("keeps the question and answer when the tab is left and reopened", async () => {
    api.query.mockResolvedValue({
      answer: "Metformin treats type 2 diabetes.", support: "full", no_context: false, sources: [],
      graph: { nodes: [], edges: [], paths: [] },
    });
    // Unmounting Workspace and mounting it again is what switching tabs does in App.jsx
    function Tabs() {
      const [open, setOpen] = useState(true);
      return (
        <WithGroups initial={[G1]}>
          {(p) => (<>
            <button onClick={() => setOpen((o) => !o)}>switch tab</button>
            {open && <Workspace docs={DOCS} setDocs={vi.fn()} {...p} />}
          </>)}
        </WithGroups>
      );
    }
    render(<Tabs />);
    fireEvent.change(screen.getByPlaceholderText(/Ask about/), { target: { value: "What does metformin treat?" } });
    fireEvent.click(screen.getByText("Ask"));
    expect(await screen.findByText("Metformin treats type 2 diabetes.")).toBeTruthy();
    fireEvent.click(screen.getByText("switch tab"));
    expect(screen.queryByText("Metformin treats type 2 diabetes.")).toBeNull();
    fireEvent.click(screen.getByText("switch tab"));
    expect(screen.getByText("Metformin treats type 2 diabetes.")).toBeTruthy();
    expect(screen.getByText("What does metformin treat?", { selector: "p.asked" })).toBeTruthy();
  });

  it("opens a library paper's PDF from its name", async () => {
    const tab = { document: { title: "", body: {} }, location: { href: "" } };
    vi.spyOn(window, "open").mockReturnValue(tab);
    api.sourceUrl.mockResolvedValue({ url: "https://storage/ready.pdf", expires_in: 300 });
    renderWorkspace([G1]);
    fireEvent.click(await screen.findByText("ready.pdf"));
    await waitFor(() => expect(tab.location.href).toBe("https://storage/ready.pdf"));
    expect(api.sourceUrl).toHaveBeenCalledWith("1");
  });

  it("disables Ask until the active group has a ready paper", async () => {
    renderWorkspace([EMPTY, G1]);
    fireEvent.change(screen.getByPlaceholderText(/Ask about/), { target: { value: "long enough question" } });
    expect(screen.getByText("Ask").disabled).toBe(true);
    expect(screen.getByText(/Add ready papers to it in the Graph Explorer/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Ask over group"), { target: { value: "g1" } });
    expect(screen.getByText("Ask").disabled).toBe(false);
  });
});

describe("GraphExplorer load errors", () => {
  it("keeps a failed library load visible after + New group and Cancel", async () => {
    api.documents.mockRejectedValue(new Error("NetworkError when attempting to fetch resource."));
    renderExplorer([G1]);
    expect(await screen.findByText(/Could not load your library/)).toBeTruthy();
    fireEvent.click(screen.getByText("+ New group"));
    fireEvent.click(screen.getByText("Cancel"));
    expect(screen.getByText(/Could not load your library/)).toBeTruthy();
  });

  it("keeps a failed graph load visible after + New group and Cancel", async () => {
    api.groupGraph.mockRejectedValue(new Error("NetworkError when attempting to fetch resource."));
    renderExplorer([G1]);
    expect(await screen.findByText(/Could not load the graph/)).toBeTruthy();
    fireEvent.click(screen.getByText("+ New group"));
    fireEvent.click(screen.getByText("Cancel"));
    expect(screen.getByText(/Could not load the graph/)).toBeTruthy();
  });
});

describe("Workspace prompt box", () => {
  it("starts one line tall", () => {
    renderWorkspace([G1]);
    expect(screen.getByPlaceholderText(/Ask about the papers/).getAttribute("rows")).toBe("1");
  });

  it("right-aligns the State column", () => {
    renderWorkspace([G1]);
    expect(screen.getByText("State").className).toContain("state");
  });
});

describe("GraphExplorer", () => {
  it("creates a group in place and makes it active", async () => {
    api.createGroup.mockResolvedValue({ id: "g3", name: "Medical research", document_ids: [] });
    renderExplorer([G1]);
    fireEvent.click(screen.getByText("+ New group"));
    const field = screen.getByLabelText("New group name");
    expect(screen.getByText("Create").disabled).toBe(true);
    fireEvent.change(field, { target: { value: "  Medical research " } });
    fireEvent.keyDown(field, { key: "Enter" });
    expect(await screen.findByText('Papers in "Medical research"')).toBeTruthy();
    expect(api.createGroup).toHaveBeenCalledWith("Medical research");
    expect(screen.queryByLabelText("New group name")).toBeNull();
  });

  it("keeps the field open and shows the error when the name is taken", async () => {
    api.createGroup.mockRejectedValue(new Error("You already have a group with that name"));
    renderExplorer([G1]);
    fireEvent.click(screen.getByText("+ New group"));
    fireEvent.change(screen.getByLabelText("New group name"), { target: { value: "Group 1" } });
    fireEvent.click(screen.getByText("Create"));
    expect(await screen.findByText("You already have a group with that name")).toBeTruthy();
    expect(screen.getByLabelText("New group name")).toBeTruthy();
    fireEvent.keyDown(screen.getByLabelText("New group name"), { key: "Escape" });
    expect(screen.queryByLabelText("New group name")).toBeNull();
  });

  it("renames the group whose rename button was clicked, not the active one", async () => {
    api.renameGroup.mockResolvedValue({ ...EMPTY, name: "AI papers" });
    renderExplorer([G1, EMPTY]);
    fireEvent.click(screen.getByLabelText("Rename AI research"));
    const field = screen.getByLabelText("New name for AI research");
    expect(field.value).toBe("AI research");
    fireEvent.change(field, { target: { value: "AI papers" } });
    fireEvent.click(screen.getByText("Save"));
    expect(await screen.findByText("AI papers")).toBeTruthy();
    expect(api.renameGroup).toHaveBeenCalledWith("g2", "AI papers");
    expect(screen.getByText('Papers in "Group 1"')).toBeTruthy();
  });

  it("selecting a group shows its papers and loads its graph", async () => {
    renderExplorer([G1, EMPTY]);
    await waitFor(() => expect(api.groupGraph).toHaveBeenLastCalledWith("g1", ""));
    fireEvent.click(screen.getByText("AI research"));
    expect(screen.getByText('Papers in "AI research"')).toBeTruthy();
    expect(screen.getByLabelText("bad.pdf in this group").checked).toBe(true);
    expect(screen.getByLabelText("ready.pdf in this group").checked).toBe(false);
    await waitFor(() => expect(api.groupGraph).toHaveBeenLastCalledWith("g2", ""));
  });

  it("adds and removes papers, with the checkbox following the returned group", async () => {
    api.addToGroup.mockResolvedValue({ ...G1, document_ids: ["1", "3"] });
    api.removeFromGroup.mockResolvedValue({ ...G1, document_ids: ["3"] });
    renderExplorer([G1]);
    const other = screen.getByLabelText("other.pdf in this group");
    const ready = screen.getByLabelText("ready.pdf in this group");
    expect(other.checked).toBe(false);
    expect(ready.checked).toBe(true);
    fireEvent.click(other);
    await waitFor(() => expect(other.checked).toBe(true));
    expect(api.addToGroup).toHaveBeenCalledWith("g1", "3");
    fireEvent.click(ready);
    await waitFor(() => expect(ready.checked).toBe(false));
    expect(api.removeFromGroup).toHaveBeenCalledWith("g1", "1");
    // Membership changes reload the group's graph
    await waitFor(() => expect(api.groupGraph).toHaveBeenCalledTimes(3));
  });

  it("renders the group graph counts, searches it, and inspects a paper's links", async () => {
    api.groupGraph.mockResolvedValue({
      nodes: [{ doc_id: "1", name: "ready.pdf" }, { doc_id: "3", name: "other.pdf" }],
      edges: [{ source: "1", target: "3", weight: 0.8123 }],
    });
    renderExplorer([{ ...G1, document_ids: ["1", "3"] }]);
    expect(await screen.findByText(/2 papers, 1 links/)).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText("Search papers"), { target: { value: "ready" } });
    fireEvent.click(screen.getByText("Apply"));
    await waitFor(() => expect(api.groupGraph).toHaveBeenLastCalledWith("g1", "ready"));
    fireEvent.click(screen.getByText("node ready.pdf"));
    const panel = await screen.findByLabelText("Details for ready.pdf");
    expect(panel.textContent).toContain("Linked papers (1)");
    expect(panel.textContent).toContain("0.81");
    expect(screen.getByText("Remove from group")).toBeTruthy();
    expect(screen.getByTestId("selected").textContent).toBe("1");
    // Clicking a linked paper in the panel selects it
    fireEvent.click(within(panel).getByText("other.pdf"));
    expect(await screen.findByLabelText("Details for other.pdf")).toBeTruthy();
    expect(screen.getByTestId("selected").textContent).toBe("3");
    fireEvent.click(screen.getByLabelText("Close paper details"));
    expect(screen.queryByLabelText("Details for other.pdf")).toBeNull();
  });

  it("opens a paper's PDF from its panel and on double-click", async () => {
    const tab = { document: { title: "", body: {} }, location: { href: "" } };
    vi.spyOn(window, "open").mockReturnValue(tab);
    api.sourceUrl.mockResolvedValue({ url: "https://storage/x.pdf", expires_in: 300 });
    api.groupGraph.mockResolvedValue({ nodes: [{ doc_id: "1", name: "ready.pdf" }], edges: [] });
    renderExplorer([G1]);
    fireEvent.doubleClick(await screen.findByText("node ready.pdf"));
    await waitFor(() => expect(tab.location.href).toBe("https://storage/x.pdf"));
    fireEvent.click(screen.getByText("node ready.pdf"));
    const panel = await screen.findByLabelText("Details for ready.pdf");
    fireEvent.click(within(panel).getByText("Open PDF"));
    await waitFor(() => expect(api.sourceUrl).toHaveBeenCalledTimes(2));
    expect(api.sourceUrl).toHaveBeenCalledWith("1");
  });

  it("highlights the papers the last answer cited, only in the group it was asked over", async () => {
    api.groupGraph.mockResolvedValue({
      nodes: [{ doc_id: "1", name: "ready.pdf" }, { doc_id: "3", name: "other.pdf" }], edges: [],
    });
    const answer = {
      asked: "What does metformin treat?", groupId: "g1",
      result: { sources: [{ doc_id: "1" }], graph: { nodes: [], edges: [], paths: [] } },
    };
    const { unmount } = renderExplorer([G1], answer);
    await screen.findByText("node ready.pdf");
    expect(screen.getByTestId("highlighted").textContent).toBe("1");
    expect(screen.getByText(/1 paper\(s\) cited by the last answer/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText(/Highlight last answer's papers/));
    expect(screen.getByTestId("highlighted").textContent).toBe("");
    unmount();

    renderExplorer([G1], { ...answer, groupId: "other-group" });
    await screen.findByText("node ready.pdf");
    expect(screen.getByTestId("highlighted").textContent).toBe("");
  });

  it("deletes a group only after the in-place confirmation, then reloads groups", async () => {
    api.groups.mockResolvedValue([{ id: "g9", name: "Group 1", document_ids: [] }]);
    renderExplorer([EMPTY]);
    fireEvent.click(screen.getByLabelText("Delete AI research"));
    expect(screen.getByText(/Its papers stay in your library/)).toBeTruthy();
    fireEvent.click(screen.getByText("Cancel"));
    expect(api.deleteGroup).not.toHaveBeenCalled();
    fireEvent.click(screen.getByLabelText("Delete AI research"));
    fireEvent.click(screen.getByText("Delete"));
    await waitFor(() => expect(api.deleteGroup).toHaveBeenCalledWith("g2"));
    expect(await screen.findByText('Papers in "Group 1"')).toBeTruthy();
  });
});

describe("Answer", () => {
  it("shows the no-context message", () => {
    render(<Answer result={{ answer: "No usable context", support: "none", no_context: true, sources: [], graph: { nodes: [], edges: [], paths: [] } }} />);
    expect(screen.getByText(/No supporting evidence/)).toBeTruthy();
  });
});

describe("Benchmarks", () => {
  it("runs both pipelines side by side over the active group", async () => {
    const mk = (mode, n) => ({ mode, answer: `${mode} answer`, support: "full", no_context: false, latency_ms: 12, sources: [],
      graph: { nodes: Array.from({ length: n }, (_, i) => ({ doc_id: `${i}`, name: `p${i}` })), edges: [], paths: [] } });
    api.benchmark.mockResolvedValue({ standard: mk("standard", 0), graph: mk("graph", 2) });
    render(<Benchmarks docs={DOCS} activeGroup={G1} />);
    expect(screen.getByText(/1 ready paper\(s\) in group "Group 1"/)).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText(/one question/), { target: { value: "compare these" } });
    fireEvent.click(screen.getByText("Compare"));
    expect(await screen.findByText("standard answer")).toBeTruthy();
    expect(screen.getByText("graph answer")).toBeTruthy();
    expect(screen.getAllByText("12 ms").length).toBe(2);
    expect(api.benchmark).toHaveBeenCalledWith("compare these", "g1");
  });

  it("is disabled when the active group has no ready paper", () => {
    render(<Benchmarks docs={DOCS} activeGroup={EMPTY} />);
    fireEvent.change(screen.getByPlaceholderText(/one question/), { target: { value: "compare these" } });
    expect(screen.getByText("Compare").disabled).toBe(true);
  });
});
