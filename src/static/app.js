const state = {
  query: "",
  category: "",
  tag: "",
  selectedPath: null,
  currentNote: null,
  mode: "view", // "view" | "create" | "edit"
};

const els = {
  searchInput: document.getElementById("search-input"),
  clearFiltersBtn: document.getElementById("clear-filters-btn"),
  newNoteBtn: document.getElementById("new-note-btn"),
  reindexBtn: document.getElementById("reindex-btn"),
  banner: document.getElementById("status-banner"),
  paraList: document.getElementById("para-list"),
  tagCloud: document.getElementById("tag-cloud"),
  notesCountLabel: document.getElementById("notes-count-label"),
  notesList: document.getElementById("notes-list"),
  emptyState: document.getElementById("empty-state"),
  noteView: document.getElementById("note-view"),
  viewTitle: document.getElementById("view-title"),
  viewMetaBadges: document.getElementById("view-meta-badges"),
  viewMetaLine: document.getElementById("view-meta-line"),
  viewBody: document.getElementById("view-body"),
  editNoteBtn: document.getElementById("edit-note-btn"),
  noteForm: document.getElementById("note-form"),
  formHeading: document.getElementById("form-heading"),
  cancelEditBtn: document.getElementById("cancel-edit-btn"),
  fieldTitle: document.getElementById("field-title"),
  fieldType: document.getElementById("field-type"),
  fieldStatus: document.getElementById("field-status"),
  fieldTags: document.getElementById("field-tags"),
  fieldSource: document.getElementById("field-source"),
  fieldBody: document.getElementById("field-body"),
  backlinksList: document.getElementById("backlinks-list"),
};

const NEW_NOTE_TEMPLATE = `## Короткий зміст

Стислий опис теми.

## Основні тези

- Теза 1.

## Пов'язані нотатки

- [[Карта знань АСКС]]
`;

function showBanner(message, kind = "ok") {
  els.banner.textContent = message;
  els.banner.className = `banner ${kind}`;
}

function clearBanner() {
  els.banner.textContent = "";
  els.banner.className = "banner hidden";
}

async function apiFetch(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error || `HTTP ${response.status}`);
  }
  return data;
}

function renderCategories(categories) {
  els.paraList.innerHTML = "";
  const totalCount = categories.reduce((acc, item) => acc + item.count, 0);

  const allLi = document.createElement("li");
  const allBtn = document.createElement("button");
  allBtn.type = "button";
  allBtn.className = `para-item ${state.category === "" ? "active" : ""}`;
  allBtn.innerHTML = `<span>Усі категорії</span><span class="para-count">${totalCount}</span>`;
  allBtn.addEventListener("click", () => {
    state.category = "";
    loadOverviewAndNotes();
  });
  allLi.appendChild(allBtn);
  els.paraList.appendChild(allLi);

  for (const cat of categories) {
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `para-item ${state.category === cat.name ? "active" : ""}`;
    const nameSpan = document.createElement("span");
    nameSpan.textContent = cat.name;
    const countSpan = document.createElement("span");
    countSpan.className = "para-count";
    countSpan.textContent = String(cat.count);
    btn.append(nameSpan, countSpan);
    btn.addEventListener("click", () => {
      state.category = state.category === cat.name ? "" : cat.name;
      loadOverviewAndNotes();
    });
    li.appendChild(btn);
    els.paraList.appendChild(li);
  }
}

function renderTagCloud(tags) {
  els.tagCloud.innerHTML = "";
  if (!tags.length) {
    const empty = document.createElement("span");
    empty.className = "muted";
    empty.textContent = "Тегів ще немає";
    els.tagCloud.appendChild(empty);
    return;
  }
  for (const item of tags) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `tag-chip ${state.tag === item.tag ? "active" : ""}`;
    btn.textContent = `#${item.tag} (${item.count})`;
    btn.addEventListener("click", () => {
      state.tag = state.tag === item.tag ? "" : item.tag;
      loadOverviewAndNotes();
    });
    els.tagCloud.appendChild(btn);
  }
}

function renderNotesList(notes) {
  els.notesList.innerHTML = "";
  els.notesCountLabel.textContent = `Нотатки (${notes.length})`;

  if (!notes.length) {
    const msg = document.createElement("div");
    msg.className = "note-card muted";
    msg.textContent = "Нічого не знайдено";
    els.notesList.appendChild(msg);
    return;
  }

  for (const note of notes) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `note-card ${state.selectedPath === note.rel_path ? "active" : ""}`;

    const titleEl = document.createElement("div");
    titleEl.className = "note-card-title";
    titleEl.textContent = note.title;

    const metaEl = document.createElement("div");
    metaEl.className = "note-card-meta";
    metaEl.textContent = `${note.category} · ${note.status} · ${note.updated}`;

    const snippetEl = document.createElement("div");
    snippetEl.className = "note-card-snippet";
    snippetEl.textContent = note.snippet || "";

    btn.append(titleEl, metaEl, snippetEl);
    btn.addEventListener("click", () => openNote(note.rel_path));
    els.notesList.appendChild(btn);
  }
}

function renderBacklinks(note) {
  els.backlinksList.innerHTML = "";
  if (!note) {
    els.backlinksList.innerHTML = '<p class="muted">Оберіть нотатку, щоб побачити зворотні посилання.</p>';
    return;
  }
  if (!note.backlinks || !note.backlinks.length) {
    els.backlinksList.innerHTML = '<p class="muted">Зворотних посилань немає.</p>';
    return;
  }
  for (const link of note.backlinks) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "backlink-btn";
    const titleSpan = document.createElement("span");
    titleSpan.textContent = link.title;
    const catSpan = document.createElement("span");
    catSpan.className = "backlink-cat";
    catSpan.textContent = link.category;
    btn.append(titleSpan, catSpan);
    btn.addEventListener("click", () => openNote(link.rel_path));
    els.backlinksList.appendChild(btn);
  }
}

function setMode(mode) {
  state.mode = mode;
  els.emptyState.classList.add("hidden");
  els.noteView.classList.add("hidden");
  els.noteForm.classList.add("hidden");

  if (mode === "view") {
    if (state.currentNote) {
      els.noteView.classList.remove("hidden");
    } else {
      els.emptyState.classList.remove("hidden");
    }
  } else {
    els.noteForm.classList.remove("hidden");
  }
}

function renderNoteDetail(note) {
  state.currentNote = note;
  state.selectedPath = note.rel_path;

  els.viewTitle.textContent = note.title;
  els.viewMetaBadges.innerHTML = "";
  for (const badgeText of [note.category, `type: ${note.type}`, `status: ${note.status}`]) {
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = badgeText;
    els.viewMetaBadges.appendChild(badge);
  }
  for (const tag of note.tags || []) {
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = `#${tag}`;
    els.viewMetaBadges.appendChild(badge);
  }

  els.viewMetaLine.textContent = `Файл: ${note.rel_path} · Створено: ${note.created} · Оновлено: ${note.updated} · Джерело: ${note.source || "—"}`;
  els.viewBody.innerHTML = note.rendered_html || "";

  for (const linkEl of els.viewBody.querySelectorAll("a.wikilink")) {
    linkEl.addEventListener("click", (ev) => {
      ev.preventDefault();
      const targetRel = linkEl.getAttribute("data-rel-path");
      if (targetRel) {
        openNote(targetRel);
      }
    });
  }

  renderBacklinks(note);
  setMode("view");
}

async function openNote(relPath) {
  clearBanner();
  try {
    const data = await apiFetch(`/api/note?path=${encodeURIComponent(relPath)}`);
    renderNoteDetail(data.note);
    await loadNotes();
  } catch (err) {
    showBanner(err.message, "error");
  }
}

async function loadOverview() {
  const data = await apiFetch("/api/overview");
  renderCategories(data.categories);
  renderTagCloud(data.tags);
}

async function loadNotes() {
  const params = new URLSearchParams();
  if (state.query.trim()) params.set("q", state.query.trim());
  if (state.category) params.set("category", state.category);
  if (state.tag) params.set("tag", state.tag);
  const data = await apiFetch(`/api/notes?${params.toString()}`);
  renderNotesList(data.notes);
}

async function loadOverviewAndNotes() {
  try {
    await Promise.all([loadOverview(), loadNotes()]);
  } catch (err) {
    showBanner(err.message, "error");
  }
}

function openCreateForm() {
  clearBanner();
  els.formHeading.textContent = "Нова нотатка в notes/Inbox";
  els.fieldTitle.value = "";
  els.fieldType.value = "inbox";
  els.fieldStatus.value = "inbox";
  els.fieldTags.value = "";
  els.fieldSource.value = "власний конспект";
  els.fieldBody.value = NEW_NOTE_TEMPLATE;
  setMode("create");
  els.fieldTitle.focus();
}

function openEditForm() {
  if (!state.currentNote) return;
  clearBanner();
  const n = state.currentNote;
  els.formHeading.textContent = `Редагування: ${n.rel_path}`;
  els.fieldTitle.value = n.title;
  els.fieldType.value = n.type;
  els.fieldStatus.value = n.status;
  els.fieldTags.value = (n.tags || []).join(", ");
  els.fieldSource.value = n.source || "";
  els.fieldBody.value = n.body || "";
  setMode("edit");
  els.fieldBody.focus();
}

function parseTagsInput(raw) {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

els.noteForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  clearBanner();
  const payload = {
    title: els.fieldTitle.value.trim(),
    type: els.fieldType.value,
    status: els.fieldStatus.value,
    tags: parseTagsInput(els.fieldTags.value),
    source: els.fieldSource.value.trim(),
    body: els.fieldBody.value,
  };

  try {
    let data;
    if (state.mode === "create") {
      data = await apiFetch("/api/notes", {
        method: "POST",
        headers: { "Content-Type": "application/json; charset=utf-8" },
        body: JSON.stringify(payload),
      });
      showBanner(`Створено нотатку: ${data.note.rel_path}`, "ok");
    } else if (state.mode === "edit" && state.currentNote) {
      payload.rel_path = state.currentNote.rel_path;
      payload.expected_mtime_ns = state.currentNote.mtime_ns;
      data = await apiFetch("/api/note", {
        method: "PUT",
        headers: { "Content-Type": "application/json; charset=utf-8" },
        body: JSON.stringify(payload),
      });
      showBanner(`Збережено: ${data.note.rel_path}`, "ok");
    }
    renderNoteDetail(data.note);
    await loadOverviewAndNotes();
  } catch (err) {
    showBanner(err.message, "error");
  }
});

els.searchInput.addEventListener("input", () => {
  state.query = els.searchInput.value;
  loadNotes().catch((err) => showBanner(err.message, "error"));
});

els.clearFiltersBtn.addEventListener("click", () => {
  state.query = "";
  state.category = "";
  state.tag = "";
  els.searchInput.value = "";
  clearBanner();
  loadOverviewAndNotes();
});

els.newNoteBtn.addEventListener("click", openCreateForm);
els.editNoteBtn.addEventListener("click", openEditForm);
els.cancelEditBtn.addEventListener("click", () => {
  clearBanner();
  setMode("view");
});

els.reindexBtn.addEventListener("click", async () => {
  clearBanner();
  try {
    const data = await apiFetch("/api/reindex", { method: "POST" });
    renderCategories(data.categories);
    renderTagCloud(data.tags);
    await loadNotes();
    if (state.selectedPath) {
      try {
        const noteRes = await apiFetch(`/api/note?path=${encodeURIComponent(state.selectedPath)}`);
        renderNoteDetail(noteRes.note);
      } catch {
        state.selectedPath = null;
        state.currentNote = null;
        renderBacklinks(null);
        setMode("view");
      }
    }
    showBanner(`Переіндексовано нотаток: ${data.count}`, "ok");
  } catch (err) {
    showBanner(err.message, "error");
  }
});

loadOverviewAndNotes();
